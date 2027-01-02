"""Server-side incident routing and separately versioned business and deployment decisions."""

import re

from psycopg.types.json import Jsonb

from ..hub_build import PG, REDIS, REDIS_COMMAND
from ..hub_build import revision as normalized_revision
from ..hub_incidents import ingest, schedule
from . import impact
from .catalog import create_task, decide, environment, record, request_review, service
from .compensation import next_effect, reconcile_batch
from .development import note
from .identity import Problem, digest, grant, require
from .jobs import enqueue


def observe(db, pid, signal, *, nodes=(), now=None):
    """Only trusted collectors call this, after identifying the project, service and runtime."""
    env = environment(db, pid, signal["environment_id"])
    require(env["kind"] == "production" and pid == signal["project_id"])
    service(db, pid, signal["service_id"])
    generation = env["generation"]
    sample = ingest(None, signal, writer_generation=generation)
    if not sample:
        return None
    now = signal["at"] if now is None else now
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,4))", (sample["key"],))
    previous = db.execute(
        "SELECT * FROM hub_observation WHERE project_id=%s AND event_id=%s", (pid, signal["id"])
    ).fetchone()
    if previous:
        require(previous["digest"] == digest(signal), 409, "changed", "Observation changed")
        return previous["incident_id"]
    # A legacy collector can identify the first writer only. Check duplicate event
    # IDs above so a retry of an old receipt never opens a successor incident.
    observed = signal.get("generation", 1)
    require(
        type(observed) is int and observed == generation,
        409,
        "fenced",
        "Observation belongs to another writer",
    )
    current = db.execute(
        "SELECT * FROM hub_incident WHERE project_id=%s AND episode=%s AND status<>'closed' FOR UPDATE",
        (pid, sample["key"]),
    ).fetchone()
    if current:
        sample = ingest(current["internal"], signal, writer_generation=generation)
    sample["production_generation"] = generation
    sample["production_host"] = env["observed"].get("host")
    incident_id = sample["id"]
    effects = schedule(
        sample,
        nodes if sample["production_host"] else (),
        now=now,
        recovery=(current or {}).get("recovery") or "pending",
    )
    capture = incident_id + ":capture"
    actions = [*effects["actions"], {"action": "capture", "key": capture}]
    sample["issued"] = sorted(set(sample.get("issued", [])) | {act["key"] for act in actions})
    db.execute(
        """INSERT INTO hub_incident(id,project_id,name,service_id,environment_id,status,severity,episode,
        recovery,incident_version,production_version,internal)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pending',%s,%s,%s)
        ON CONFLICT(id) DO UPDATE SET severity=excluded.severity, production_version=excluded.production_version,
          internal=excluded.internal,updated_at=now(),resolved=false,
          version=hub_incident.version+hub_incident.resolved::int,status=CASE WHEN hub_incident.status='investigating'
          THEN hub_incident.status ELSE excluded.status END""",
        (
            incident_id,
            pid,
            sample["kind"].replace("_", " "),
            sample["service_id"],
            env["id"],
            effects["investigation"],
            sample["severity"],
            sample["key"],
            signal["deployment_id"],
            env["revision_id"],
            Jsonb(sample),
        ),
    )
    db.execute(
        "INSERT INTO hub_observation VALUES (%s,%s,%s,%s)",
        (pid, signal["id"], digest(signal), incident_id),
    )
    for effect in actions:
        db.execute(
            """INSERT INTO hub_outbox(project_id,incident_id,request_key,action,intent)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (pid, incident_id, effect["key"], effect["action"], Jsonb(effect)),
        )
    db.execute("UPDATE hub_project SET monitoring=true WHERE id=%s", (pid,))
    note(db, pid, incident_id, sample["severity"] + " · " + sample["kind"].replace("_", " "))
    return incident_id


def scope_compensation(db, pid, iid, action, items):
    """Use business IDs only. Compensation payloads are resolved inside the registered project adapter."""
    row = record(db, pid, "incidents", iid, lock=True)
    require(
        row["status"] != "closed"
        and action in ("reconcile_refund", "reconcile_order")
        and items
        and len(set(items)) == len(items)
        and all(re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", i) for i in items),
        422,
        "scope",
        "Invalid compensation scope",
    )
    require(
        row["compensation_status"] not in ("executing", "unknown"),
        409,
        "uncertain",
        "Reconcile earlier writes first",
    )
    fingerprint = digest([iid, action, sorted(items)])
    if db.execute(
        "SELECT 1 FROM hub_compensation WHERE incident_id=%s AND version=%s AND fingerprint=%s",
        (iid, row["version"], fingerprint),
    ).fetchone():
        return row["version"]
    return _propose(db, row, action, items, fingerprint)


def _propose(db, row, action, items, fingerprint):
    pid, iid = row["project_id"], row["id"]
    version = row["version"] + 1
    for item in sorted(items):
        done = db.execute(
            """SELECT receipt FROM hub_compensation WHERE incident_id=%s AND action=%s AND item_id=%s
            AND status='completed' LIMIT 1""",
            (iid, action, item),
        ).fetchone()
        db.execute(
            "INSERT INTO hub_compensation VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (
                iid,
                version,
                item,
                action,
                fingerprint,
                "completed" if done else "pending",
                Jsonb(done["receipt"]) if done else None,
            ),
        )
    db.execute(
        """UPDATE hub_incident SET version=%s,compensation_count=%s,compensation_status='review',
        resolved=false,updated_at=now() WHERE id=%s""",
        (version, len(items), iid),
    )
    request_review(db, pid, "compensation", iid, version, f"Review {len(items)} business records")
    note(db, pid, iid, f"Compensation scope v{version} submitted for separate approval.")
    return version


def _business_scope(db, incident, expected=None):
    """Check exact business rows, including carried receipts, before a write."""
    iid = incident["id"]
    rows = db.execute(
        """SELECT item_id,action,fingerprint,status,receipt FROM hub_compensation
        WHERE incident_id=%s AND version=%s ORDER BY item_id FOR SHARE""",
        (iid, incident["version"]),
    ).fetchall()
    require(
        rows and len(rows) == incident["compensation_count"], 409, "scope", "Missing business records"
    )
    action = rows[0]["action"]
    fingerprint = digest([iid, action, sorted(item["item_id"] for item in rows)])
    require(
        action in ("reconcile_order", "reconcile_refund")
        and (expected is None or expected == fingerprint)
        and all(
            item["action"] == action
            and item["fingerprint"] == fingerprint
            and (
                item["status"] != "completed"
                or item["receipt"]
                == {
                    "applied": True,
                    "key": digest([incident["project_id"], iid, action, item["item_id"]]),
                }
            )
            for item in rows
        ),
        409,
        "scope",
        "Compensation scope or receipts changed",
    )
    return fingerprint


def cancel_compensation(db, op):
    """A denied queued operation never ran. Return only untouched items for a fresh decision."""
    intent, pid = op["intent"], op["project_id"]
    if op["digest"] != digest([op["kind"], op["environment_id"], op["service_id"], intent]):
        return
    iid, version = intent["incident_id"], intent["version"]
    row = db.execute(
        """SELECT i.* FROM hub_incident i JOIN hub_review r
        ON r.project_id=i.project_id AND r.target_id=i.id AND r.version=i.version
        WHERE i.project_id=%s AND i.id=%s AND i.version=%s AND i.compensation_status='executing'
        AND i.status<>'closed' AND r.id=%s AND r.kind='compensation' AND r.status='approved'
        FOR UPDATE OF i""",
        (pid, iid, version, intent["review"]),
    ).fetchone()
    if not row:
        return
    try:
        _business_scope(db, row, intent["fingerprint"])
    except Problem:
        return
    remaining = db.execute(
        """SELECT item_id,action,status FROM hub_compensation
        WHERE incident_id=%s AND version=%s AND status<>'completed' ORDER BY item_id""",
        (iid, version),
    ).fetchall()
    if not remaining or any(item["status"] != "pending" for item in remaining):
        return
    action = remaining[0]["action"]
    items = [item["item_id"] for item in remaining]
    note(db, pid, iid, "Compensation stopped before dispatch. Review the remaining records again.")
    new_version = _propose(db, row, action, items, digest([iid, action, sorted(items)]))
    db.execute(
        "UPDATE hub_impact SET verified=false,version=%s WHERE incident_id=%s",
        (new_version, iid),
    )


def repair(db, access, iid, proof):
    incident = record(db, access.project_id, "incidents", iid, lock=True)
    if incident["linked_task"]:
        return incident["linked_task"]
    if repair_source(db, incident, proof):
        return start_repair(db, access, incident, proof)


def repair_source(db, incident, proof):
    """Resolve the repair source or record the reason this case is ineligible."""
    pid, iid = incident["project_id"], incident["id"]
    svc = service(db, pid, incident["service_id"])
    reason = next(
        (
            failure
            for ok, failure in [
                (
                    svc["source"]["type"] == "github"
                    and proof.get("authorized_repo") == svc["source"].get("repo"),
                    "Source unavailable",
                ),
                (
                    proof.get("version") == incident["incident_version"]
                    and proof.get("reproduced") is True,
                    "Missing reproduction",
                ),
                (not proof.get("already_fixed"), "Already fixed on main"),
                (type(proof.get("budget")) is int and proof["budget"] > 0, "Budget exhausted"),
                (
                    isinstance(proof.get("sanitized_case"), str)
                    and re.fullmatch("[0-9a-f]{64}", proof["sanitized_case"]),
                    "Missing sanitized regression case",
                ),
            ]
            if not ok
        ),
        None,
    )
    if reason:
        if incident["reason"] != reason:
            db.execute("UPDATE hub_incident SET reason=%s,updated_at=now() WHERE id=%s", (reason, iid))
            note(db, pid, iid, reason)
        return None
    return svc


def start_repair(db, access, incident, proof):
    # EFI-only controllers can inspect a Base without installing the HTTP request models.
    from .models import Task

    pid, iid = access.project_id, incident["id"]
    task = create_task(
        db,
        access,
        Task(
            name="Repair " + incident["name"][:80],
            service_id=incident["service_id"],
            description=f"Regression case {proof['sanitized_case']} for {iid}",
        ),
    )
    db.execute("UPDATE hub_task SET budget=least(budget,%s) WHERE id=%s", (proof["budget"], task["id"]))
    db.execute("UPDATE hub_incident SET linked_task=%s,reason=NULL WHERE id=%s", (task["id"], iid))
    if (
        db.execute("SELECT 1 FROM hub_base WHERE project_id=%s", (pid,)).fetchone()
        and db.execute(
            "SELECT 1 FROM hub_feature WHERE project_id=%s AND feature='tasks' AND enabled", (pid,)
        ).fetchone()
    ):
        from .development import start

        start(db, access, record(db, pid, "tasks", task["id"], lock=True), "repair:" + iid)
    return task["id"]


def _launch_inventory(db, env, services, operation_id):
    pid, eid = env["project_id"], env["id"]
    require(
        not env["observed"]
        and not env["source_point"]
        and not db.execute(
            """SELECT 1 FROM hub_resource WHERE environment_id=%s AND released_at IS NULL
            UNION ALL SELECT 1 FROM hub_production_write WHERE environment_id=%s
              AND operation_id IS DISTINCT FROM %s
            UNION ALL SELECT 1 FROM hub_external_state WHERE project_id=%s AND scope=%s
              AND NOT coalesce((state->'operations') ? %s, false)""",
            (eid, eid, operation_id, pid, f"hosting/{eid}/{env['generation']}", operation_id),
        ).fetchone(),
        409,
        "occupied",
        "Production target is not empty",
    )
    catalog = db.execute(
        """SELECT id,name,kind,version,source,config FROM hub_service WHERE project_id=%s
        ORDER BY name FOR SHARE""",
        (pid,),
    ).fetchall()
    require(
        {s["name"] for s in catalog} == services.keys(),
        409,
        "scope",
        "Launch requires the full project inventory",
    )
    for item in catalog:
        spec = services[item["name"]]
        if item["kind"] != "app":
            image, command = (PG, []) if item["kind"] == "postgres" else (REDIS, REDIS_COMMAND)
            require(
                spec["image"] == image and spec["command"] == command and not spec["migrations"],
                409,
                "managed",
                "Managed service contract changed",
            )
        elif item["source"]["type"] == "image":
            image = item["source"]["image"]
            require(
                spec["image"] in (image, image.split("@")[1]), 409, "image", "Configured image changed"
            )
    return {
        "catalog_digest": digest(catalog),
        "images": {name: s["image"].rsplit("@", 1)[-1] for name, s in services.items()},
        "migration_count": sum(len(s["migrations"]) for s in services.values()),
    }


def release_authorized(db, pid, binding):
    row = db.execute(
        """SELECT evidence FROM hub_feature WHERE project_id=%s AND feature='release'
        AND enabled FOR SHARE""",
        (pid,),
    ).fetchone()
    if not row or not binding:
        return False
    if "launch" in binding:
        return row["evidence"].endswith("/launch/" + digest(binding))
    return "/launch/" not in row["evidence"]


def release_binding(db, pid, sid, eid, rid, *, operation_id=None):
    env = environment(db, pid, eid, lock=True)
    initial = env["status"] == "unconfigured" and env["revision_id"] is None
    require(
        env["kind"] == "production" and (initial or (env["status"] == "ready" and env["revision_id"])),
        409,
        "target",
        "Empty or ready production environment required",
    )
    svc = service(db, pid, sid)
    revision = require(
        db.execute("SELECT * FROM hub_revision WHERE project_id=%s AND id=%s", (pid, rid)).fetchone()
    )
    manifest = revision["manifest"]
    spec = require(manifest.get("services", {}).get(svc["name"]))
    require(
        normalized_revision(manifest["services"]) == manifest and revision["digest"] == digest(manifest),
        409,
        "artifact",
        "Invalid revision",
    )
    extra = {}
    if initial:
        require(svc["kind"] == "app", 409, "scope", "Select an application for launch")
        extra["launch"] = _launch_inventory(db, env, manifest["services"], operation_id)
    else:
        current = require(
            db.execute(
                "SELECT manifest FROM hub_revision WHERE project_id=%s AND id=%s",
                (pid, env["revision_id"]),
            ).fetchone()
        )["manifest"]
        require(
            current.get("services", {}).keys() == manifest["services"].keys()
            and [k for k, v in current["services"].items() if manifest["services"][k] != v]
            == [svc["name"]],
            409,
            "scope",
            "Only the selected service may change",
        )
    require(
        re.fullmatch(r"(?:[a-z0-9:./_-]+@)?sha256:[a-f0-9]{64}", spec["image"])
        and set(spec) == {"image", "command", "depends_on", "migrations", "config_refs"}
        and rid != env["revision_id"],
        409,
        "artifact",
        "Only a new pinned service revision may ship",
    )
    return {
        **extra,
        "environment_id": eid,
        "generation": env["generation"],
        "from_version": env["revision_id"],
        "revision_id": rid,
        "revision_digest": revision["digest"],
        "service_id": sid,
        "service_version": svc["version"],
        "config": digest(svc["config"]),
        "image": spec["image"],
        "dependencies": spec["depends_on"],
        "migrations": spec["migrations"],
    }


def deployment(db, pid, sid, eid, rid, *, merge=None):
    binding = release_binding(db, pid, sid, eid, rid)
    if merge is not None:
        binding["merge"] = merge
    launch = "launch" in binding
    oid = "deploy_" + digest([pid, binding])
    created = db.execute(
        """INSERT INTO hub_deployment(id,project_id,name,service_id,environment_id,status,from_version,revision_id,binding)
        VALUES (%s,%s,%s,%s,%s,'review',%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
        (
            oid,
            pid,
            "Launch production" if launch else "Deploy " + service(db, pid, sid)["name"],
            sid,
            eid,
            binding["from_version"],
            rid,
            Jsonb(binding),
        ),
    ).fetchone()
    if created:
        note(db, pid, oid, "Release submitted for production approval.")
    row = record(db, pid, "deployments", oid, lock=True)
    require(row["status"] == "review", 409, "stale", "This release has already been decided")
    request_review(
        db,
        pid,
        "deployment",
        oid,
        row["version"],
        "Approve first production launch" if launch else "Approve production revision",
    )
    return oid


def review_binding(db, row, *, operation_id=None):
    require(
        row["id"] == "deploy_" + digest([row["project_id"], row["binding"]]),
        409,
        "changed",
        "Release review binding changed",
    )
    binding = release_binding(
        db,
        row["project_id"],
        row["service_id"],
        row["environment_id"],
        row["revision_id"],
        operation_id=operation_id,
    )
    if "merge" in row["binding"]:
        from .merge_build import verify_review

        binding["merge"] = verify_review(db, row, binding)
    return binding


def approve(db, access, row, body, key):
    pid, oid = access.project_id, row["id"]
    if body.action == "close":
        require(
            row["resolved"]
            and row["compensation_status"] in (None, "completed")
            and impact.current(db, row, closing=True)
            and row["production_version"] == environment(db, pid)["revision_id"],
            409,
            "stale",
            "Recheck current production",
        )
        db.execute("UPDATE hub_incident SET status='closed',version=version+1 WHERE id=%s", (oid,))
        return
    if body.action == "approve_deployment":
        eid = row["environment_id"]
        binding = review_binding(db, row)
        require(
            body.environment_id == eid
            and row["binding"] == binding
            and release_authorized(db, pid, binding),
            409,
            "changed",
            "Target or release changed",
        )
        decide(db, access, "deployment", row, body.review_id)
        approval = {
            "target": oid,
            "review": body.review_id,
            "actor": access.actor_id,
            "binding": binding,
        }
        run = enqueue(db, access, key, "deploy", eid, approval, sid=row["service_id"])
        require(
            db.execute(
                """INSERT INTO hub_production_write VALUES (%s,%s,%s) ON CONFLICT DO NOTHING
            RETURNING operation_id""",
                (eid, binding["generation"], run),
            ).fetchone(),
            409,
            "busy",
            "Writer active",
        )
        db.execute(
            "UPDATE hub_deployment SET approval=%s,status='queued',version=version+1 WHERE id=%s",
            (Jsonb(approval), oid),
        )
        note(db, pid, oid, "Owner approved the release. Deployment queued.")
    else:
        require(body.action == "approve_compensation" and row["compensation_status"] == "review")
        fingerprint = _business_scope(db, row)
        require(
            impact.current(db, row, fingerprint=fingerprint),
            409,
            "impact",
            "Refresh the impact analysis",
        )
        decide(db, access, "compensation", row, body.review_id)
        eid = environment(db, pid)["id"]
        enqueue(
            db,
            access,
            key,
            "compensate",
            eid,
            {
                "incident_id": oid,
                "version": row["version"],
                "fingerprint": fingerprint,
                "review": body.review_id,
            },
            sid=row["service_id"],
        )
        db.execute("UPDATE hub_incident SET compensation_status='executing' WHERE id=%s", (oid,))
        note(db, pid, oid, f"Owner approved compensation scope v{row['version']}.")


class Compensation:
    """Resolve uncertain effects by key. Never infer success or resend after a missing reply."""

    def __init__(self, database, adapter=None, *, adapter_for=None):
        if (adapter is None) == (adapter_for is None):
            raise ValueError("Choose one compensation adapter or adapter factory")
        self.database, self.adapter = database, adapter
        self.adapter_for = adapter_for

    def _adapter(self, op):
        if self.adapter_for is None:
            return self.adapter
        return self.adapter_for(
            (op["project_id"], op["environment_id"], op["generation"]),
            op["intent"]["incident_id"],
        )

    def apply(self, op, guard):
        intent = op["intent"]
        iid, version = intent["incident_id"], intent["version"]
        adapter = self._adapter(op)
        while True:
            guard()
            with self.database.connect() as db, db.transaction():
                actor = grant(db, op["actor_id"], op["project_id"], "owner")
                require(
                    actor.member_version == op["member_version"]
                    and actor.actor_version == op["actor_version"]
                )
                incident = record(db, op["project_id"], "incidents", iid, lock=True)
                require(
                    incident["version"] == version
                    and incident["compensation_status"] in ("executing", "unknown")
                )
                _business_scope(db, incident, intent["fingerprint"])
                item = db.execute(
                    """SELECT * FROM hub_compensation WHERE incident_id=%s AND version=%s
                    AND status<>'completed' ORDER BY item_id LIMIT 1 FOR UPDATE""",
                    (iid, version),
                ).fetchone()
                if not item:
                    return {
                        "operation_id": op["id"],
                        "digest": op["digest"],
                        "generation": op["generation"],
                        "external_id": intent["fingerprint"],
                    }
                key = digest([op["project_id"], iid, item["action"], item["item_id"]])
                scope = dict(
                    expected_scope=item["fingerprint"],
                    approved_scope=intent["fingerprint"],
                    key=key,
                    active=True,
                )
                decision = next_effect(**scope, state=item["status"])
                require(
                    decision.action in ("send", "lookup"), 409, "scope", "Compensation scope changed"
                )
                db.execute(
                    """UPDATE hub_compensation SET status='checking' WHERE incident_id=%s AND version=%s
                    AND item_id=%s""",
                    (iid, version, item["item_id"]),
                )
            guard()
            if decision.action == "send":
                try:
                    result = adapter.execute(item["action"], item["item_id"], key)
                except (TimeoutError, ConnectionError):
                    result = None
            else:
                result = None
            if result is None:
                try:
                    result = adapter.lookup(key)
                except (TimeoutError, ConnectionError):
                    result = None
            decision = next_effect(**scope, state="checking", receipt=result)
            if decision.action != "done":
                with self.database.connect() as db:
                    db.execute(
                        "UPDATE hub_incident SET compensation_status='unknown' WHERE id=%s AND version=%s",
                        (iid, version),
                    )
                    note(db, op["project_id"], iid, "Compensation paused. Awaiting a business receipt.")
                raise TimeoutError("Unresolved compensation")
            guard()
            with self.database.connect() as db:
                db.execute(
                    """UPDATE hub_compensation SET status='completed',receipt=%s
                    WHERE incident_id=%s AND version=%s AND item_id=%s""",
                    (Jsonb(decision.receipt), iid, version, item["item_id"]),
                )

    def lookup(self, op):
        """Reconcile uncertain IDs read-only, then schedule only the never-attempted remainder."""
        from .jobs import check

        intent = op["intent"]
        iid, version = intent["incident_id"], intent["version"]
        with self.database.connect() as db, db.transaction():
            check(db, op)
            incident = record(db, op["project_id"], "incidents", iid, lock=True)
            require(incident["version"] == version)
            _business_scope(db, incident, intent["fingerprint"])
            rows = db.execute(
                """SELECT * FROM hub_compensation WHERE incident_id=%s AND version=%s
                AND status IN ('checking','unknown') ORDER BY item_id""",
                (iid, version),
            ).fetchall()
        by_key = {digest([op["project_id"], iid, r["action"], r["item_id"]]): r for r in rows}

        def authorized():
            with self.database.connect() as db, db.transaction():
                check(db, op)
                row = record(db, op["project_id"], "incidents", iid)
                return row["version"] == version and row["compensation_status"] in (
                    "executing",
                    "unknown",
                )

        def save(key, state, receipt):
            with self.database.connect() as db, db.transaction():
                check(db, op)
                require(
                    db.execute(
                        """UPDATE hub_compensation SET status=%s,receipt=%s
                    WHERE incident_id=%s AND version=%s AND item_id=%s AND fingerprint=%s
                    AND status IN ('checking','unknown') RETURNING item_id""",
                        (
                            state,
                            Jsonb(receipt) if receipt else None,
                            iid,
                            version,
                            by_key[key]["item_id"],
                            intent["fingerprint"],
                        ),
                    ).fetchone()
                )

        items = [
            dict(
                state=r["status"],
                expected_scope=r["fingerprint"],
                approved_scope=intent["fingerprint"],
                key=k,
            )
            for k, r in by_key.items()
        ]
        if not authorized() or not reconcile_batch(items, self._adapter(op).lookup, save, authorized):
            return None
        return dict(
            operation_id=op["id"],
            generation=op["generation"],
            digest=op["digest"],
            external_id=intent["fingerprint"],
            reconciled=True,
        )

    @staticmethod
    def project(db, op, receipt):
        intent = op["intent"]
        incident = record(db, op["project_id"], "incidents", intent["incident_id"], lock=True)
        require(
            incident["version"] == intent["version"]
            and incident["compensation_status"] in ("executing", "unknown")
            and receipt["external_id"] == intent["fingerprint"]
        )
        _business_scope(db, incident, intent["fingerprint"])
        if (
            receipt.get("reconciled")
            and db.execute(
                """SELECT 1 FROM hub_compensation WHERE
            incident_id=%s AND version=%s AND status='pending' LIMIT 1""",
                (intent["incident_id"], intent["version"]),
            ).fetchone()
        ):
            access = grant(db, op["actor_id"], op["project_id"], "owner")
            enqueue(
                db,
                access,
                "continue:" + op["id"],
                "compensate",
                op["environment_id"],
                intent,
                sid=op["service_id"],
            )
            db.execute(
                "UPDATE hub_incident SET compensation_status='executing' WHERE id=%s",
                (intent["incident_id"],),
            )
            return
        require(
            not db.execute(
                """SELECT 1 FROM hub_compensation WHERE incident_id=%s AND version=%s
            AND status<>'completed'""",
                (intent["incident_id"], intent["version"]),
            ).fetchone()
        )
        db.execute(
            "UPDATE hub_incident SET compensation_status='completed' WHERE id=%s AND version=%s",
            (intent["incident_id"], intent["version"]),
        )
        note(db, op["project_id"], incident["id"], "All approved compensation receipts confirmed.")


def resolve(db, pid, iid, checks):
    """Independent close-out proofs are bound to this incident and the route that is actually live."""
    row = record(db, pid, "incidents", iid, lock=True)
    env = environment(db, pid)
    require(
        row["status"] != "closed"
        and row["compensation_status"] in (None, "completed")
        and impact.current(db, row, closing=True)
        and row["production_version"] == env["revision_id"]
        and row["production_version"]
        and checks.get("incident_id") == iid
        and checks.get("production_version") == env["revision_id"]
        and all(checks.get(test) is True for test in ("original_case", "new_orders", "backlog"))
        and (
            not row["linked_task"]
            or db.execute(
                """
                SELECT 1 FROM hub_task WHERE id=%s AND project_id=%s AND status='merged'""",
                (row["linked_task"], pid),
            ).fetchone()
        ),
        409,
        "incomplete",
        "Incident verification incomplete",
    )
    db.execute(
        "UPDATE hub_incident SET resolved=true,version=version+1,updated_at=now() WHERE id=%s", (iid,)
    )
    note(db, pid, iid, "Verified original case, new orders and existing backlog")
