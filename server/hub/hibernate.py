"""Preserve a development VM before surrendering its writable disks and compute."""

from datetime import datetime

from ..hub_virtax import Intent
from . import development, retention
from .catalog import environment
from .identity import require
from .lifecycle import point, retain
from .runtime import Journal
from .virtax import Runtime

STATES = {
    "suspend": "suspending",
    "preview_suspend": "suspending",
    "archive_freeze": "freezing",
    "archive_release": "suspended",
}


class Hibernate:
    """Use the original allocation journal for ownership and a separate release journal."""

    def __init__(self, platform):
        self.platform = platform
        self.database = platform.database

    def _allocation(self, op):
        pid, eid = op["project_id"], op["environment_id"]
        with self.database.connect() as db, db.transaction():
            env = environment(db, pid, eid, internal=True)
            require(
                env["kind"] in ("task", "preview")
                and env["generation"] == op["generation"]
                and env["status"] == STATES[op["kind"]]
            )
            record = require(
                db.execute(
                    """SELECT j.state,o.id,r.external_id,r.generation FROM hub_resource r
                JOIN hub_operation o ON o.project_id=r.project_id AND o.environment_id=r.environment_id
                  AND o.external_id=r.external_id AND o.generation=r.generation
                JOIN hub_external_state j ON j.project_id=o.project_id AND j.scope='virtax/' || o.id
                WHERE r.project_id=%s AND r.environment_id=%s AND r.kind='vm'
                  AND r.released_at IS NULL AND r.generation<%s AND o.status='completed'
                  AND o.kind IN ('fork','resume','preview','preview_resume') AND o.intent->>'task_id'=%s""",
                    (pid, eid, op["generation"], op["intent"]["task_id"]),
                ).fetchone()
            )
            if op["kind"] == "archive_release":
                require(env["source_point"] == op["intent"]["point_id"])
                require(
                    db.execute(
                        """SELECT 1 FROM hub_archive WHERE task_id=%s AND environment_id=%s
                    AND point_id=%s AND status IN ('retained','cleanup_due')""",
                        (op["intent"]["task_id"], eid, env["source_point"]),
                    ).fetchone()
                )
                snap = point(db, pid, env["source_point"])
                require(snap["environment_id"] == eid and snap["generation"] == op["generation"])
                record["manifest"] = snap["manifest"]
        row = record["state"]["environments"][eid]
        require(
            row["machine_id"] == record["external_id"]
            and row["operation_id"] == record["id"]
            and row["generation"] == record["generation"]
            and row["environment_id"] == eid
            and row["status"] == "active"
            and not row["cold"]
        )
        return record

    def _check_cut(self, op, allocation, snap, manifest):
        """Check the sealed, shared Point again immediately before releasing compute."""
        platform = self.platform
        capture_id = manifest["capture_id"]
        journal = Journal(self.database, op, f"virtax/{capture_id}/checkpoint", None)
        state = journal.state
        row = state["points"][capture_id]
        machine = allocation["external_id"]
        require(
            row["status"] == "ready"
            and row["machine_id"] == machine
            and row["environment_id"] == op["environment_id"]
            and row["generation"] == op["generation"]
            and row["point_id"] == snap
            and row["frozen"] == manifest["frozen"]
            and row["evidence"]["memory"] == manifest["memory"]
            and row["disks"] == allocation["state"]["environments"][op["environment_id"]]["disks"]
        )
        runtime, intent = platform._runtime(op, machine, journal, lambda: None, detached=True)
        runtime._safe_point(runtime._admit(intent, "release-preflight"), row)

    def _release(self, op, allocation, guard):
        platform = self.platform
        eid = op["environment_id"]
        journal = Journal(self.database, op, "virtax/" + op["id"] + "/release", guard)
        if guard is None and journal.version is None:
            return False
        if journal.version is None:
            journal.state.update(allocation["state"])
        state = journal.state
        parent = state["binding"][1]
        row = state["environments"][eid]
        require(
            row["operation_id"] == allocation["id"] and row["machine_id"] == allocation["external_id"]
        )

        def admission(_, action):
            if guard:
                guard()
            placement = platform.placement(op, parent, action)
            require([placement.target_worker, placement.target_host] == state["target"])
            return placement

        intent = Intent(op["id"], eid, op["generation"], op["actor_id"], "guarded", parent)
        runtime = Runtime(
            platform.client, state=state, guard=admission, journal=journal, guest=platform.guest
        )
        runtime._admit(intent, "release")
        if guard is not None:
            require(journal.version is None)
            runtime._cleanup(intent, row)
        return (
            row["status"] in ("releasing", "released")
            and all(slot.get("deleting") for slot in row["resources"].values())
            and not runtime._owned(row)
        )

    def _run(self, op, guard):
        allocation = self._allocation(op)
        kind = op["kind"]
        machine = allocation["external_id"]
        if kind == "archive_release":
            snap, manifest = op["intent"]["point_id"], allocation["manifest"]
        else:
            result = self.platform.checkpoint(op, machine, guard, owner=allocation["id"])
            if not result:
                return None
            snap, manifest = result["point_id"], result["manifest"]
        self._check_cut(op, allocation, snap, manifest)
        release = kind != "archive_freeze"
        if release and not self._release(op, allocation, guard):
            return None
        receipt = dict(
            operation_id=op["id"],
            digest=op["digest"],
            generation=op["generation"],
            external_id=machine if kind == "archive_release" else snap,
            point_id=snap,
            released=release,
            frozen=True,
        )
        if kind != "archive_release":
            receipt.update(manifest=manifest, captured_at=result["captured_at"].isoformat())
        return receipt

    def apply(self, op, guard):
        guard()
        return require(self._run(op, guard))

    def lookup(self, op):
        return self._run(op, None)

    @staticmethod
    def project(db, op, receipt):
        if op["kind"] != "archive_release":
            require(receipt["manifest"]["capture_id"] == op["id"])
            retain(
                db,
                op["project_id"],
                op["environment_id"],
                receipt["point_id"],
                receipt["manifest"],
                datetime.fromisoformat(receipt["captured_at"]),
            )
        if op["kind"] == "preview_suspend":
            from . import preview_power

            return preview_power.project(db, op, receipt)
        project = development.project if op["kind"] == "suspend" else retention.project
        project(db, op, receipt)
