"""Reviewed inventory checks on --cloud. Two local, transactional Fleet turns."""

import json
from pathlib import Path

from fastapi import Depends, HTTPException, Request, Response
from psycopg.types.json import Jsonb

from . import compute
from . import template_rules as rules
from .controller import Conflict
from .db import uid
from .fleet import Fleet, require_capacity

VERSIONS = """
 SELECT v.name,v.version,v.digest,v.checks,
    CASE WHEN v.version=a.current THEN 'active' WHEN v.version < (
        SELECT max(x.version) FROM template_versions x WHERE x.tenant=v.tenant AND x.name=v.name
    ) THEN 'retired'
         ELSE 'draft' END AS status
 FROM template_versions v LEFT JOIN (
     SELECT tenant,name,max(version) AS current FROM template_activations GROUP BY tenant,name
 ) a USING(tenant,name) WHERE v.tenant=%s"""
RUNS = """
 SELECT t.*,v.digest,v.checks,c.saved,c.checkpoint_hash,o.report,o.artifact_hash,
        t.deadline_at<=clock_timestamp() AS overdue
 FROM template_runs t JOIN template_versions v USING(tenant,name,version)
 LEFT JOIN template_checkpoints c ON c.id=t.id
 LEFT JOIN template_outputs o ON o.id=t.id AND o.generation=t.generation
 WHERE t.tenant=%s"""
ACTIVE = "status IN ('queued','running','paused','blocked')"
LIMITS = dict(minutes=15, slots=1, max_rows=8, max_generations=16, external_effects=0)
ENGINE = "inventory-v1"


def definition(tenant, name, version, checks):
    return rules.digest(dict(engine=ENGINE, tenant=tenant, name=name, version=version, checks=checks))


def checkpoint_hash(job, saved):
    return rules.digest(
        dict(run=job["id"], template=job["digest"], inputs=job["input_hash"], saved=saved)
    )


def artifact(job, report):
    if not rules.verify(job["rows"], job["checks"], report):
        raise Conflict("Report verification failed")
    result = dict(
        engine=ENGINE,
        runtime="local-simulation",
        name=job["name"],
        version=job["version"],
        digest=job["digest"],
        input_hash=job["input_hash"],
        report=report,
    )
    raw = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > 4096:
        raise Conflict("Report exceeds the local size limit")
    return raw, rules.digest(result)


def validate(job):
    if (
        definition(job["tenant"], job["name"], job["version"], job["checks"]) != job["digest"]
        or rules.digest(job["rows"]) != job["input_hash"]
        or (job["saved"] is not None and checkpoint_hash(job, job["saved"]) != job["checkpoint_hash"])
        or (job["status"] == "completed" and artifact(job, job["report"])[1] != job["artifact_hash"])
    ):
        raise Conflict("Run integrity check failed")


def one(db, tenant, rid):
    row = db.execute(RUNS + " AND t.id=%s", (tenant, rid)).fetchone()
    if not row:
        raise HTTPException(404, "Template run unavailable")
    return row


def describe(db, actor, job, *, history=True):
    validate(job)
    saved = job["saved"]
    done = saved["completed"] if saved else 0
    result = {
        k: v
        for k, v in job.items()
        if k not in ("turn", "overdue", "saved", "checkpoint_hash", "placed_node")
    }
    result.update(
        role=actor.role,
        runtime="local-simulation",
        engine=ENGINE,
        limits=LIMITS,
        node_id=job["placed_node"],
        completed=len(job["rows"]) if job["report"] else done,
        checkpoint=dict(completed=done, digest=job["checkpoint_hash"]) if saved else None,
    )
    if history:
        result["events"] = db.execute(
            "SELECT kind,detail,generation,at FROM template_events WHERE id=%s ORDER BY seq",
            (job["id"],),
        ).fetchall()
    return result


def record(db, job, kind, detail):
    db.execute(
        "INSERT INTO template_events(id,generation,kind,detail) VALUES(%s,%s,%s,%s)",
        (job["id"], job["generation"], kind, detail),
    )


def review(db, tenant, body):
    name = body.name
    versions = db.execute(VERSIONS + " AND v.name=%s ORDER BY v.version DESC", (tenant, name)).fetchall()
    latest = versions[0] if versions else None
    if type(body) is rules.Draft:
        pending = latest["digest"] if latest and latest["status"] == "draft" else None
        if body.replace_draft != pending:
            raise Conflict("Draft changed. Review the existing draft before revising it.")
        if (
            db.execute("SELECT count(*) n FROM template_versions WHERE tenant=%s", (tenant,)).fetchone()[
                "n"
            ]
            >= 100
        ):
            raise HTTPException(429, "Workspace limit of 100 saved versions reached")
        version = len(versions) + 1
        checks = body.model_dump()["checks"]
        digest = definition(tenant, name, version, checks)
        db.execute(
            "INSERT INTO template_versions VALUES(%s,%s,%s,%s,%s)",
            (tenant, name, version, Jsonb(checks), digest),
        )
        return dict(name=name, version=version, checks=checks, digest=digest, status="draft")
    if not latest:
        raise HTTPException(404, "Template unavailable")
    if (
        latest["status"] != "draft"
        or latest["version"] != body.version
        or latest["digest"] != body.digest
    ):
        raise Conflict("Review the exact current draft before activation")
    db.execute(
        "INSERT INTO template_activations(tenant,name,version) VALUES(%s,%s,%s)",
        (tenant, name, body.version),
    )
    return latest | {"status": "active"}


def capacity(db, actor):
    require_capacity(db, actor)
    # A paused check holds no node. Bound the number of in-flight checks
    # separately so human pauses cannot crowd out the ordinary Fleet queue.
    if (
        db.execute(
            "SELECT count(*) n FROM template_runs WHERE tenant=%s AND " + ACTIVE, (actor.tenant,)
        ).fetchone()["n"]
        >= 2
    ):
        raise HTTPException(429, "Finish or cancel a template run first (two active per workspace)")


def launch(db, actor, body):
    v = db.execute(
        VERSIONS + " AND v.name=%s AND v.version=%s", (actor.tenant, body.name, body.version)
    ).fetchone()
    if not v:
        raise HTTPException(404, "Template unavailable")
    if v["status"] != "active" or v["digest"] != body.digest:
        raise Conflict("Choose the current activated template version")
    if compute.require_pool(db, actor, body.pool_id) != body.pool_generation:
        raise Conflict("Review the current pool grant")
    capacity(db, actor)
    rows = body.model_dump()["rows"]
    rid = uid("tr")
    db.execute(
        """INSERT INTO template_runs
        (id,tenant,name,version,rows,input_hash,pool_id,pool_generation,authorized_role)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            rid,
            actor.tenant,
            body.name,
            body.version,
            Jsonb(rows),
            rules.digest(rows),
            body.pool_id,
            body.pool_generation,
            actor.role,
        ),
    )
    record(
        db,
        dict(id=rid, generation=1),
        "Queued",
        f"{actor.role} · {body.name} v{body.version} · {body.pool_id} grant {body.pool_generation}",
    )
    return dict(id=rid)


def control(db, actor, rid, body):
    job = one(db, actor.tenant, rid)
    status = job["status"]
    if job["generation"] != body.generation or job["overdue"] or status in ("cancelled", "expired"):
        raise Conflict("Run expired or generation changed")
    action = body.action
    if action == "cancel":
        if status == "completed":
            raise Conflict("Report already completed")
        db.execute("UPDATE template_runs SET status='cancelled' WHERE id=%s", (rid,))
        record(db, job, "Cancelled", f"{actor.role} stopped this run")
        return dict(id=rid)
    validate(job)
    grant = compute.require_pool(db, actor, job["pool_id"])
    if grant != body.pool_generation or not job["saved"]:
        raise Conflict("A ready pool grant and saved checkpoint are required")
    if action == "restore":
        if status not in ("completed", "paused", "blocked") or job["generation"] >= 16:
            raise Conflict("Restore unavailable for this generation")
        if status == "completed":
            capacity(db, actor)
        job["generation"] += 1
        db.execute(
            """UPDATE template_runs SET status='paused',generation=%s,pool_generation=%s,
                      authorized_role=%s,placed_node=NULL WHERE id=%s""",
            (job["generation"], grant, actor.role, rid),
        )
        record(
            db,
            job,
            "Restored",
            f"{actor.role} · generation {job['generation']} · grant {grant} · awaiting resume",
        )
    elif action == "resume":
        if status != "paused" or grant != job["pool_generation"]:
            raise Conflict("Restore under the current grant before resuming")
        db.execute(
            """UPDATE template_runs SET status='running',authorized_role=%s,
                      turn=nextval('fleet_turn') WHERE id=%s""",
            (actor.role, rid),
        )
        record(db, job, "Resume requested", f"{actor.role} · grant {grant}")
    return dict(id=rid)


def post(database, actor, key, body, rid):
    compute.bind_request(actor, key)
    if actor.role == "viewer" or (type(body) in (rules.Draft, rules.Activate) and actor.role != "owner"):
        raise HTTPException(403, "Workspace permission required")
    fingerprint = rules.digest([actor.role, type(body).__name__, rid, body.model_dump()])
    with database.connect() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(204185)")
        compute.validate_actor(db, actor, lock=True)
        prior = db.execute(
            "SELECT fingerprint,reply FROM template_requests WHERE tenant=%s AND key=%s",
            (actor.tenant, key),
        ).fetchone()
        if prior:
            if prior["fingerprint"] != fingerprint:
                raise Conflict("Idempotency key already used for another template request")
            return prior["reply"]
        if rid is not None:
            result = control(db, actor, rid, body)
        elif isinstance(body, rules.Launch):
            result = launch(db, actor, body)
        else:
            result = review(db, actor.tenant, body)
        db.execute(
            "INSERT INTO template_requests VALUES(%s,%s,%s,%s)",
            (actor.tenant, key, fingerprint, Jsonb(result)),
        )
        return result


def advance(db, job, node, slot):
    validate(job)
    placement = f"{node} · slot {slot}"
    if job["status"] == "queued":
        saved = rules.checkpoint(job["rows"])
        db.execute(
            "INSERT INTO template_checkpoints VALUES(%s,%s,%s)",
            (job["id"], Jsonb(saved), checkpoint_hash(job, saved)),
        )
        status = "paused"
        record(
            db, job, "Checkpoint", f"{placement} · saved {saved['completed']}/{len(job['rows'])} items"
        )
    else:
        report = rules.finish(job["rows"], job["checks"], job["saved"])
        _, digest = artifact(job, report)
        db.execute(
            "INSERT INTO template_outputs VALUES(%s,%s,%s,%s)",
            (job["id"], job["generation"], Jsonb(report), digest),
        )
        status = "completed"
        record(db, job, "Report verified", f"{placement} · SHA-256 {digest}")
    db.execute(
        "UPDATE template_runs SET status=%s,placed_node=%s WHERE id=%s", (status, node, job["id"])
    )


class TemplateFleet(Fleet):
    """An atomic bounded step under Fleet.tick's normal slot and placement locks."""

    prefer_jobs = False

    def migrate(self, *, scoped=False):
        if not self.cloud or self.native_pool is not None or self.worker.provider != "emulator":
            raise RuntimeError("Template runs require a local simulated workspace")
        super().migrate(scoped=scoped)
        with self.database.connect() as db, db.transaction():
            db.execute(Path(__file__).with_name("templates.sql").read_text())

    def claim(self, db, slot):
        db.execute("SELECT pg_advisory_xact_lock(204185)")
        compute.heartbeat(db)
        for row in db.execute(
            """UPDATE template_runs SET status='expired'
                WHERE deadline_at<=statement_timestamp() AND """
            + ACTIVE
            + " RETURNING id,generation"
        ):
            record(db, row, "Expired", "Original 15-minute window elapsed")
        for row in db.execute("""UPDATE template_runs t SET status='blocked'
               FROM compute_pools p,cloud_workspaces w WHERE w.tenant=t.tenant AND p.tenant=t.tenant
               AND p.pool_id=t.pool_id AND t.status IN ('queued','running','paused')
               AND (t.pool_generation<>p.generation OR p.status<>'ready'
                 OR p.last_seen<statement_timestamp()-interval '45 seconds'
                 OR (t.authorized_role='operator' AND NOT w.operator_enabled))
               RETURNING t.id,t.generation"""):
            record(db, row, "Blocked", "Current workspace or pool grant unavailable")
        checked_jobs = self.prefer_jobs
        if checked_jobs:
            self.prefer_jobs = False
            claimed = super().claim(db, slot)
            if claimed is not None:
                return claimed
        # Same node selector, slot and per-workspace quota as ordinary jobs.
        # A local turn ends before releasing the placement lock, even on crash.
        row = db.execute(
            f"""SELECT j.id,j.tenant,lane.node FROM template_runs j
            {compute.PLACEMENT}
            JOIN cloud_workspaces w ON w.tenant=j.tenant
            WHERE j.status IN ('queued','running') AND cp.generation=j.pool_generation
              AND lane.node IS NOT NULL AND j.deadline_at>statement_timestamp()
              AND (j.authorized_role='owner' OR w.operator_enabled)
              AND NOT EXISTS (SELECT 1 FROM fleet_jobs WHERE slot=%s)
              AND (SELECT count(*) FROM fleet_jobs f WHERE f.tenant=j.tenant AND f.slot IS NOT NULL)<%s
            ORDER BY j.turn LIMIT 1 FOR UPDATE OF j""",
            (slot, self.tenant_slots),
        ).fetchone()
        if not row:
            return None if checked_jobs else super().claim(db, slot)
        self.prefer_jobs = True
        job = one(db, row["tenant"], row["id"])
        try:
            with db.transaction():
                advance(db, job, row["node"], slot)
        except (Conflict, ValueError):
            db.execute("UPDATE template_runs SET status='blocked' WHERE id=%s", (job["id"],))
            record(db, job, "Blocked", "Local verification failed. No report issued.")
        return False  # Fleet.tick consumed one turn without a provider operation.


def unique_pairs(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate keys")
    return result


def decoder(model):
    async def decode(request: Request):
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Send a JSON object")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 8192:
                raise HTTPException(413, "Template requests are limited to 8192 bytes")
            raw.extend(chunk)
        try:
            return model.model_validate(json.loads(raw.decode("utf8"), object_pairs_hook=unique_pairs))
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid template fields, item counts or limits") from None

    return decode


def install_templates(app, scheduler, Actor, Key, wake):
    database = scheduler.database
    root = "/api/templates"

    def read(db, actor):
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        compute.validate_actor(db, actor)

    @app.get(root)
    def library(actor: Actor):
        with database.connect() as db, db.transaction():
            read(db, actor)
            versions = db.execute(
                VERSIONS + " ORDER BY v.name,v.version DESC", (actor.tenant,)
            ).fetchall()
            rows = db.execute(RUNS + " ORDER BY t.created_at DESC LIMIT 50", (actor.tenant,)).fetchall()
            return dict(
                tenant=actor.tenant,
                role=actor.role,
                versions=versions,
                runs=[describe(db, actor, r, history=False) for r in rows],
            )

    @app.get(root + "/runs/{rid}")
    def run(rid: str, actor: Actor):
        with database.connect() as db, db.transaction():
            read(db, actor)
            return describe(db, actor, one(db, actor.tenant, rid))

    @app.get(root + "/runs/{rid}/artifact")
    def download(rid: str, actor: Actor):
        with database.connect() as db, db.transaction():
            read(db, actor)
            job = one(db, actor.tenant, rid)
            if job["status"] != "completed":
                raise Conflict("Only verified completed runs have reports")
            validate(job)
            raw, _ = artifact(job, job["report"])
            return Response(
                raw,
                media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="{rid}.json"'},
            )

    @app.post(root + "/draft")
    def draft(key: Key, actor: Actor, body=Depends(decoder(rules.Draft))):
        return post(database, actor, key, body, None)

    @app.post(root + "/activate")
    def activate(key: Key, actor: Actor, body=Depends(decoder(rules.Activate))):
        return post(database, actor, key, body, None)

    @app.post(root + "/runs")
    def create(key: Key, actor: Actor, body=Depends(decoder(rules.Launch))):
        result = post(database, actor, key, body, None)
        wake.set()
        return result

    @app.post(root + "/runs/{rid}/actions")
    def action(rid: str, key: Key, actor: Actor, body=Depends(decoder(rules.Action))):
        result = post(database, actor, key, body, rid)
        wake.set()
        return result
