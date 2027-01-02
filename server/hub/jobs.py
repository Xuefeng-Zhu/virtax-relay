"""One durable dispatch per external intent. A timeout is never permission to replay."""

from psycopg.types.json import Jsonb

from durable.engine import Conflict, Engine, UnknownOutcome

from ..db import uid
from . import capacity, pressure, sources
from .catalog import environment, record, service
from .identity import Problem, audit, digest, grant, require
from .lifecycle import epoch
from .store import QUEUE

ROLES = {
    kind: "owner"
    for kind in (
        "provision",
        "capture",
        "notify",
        "page",
        "investigate",
        "reproduce",
        "deploy",
        "recover",
        "compensate",
        "base",
        "base_init",
        "build",
        "deliver",
        "retire",
        "archive_freeze",
        "archive_release",
        "preview_suspend",
    )
}
ROLES["preview_resume"] = "viewer"
ROLES.update(
    {
        kind: "developer"
        for kind in (
            "fork",
            "qa",
            "agent",
            "suspend",
            "resume",
            "preview",
            "integrate",
            "restore",
            "sync",
        )
    }
)


def enqueue(db, access, key, kind, eid, intent, *, sid=None):
    pid, actor = access.project_id, access.actor_id
    require(grant(db, actor, pid, ROLES[kind]) == access, 403, "revoked", "Authorization changed")
    env = environment(db, pid, eid, lock=True, internal=True)
    sv = service(db, pid, sid)["version"] if sid else None
    source_gen = sources.generation(db, pid, sid) if sid and kind in sources.SOURCE_JOBS else None
    fingerprint = digest([kind, eid, sid, intent])
    previous = db.execute(
        """SELECT * FROM hub_operation WHERE project_id=%s AND actor_id=%s
        AND request_key=%s""",
        (pid, actor, key),
    ).fetchone()
    if previous:
        require(previous["digest"] == fingerprint, 409, "conflict", "Request key already bound")
        check(db, previous)
        return previous["id"]
    oid = uid("op")
    activation = epoch(db, pid, kind)
    db.execute(
        """INSERT INTO hub_operation(id,project_id,actor_id,actor_version,member_version,kind,
        request_key,digest,environment_id,generation,service_id,service_version,intent,status,feature_epoch,source_generation)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'queued',%s,%s)""",
        (
            oid,
            pid,
            actor,
            access.actor_version,
            access.member_version,
            kind,
            key,
            fingerprint,
            eid,
            env["generation"],
            sid,
            sv,
            Jsonb(intent),
            activation,
            source_gen,
        ),
    )
    graph = {
        "steps": {"apply": {"kind": "activity", "name": "hub." + kind, "attempts": 1, "backoff": 0}}
    }
    Engine(None, queue=QUEUE).start(
        pid, oid, graph, {"id": oid, "digest": fingerprint}, db=db, run_id=oid
    )
    audit(db, actor, pid, "queued", oid, kind=kind, digest=fingerprint)
    return oid


def _check_restore(db, op, target):
    pid, info = op["project_id"], op["intent"]
    # Match request_restore's lock order. Projection needs the task exclusively,
    # so concurrent restores must not both hold a share lock and then upgrade.
    task = record(db, pid, "tasks", info.get("task_id"), lock=True)
    source, snap = info.get("archive_source"), info.get("point_id")
    require(
        task["status"] in ("merged", "abandoned")
        and source != target["id"]
        and target["source_point"] == snap
        and db.execute(
            """WITH binding AS MATERIALIZED (
                SELECT a.archived_at, a.expires_at, p.expires_at AS point_expiry,
                       e.expires_at AS source_expiry
                FROM hub_archive a
                JOIN hub_point p ON p.id=a.point_id AND p.environment_id=a.environment_id
                JOIN hub_environment e ON e.id=a.environment_id AND e.project_id=p.project_id
                WHERE p.project_id=%s AND a.task_id=%s AND a.environment_id=%s AND a.point_id=%s
                  AND a.status='retained' AND p.status='ready' AND e.status='suspended'
                  AND e.source_point=p.id AND e.generation=p.generation
                  AND e.revision_id=p.revision_id AND p.revision_id=%s AND e.kind=%s
                  AND ((e.kind='task' AND e.id=%s) OR (e.kind='preview' AND EXISTS (
                      SELECT 1 FROM hub_candidate c WHERE c.task_id=a.task_id AND c.preview_id=e.id)))
                FOR SHARE OF a,p,e
            ) SELECT 1 FROM binding WHERE archived_at<=clock_timestamp()
              AND clock_timestamp()<LEAST(expires_at,archived_at+interval '168 hours',
                                           point_expiry,source_expiry,%s::timestamptz)""",
            (
                pid,
                task["id"],
                source,
                snap,
                target["revision_id"],
                target["kind"],
                task["environment_id"],
                task["expires_at"],
            ),
        ).fetchone(),
        410,
        "expired",
        "Recovery window closed or archive changed",
    )


def check(db, op):
    pid = op["project_id"]
    require(
        epoch(db, pid, op["kind"]) == op["feature_epoch"], 409, "disabled", "Project rollout changed"
    )
    access = grant(db, op["actor_id"], pid, ROLES[op["kind"]])
    require(
        access.member_version == op["member_version"] and access.actor_version == op["actor_version"],
        403,
        "revoked",
        "Authorization changed",
    )
    if op["kind"] in ("preview_suspend", "preview_resume") and op["status"] != "completed":
        from .preview_power import check as check_preview

        check_preview(db, op)
    env = environment(db, pid, op["environment_id"], internal=True)
    require(
        env["generation"] == op["generation"] and env["status"] != "retired",
        409,
        "fenced",
        "Environment writer changed",
    )
    if op["kind"] == "capture" and op["status"] == "queued":
        require(pressure.rolling_allowed(db, op), 409, "disabled", "Scheduled snapshots changed")
        if iid := op["intent"].get("incident_id"):
            require(
                db.execute(
                    """SELECT 1 FROM hub_incident WHERE project_id=%s AND id=%s
                    AND environment_id=%s AND status<>'closed' FOR SHARE""",
                    (pid, iid, env["id"]),
                ).fetchone(),
                409,
                "closed",
                "Incident is no longer active",
            )
    if op["kind"] == "investigate":
        info = op["intent"]
        reservation = require(
            db.execute(
                """SELECT c.host_id,e.observed->>'host' AS current_host,e.generation,p.generation AS captured
                FROM hub_capacity c
                JOIN hub_investigation v ON v.environment_id=c.environment_id AND v.node_id=c.node_id
                JOIN hub_incident i ON i.id=v.incident_id
                JOIN hub_environment e ON e.project_id=i.project_id AND e.id=i.environment_id
                JOIN hub_point p ON p.id=v.point_id AND p.environment_id=e.id AND p.project_id=i.project_id
                JOIN hub_investigation_pin r ON r.point_id=p.id AND r.owner_id=i.id
                WHERE c.environment_id=%s AND c.node_id=%s AND i.project_id=%s
                AND i.id=%s AND p.id=%s AND e.kind='production' AND c.state='pending'
                AND c.valid_until>extract(epoch FROM clock_timestamp()) FOR SHARE""",
                (op["environment_id"], info["node_id"], pid, info["incident_id"], info["point_id"]),
            ).fetchone(),
            409,
            "capacity",
            "Investigation reservation expired",
        )
        current = capacity._host(reservation["current_host"])
        require(
            reservation["host_id"] == info.get("target_host")
            and reservation["host_id"] not in {capacity._host(info["production_host"]), current}
            and (current or reservation["generation"] == reservation["captured"]),
            409,
            "capacity",
            "Investigation is not isolated from production",
        )
    if op["kind"] in ("base", "base_init") and "base_inputs" in op["intent"]:
        sources.check_base_catalog(db, op)
    if op["service_id"]:
        svc = service(db, pid, op["service_id"])
        require(svc["version"] == op["service_version"], 409, "fenced", "Service version changed")
        if op["kind"] in sources.SOURCE_JOBS:
            require(
                sources.generation(db, pid, op["service_id"]) == op.get("source_generation"),
                409,
                "source",
                "Repository authorization changed",
            )
    require(
        op["digest"] == digest([op["kind"], op["environment_id"], op["service_id"], op["intent"]]),
        409,
        "changed",
        "Intent changed",
    )
    if op["kind"] == "restore":
        _check_restore(db, op, env)
    if op["kind"] == "reproduce":
        from .reproduction import check as check_case

        check_case(db, op, env)
    if op["kind"] == "preview" and op["status"] != "completed":
        from . import development, qa

        task = record(db, pid, "tasks", op["intent"]["task_id"])
        item = development.candidate(db, task)
        require(
            task["run_id"] == op["id"]
            and task["status"] == "preparing_preview"
            and task["service_id"] == op["service_id"]
            and item["preview_id"] == op["environment_id"]
            and item["id"] == op["intent"]["candidate_id"]
            and item["digest"] == op["intent"]["digest"]
            and item["source_point"] == op["intent"]["point_id"],
            409,
            "qa",
            "Preview candidate changed",
        )
        qa.require_pass(db, task, item, op["service_version"])
    if (
        op["kind"] in ("agent", "preview")
        and op["intent"].get("repair_id")
        and op["status"] != "completed"
    ):
        from .repair import current

        task = record(db, pid, "tasks", op["intent"]["task_id"])
        require(
            task["run_id"] == op["id"] and current(db, access, task) == op["intent"]["repair_id"],
            409,
            "repair",
            "Automatic repair authorization changed",
        )


def operation(db, pid, oid):
    return require(
        db.execute(
            "SELECT * FROM hub_operation WHERE project_id=%s AND id=%s FOR UPDATE", (pid, oid)
        ).fetchone()
    )


def _unreserve(db, op):
    """No effect was dispatched. Let the next observation choose another host."""
    eid, pid = op["environment_id"], op["project_id"]
    if not db.execute(
        """UPDATE hub_environment e SET status='retired',source_point=NULL
        WHERE e.id=%s AND e.project_id=%s AND e.kind='investigation'
          AND e.generation=%s AND e.status='queued' AND e.source_point=%s
          AND NOT EXISTS (SELECT 1 FROM hub_resource WHERE environment_id=e.id)
          AND NOT EXISTS (SELECT 1 FROM hub_operation WHERE environment_id=e.id AND id<>%s)
          AND EXISTS (SELECT 1 FROM hub_capacity WHERE environment_id=e.id AND state='pending')
        RETURNING id""",
        (eid, pid, op["generation"], op["intent"].get("point_id"), op["id"]),
    ).fetchone():
        return
    capacity.release(db, eid)
    db.execute(
        """DELETE FROM hub_investigation WHERE environment_id=%s AND incident_id=%s
        AND diagnostics IS NULL""",
        (eid, op["intent"]["incident_id"]),
    )
    db.execute(
        """UPDATE hub_outbox SET status='queued',operation_id=NULL
        WHERE operation_id=%s AND project_id=%s AND action='investigate' AND status='dispatched'""",
        (op["id"], pid),
    )


class Unbuilt(Exception):
    """The approved Base builder failed before handing any work to a runtime."""


def _unbuilt(db, op):
    """Close a failed compilation only while the destination is provably unused."""
    pid, eid, oid = op["project_id"], op["environment_id"], op["id"]
    if (
        op["kind"] not in ("base", "base_init")
        or op["status"] != "running"
        or not op["intent"].get("base_inputs")
    ):
        return False
    if not db.execute(
        """UPDATE hub_environment e SET status='superseded',reason='Base compilation failed'
        WHERE e.project_id=%s AND e.id=%s AND e.generation=%s AND e.kind='development_base'
        AND e.status='queued' AND e.revision_id IS NULL
        AND NOT EXISTS (SELECT 1 FROM hub_resource WHERE environment_id=e.id)
        AND NOT EXISTS (SELECT 1 FROM hub_external_state WHERE project_id=%s AND scope=%s)
        RETURNING id""",
        (pid, eid, op["generation"], pid, "base-build/" + oid),
    ).fetchone():
        return False
    require(
        db.execute(
            """UPDATE hub_base_refresh SET status='failed' WHERE project_id=%s AND operation_id=%s
        AND status='dispatched' RETURNING service_id""",
            (pid, oid),
        ).fetchone()
    )
    db.execute("UPDATE hub_operation SET status='denied' WHERE id=%s", (oid,))
    audit(db, op["actor_id"], pid, "base.build_failed", oid)
    return True


def finish(db, op, receipt, project):
    require(
        receipt.get("operation_id") == op["id"]
        and receipt.get("digest") == op["digest"]
        and receipt.get("generation") == op["generation"]
        and receipt.get("external_id"),
        409,
        "receipt",
        "Receipt does not match the dispatched intent",
    )
    project(db, op, receipt)
    db.execute(
        "UPDATE hub_operation SET status='completed',receipt=%s,external_id=%s WHERE id=%s",
        (Jsonb(receipt), receipt["external_id"], op["id"]),
    )
    audit(db, op["actor_id"], op["project_id"], "completed", op["id"], receipt_digest=digest(receipt))
    # An automatic preview needs the same persisted QA receipt as a manual one.
    if op["kind"] == "qa" and op["intent"].get("repair_id"):
        from .repair import advance

        access = grant(db, op["actor_id"], op["project_id"], "developer")
        advance(db, access, op["intent"]["task_id"])


def _record_held_release(db, oid):
    db.execute(
        """INSERT INTO hub_activity(project_id,target_id,message)
        SELECT project_id,intent->>'target','Deployment outcome unknown. Awaiting reconciliation.'
        FROM hub_operation WHERE id=%s AND kind='deploy' AND status='held'""",
        (oid,),
    )


class Runner:
    def __init__(self, database, *, seconds=60):
        self.database = database
        self.engine = Engine(database, queue=QUEUE, lease_seconds=seconds)

    def claim(self, worker, kinds, oid=None):
        with self.database.connect() as db, db.transaction():
            lease = self.engine.claim(worker, ["hub." + k for k in kinds], run_id=oid, db=db)
            if lease is None:
                return None
            op = operation(db, lease.tenant, lease.run_id)
            try:
                check(db, op)
                require(op["status"] == "queued", 409, "state", "Expected a queued operation")
                if op["kind"] == "deploy":
                    from .runtime import assert_release

                    assert_release(db, op)
            except Problem as ex:
                self.engine.fail(lease, ex, db=db)
                db.execute("UPDATE hub_operation SET status='denied' WHERE id=%s", (op["id"],))
                if (
                    op["status"] == "queued"
                    and op["kind"] == "capture"
                    and op["intent"].get("incident_id")
                ):
                    pressure.release_unsent(db, op)
                if op["status"] == "queued" and op["kind"] in ("preview_suspend", "preview_resume"):
                    from .preview_power import cancel_queued

                    cancel_queued(db, op)
                if op["kind"] == "investigate" and ex.code == "capacity" and op["status"] == "queued":
                    _unreserve(db, op)
                if ex.code == "source" and op["status"] == "queued":
                    sources.cancel_queued(db, op)
                elif op["status"] == "queued" and (
                    op["kind"] == "preview" or (op["kind"] == "agent" and op["intent"].get("repair_id"))
                ):
                    from .repair import cancel_queued

                    cancel_queued(db, op)
                if op["kind"] == "deploy" and op["status"] == "queued":
                    from .runtime import cancel_dispatch

                    cancel_dispatch(db, op)
                if op["kind"] == "compensate" and op["status"] == "queued":
                    from .operations import cancel_compensation

                    cancel_compensation(db, op)
                if op["kind"] == "restore" and op["status"] == "queued":
                    # No driver ran. Only retire this request's empty destination.
                    # A lost reply instead stays held and continues to pin its source.
                    db.execute(
                        """UPDATE hub_environment e SET status='retired',source_point=NULL
                        WHERE e.project_id=%s AND e.id=%s AND e.generation=%s AND e.status='queued'
                        AND e.kind IN ('task','preview') AND e.id<>%s AND e.source_point=%s
                        AND NOT EXISTS (SELECT 1 FROM hub_resource WHERE environment_id=e.id)
                        AND NOT EXISTS (SELECT 1 FROM hub_operation WHERE environment_id=e.id AND id<>%s)""",
                        (
                            op["project_id"],
                            op["environment_id"],
                            op["generation"],
                            op["intent"].get("archive_source"),
                            op["intent"].get("point_id"),
                            op["id"],
                        ),
                    )
                audit(db, op["actor_id"], op["project_id"], "denied", op["id"], reason=ex.code)
                return None
            db.execute("UPDATE hub_operation SET status='running' WHERE id=%s", (op["id"],))
            return lease

    def guard(self, lease, db=None):
        if db is None:
            with self.database.connect() as conn, conn.transaction():
                return self.guard(lease, conn)
        self.engine.fence(db, lease)
        op = operation(db, lease.tenant, lease.run_id)
        check(db, op)
        return op

    def execute(self, lease, driver):
        # Drivers must repeat guard() immediately before each external mutation.
        # Journal and project updates participate in the same transaction as the receipt.
        try:
            with self.engine.maintain(lease):
                op = self.guard(lease)
                if op["kind"] == "capture":
                    pressure.before_cut(self.database, op)
                receipt = driver.apply(op, lambda: self.guard(lease))
            with self.database.connect() as db, db.transaction():
                op = self.guard(lease, db)
                finish(db, op, receipt, driver.project)
                self.engine.complete(lease, receipt, db=db)
            return receipt
        except Exception as exc:
            try:
                with self.database.connect() as db, db.transaction():
                    if isinstance(exc, pressure.Skipped):
                        current = self.guard(lease, db)
                        pressure.record_skip(db, current, str(exc))
                        self.engine.fail(lease, exc, db=db)
                        return {"skipped": str(exc)}
                    if isinstance(exc, Unbuilt):
                        self.engine.fence(db, lease)
                        if _unbuilt(db, operation(db, lease.tenant, lease.run_id)):
                            self.engine.fail(lease, exc, db=db)
                            return {"unbuilt": True}
                    self.engine.fail(lease, UnknownOutcome(), db=db)
                    db.execute("UPDATE hub_operation SET status='held' WHERE id=%s", (lease.run_id,))
                    _record_held_release(db, lease.run_id)
            except Conflict:
                pass
            raise UnknownOutcome("Verify externally before continuing") from exc

    def recover_expired(self, pid, oid):
        """Fence a vanished worker without ever claiming its effect for replay."""
        with self.database.connect() as db, db.transaction():
            if not db.execute(
                """SELECT 1 FROM hub_operation o JOIN dw_runs r ON r.id=o.id
                WHERE o.project_id=%s AND o.id=%s AND o.status='running'
                AND r.tenant=o.project_id AND r.queue=%s FOR UPDATE OF r""",
                (pid, oid, QUEUE),
            ).fetchone():
                return
            # The engine rechecks expiry under the run lock. No activity names
            # are offered, so even a concurrent heartbeat cannot trigger a write.
            self.engine.claim("hub-recovery", [], run_id=oid, db=db)
            held = db.execute(
                """UPDATE hub_operation o SET status='held' FROM dw_steps s
                WHERE o.project_id=%s AND o.id=%s AND o.status='running'
                AND s.run_id=o.id AND s.path='apply' AND s.status='held'
                AND s.reconcilable RETURNING o.actor_id""",
                (pid, oid),
            ).fetchone()
            if held:
                _record_held_release(db, oid)
                audit(db, held["actor_id"], pid, "lease_expired", oid)

    def reconcile(self, pid, oid, driver):
        with self.database.connect() as db, db.transaction():
            op = operation(db, pid, oid)
            check(db, op)
            if op["status"] == "completed":
                return op["receipt"]
            require(
                db.execute(
                    """SELECT 1 FROM dw_steps WHERE run_id=%s AND path='apply' AND status='held'
                AND reconcilable""",
                    (oid,),
                ).fetchone(),
                409,
                "state",
                "No receipt pending",
            )
        receipt = driver.lookup(op)
        if receipt is None:
            return None
        with self.database.connect() as db, db.transaction():
            self.engine.reconcile(pid, oid, "apply", oid, op["actor_id"], receipt, db=db)
            current = operation(db, pid, oid)
            check(db, current)
            if current["status"] != "completed":
                finish(db, current, receipt, driver.project)
            return receipt
