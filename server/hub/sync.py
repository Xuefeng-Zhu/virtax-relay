"""Manual rebase of a suspended workspace. Migrations run on a separate private copy."""

from . import workspace
from .catalog import environment, record
from .identity import require
from .jobs import enqueue
from .lifecycle import point


def target(db, task):
    if task["status"] != "suspended" or not task["base_point"]:
        return None
    return db.execute(
        """SELECT b.* FROM hub_base b JOIN hub_point p ON p.id=b.point_id
        WHERE b.project_id=%s AND b.version>%s AND p.status='ready'
        AND (p.expires_at IS NULL OR p.expires_at>clock_timestamp()) FOR SHARE""",
        (task["project_id"], task["base_version"]),
    ).fetchone()


def start(db, access, task, key):
    pid, eid = access.project_id, task["environment_id"]
    new_base = require(target(db, task), 409, "base", "No newer Development Base")
    env = environment(db, pid, eid, lock=True)
    prior = point(db, pid, env["source_point"])
    require(
        env["kind"] == "task"
        and env["status"] == "suspended"
        and prior["environment_id"] == eid
        and prior["generation"] <= env["generation"]
    )
    point(db, pid, task["base_point"])
    db.execute("UPDATE hub_environment SET status='syncing',generation=generation+1 WHERE id=%s", (eid,))
    intent = dict(
        task_id=task["id"],
        branch_id=task["branch_id"],
        old_base=task["base_point"],
        prior=prior["id"],
        new_base=new_base["point_id"],
        version=new_base["version"],
    )
    oid = enqueue(db, access, key, "sync", eid, intent, sid=task["service_id"])
    db.execute(
        "INSERT INTO hub_baseline_sync VALUES (%s,%s,%s,%s,%s,'queued')",
        (oid, task["id"], prior["id"], new_base["point_id"], new_base["version"]),
    )
    db.execute(
        "UPDATE hub_task SET status='syncing',version=version+1,run_id=%s,reason=NULL WHERE id=%s",
        (oid, task["id"]),
    )


class Sync:
    """The adapter can only stage against the prior copy, never mutate its parent."""

    def __init__(self, provider):
        self.provider = provider

    def apply(self, op, guard):
        guard()
        info = op["intent"]
        base, local, upstream = (
            self.provider.read(op, info[k]) for k in ("old_base", "prior", "new_base")
        )
        merged, conflicts = workspace.merge(base, local, upstream)
        if conflicts:
            return self._receipt(op, {"conflicts": len(conflicts), "point_id": info["prior"]})
        guard()
        result = self.provider.stage(op, merged, guard)
        return self._verify(op, result, workspace.tree_digest(merged))

    def lookup(self, op):
        result = self.provider.lookup(op)
        if not result:
            return None
        info = op["intent"]
        merged, conflicts = workspace.merge(
            *(self.provider.read(op, info[k]) for k in ("old_base", "prior", "new_base"))
        )
        require(not conflicts)
        return self._verify(op, result, workspace.tree_digest(merged))

    def _verify(self, op, result, expected):
        require(
            result.get("operation_id") == op["id"]
            and result.get("tree") == expected
            and result.get("migration_key") == op["id"]
            and result.get("source_point") == op["intent"]["prior"]
            and result.get("target_point") == op["intent"]["new_base"]
            and result.get("data_preserved") is True
            and result.get("isolated") is True
            and result.get("migrations_applied_once") is True
            and result.get("point_id")
        )
        return self._receipt(op, {"point_id": result["point_id"], "tree": expected, "conflicts": 0})

    @staticmethod
    def _receipt(op, result):
        return dict(
            result,
            operation_id=op["id"],
            generation=op["generation"],
            digest=op["digest"],
            external_id=result["point_id"],
        )

    @staticmethod
    def project(db, op, receipt):
        from .development import note

        info = op["intent"]
        pid, eid = op["project_id"], op["environment_id"]
        task = record(db, pid, "tasks", info["task_id"], lock=True)
        env = environment(db, pid, eid, lock=True)
        require(
            task["run_id"] == op["id"]
            and env["source_point"] == info["prior"]
            and env["status"] == "syncing"
        )
        prior = point(db, pid, info["prior"])
        snap = point(db, pid, receipt["point_id"])
        require(snap["environment_id"] == eid)
        if receipt["conflicts"]:
            require(snap["id"] == prior["id"])
            reason = "Sync conflict. Resume the original snapshot or retry with a newer base."
            state = "conflict"
        else:
            require(
                snap["generation"] == op["generation"]
                and snap["captured_at"] >= op["created_at"]
                and snap["manifest"].get("tree") == receipt["tree"]
                and snap["manifest"].get("base_point") == info["new_base"]
            )
            db.execute(
                """UPDATE hub_task SET before_point=%s,base_point=%s,base_version=%s WHERE id=%s""",
                (snap["id"], info["new_base"], info["version"], task["id"]),
            )
            reason = None
            state = "synced"
        db.execute(
            "UPDATE hub_environment SET status='suspended',source_point=%s,revision_id=%s WHERE id=%s",
            (snap["id"], snap["revision_id"], eid),
        )
        db.execute(
            """UPDATE hub_task SET status='suspended',version=version+1,updated_at=now(),reason=%s
            WHERE id=%s""",
            (reason, task["id"]),
        )
        db.execute("UPDATE hub_baseline_sync SET status=%s WHERE operation_id=%s", (state, op["id"]))
        note(db, pid, task["id"], reason or f"Synced to Development Base v{info['version']}")
