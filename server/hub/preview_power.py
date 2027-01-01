"""Suspend and resume one fixed review without replacing its candidate or editing its Task."""

from ..db import uid
from ..hub_preview import _candidate
from .catalog import environment
from .identity import require
from .jobs import enqueue
from .lifecycle import epoch, point


def context(db, pid, cid, *, running=False, lock=True):
    # Use archive's task-before-environment lock order. A newer Task version
    # doesn't supersede a link to a review that has already been shared.
    epoch(db, pid, "preview")
    task = require(
        db.execute(
            """SELECT t.id,t.status,t.expires_at FROM hub_task t
        JOIN hub_candidate c ON (c.project_id,c.task_id)=(t.project_id,t.id)
        WHERE t.project_id=%s AND c.id=%s FOR SHARE OF t""",
            (pid, cid),
        ).fetchone()
    )
    # A mutation already in flight must finish before archive can seal this
    # environment. Never start a new one after abandonment or merge.
    require(
        running or (task["status"] not in ("abandoned", "archived", "merged") and not task["expires_at"])
    )
    candidate = _candidate(db, pid, cid)
    require(candidate["task_id"] == task["id"])
    env = environment(db, pid, candidate["preview_id"], lock=lock)
    require(env["kind"] == "preview" and not env["expires_at"])
    require(
        not db.execute(
            "SELECT 1 FROM hub_candidate WHERE project_id=%s AND preview_id=%s AND id<>%s",
            (pid, env["id"], cid),
        ).fetchone()
    )
    return candidate, env


def _intent(candidate):
    return dict(task_id=candidate["task_id"], candidate_id=candidate["id"], digest=candidate["digest"])


def suspend(db, access, cid, expected_digest):
    candidate, env = context(db, access.project_id, cid)
    require(candidate["digest"] == expected_digest, 409, "stale", "Build changed")
    require(
        env["status"] == "ready" and env["source_point"] == candidate["source_point"],
        409,
        "state",
        "Preview is not ready",
    )
    eid = env["id"]
    vm = require(
        db.execute(
            """SELECT external_id FROM hub_resource WHERE project_id=%s AND environment_id=%s
        AND kind='vm' AND generation=%s AND released_at IS NULL FOR SHARE""",
            (access.project_id, eid, env["generation"]),
        ).fetchone()
    )
    db.execute(
        """UPDATE hub_environment SET status='suspending',generation=generation+1,
        updated_at=clock_timestamp() WHERE id=%s""",
        (eid,),
    )
    return enqueue(
        db,
        access,
        uid("sleep"),
        "preview_suspend",
        eid,
        dict(_intent(candidate), vm_id=vm["external_id"]),
    )


def _checkpoint(db, pid, candidate, env):
    snap = point(db, pid, env["source_point"])
    require(
        snap["environment_id"] == env["id"]
        and snap["generation"] == env["generation"]
        and snap["revision_id"] == env["revision_id"]
        and db.execute(
            """SELECT 1 FROM hub_operation WHERE project_id=%s AND environment_id=%s
                AND generation=%s AND id=%s AND kind='preview_suspend' AND status='completed'
                AND external_id=%s AND intent->>'candidate_id'=%s AND intent->>'digest'=%s""",
            (
                pid,
                env["id"],
                env["generation"],
                snap["manifest"].get("capture_id"),
                snap["id"],
                candidate["id"],
                candidate["digest"],
            ),
        ).fetchone(),
        409,
        "uncertain",
        "Preview restore point is invalid",
    )
    require(
        not db.execute(
            """SELECT 1 FROM hub_resource WHERE project_id=%s AND environment_id=%s
           AND kind='vm' AND released_at IS NULL""",
            (pid, env["id"]),
        ).fetchone(),
        409,
        "uncertain",
        "Previous preview VM is not released",
    )
    return snap["id"]


def pending(db, access, cid, expected_digest):
    """The environment lock serializes the first wake across members."""
    pid = access.project_id
    candidate, env = context(db, pid, cid)
    require(candidate["digest"] == expected_digest, 409, "stale", "Build changed")
    status = env["status"]
    if status == "ready":
        return False
    if status in ("suspending", "resuming"):
        kind = "preview_suspend" if status == "suspending" else "preview_resume"
        operations = db.execute(
            """SELECT status,intent FROM hub_operation WHERE project_id=%s
            AND environment_id=%s AND generation=%s AND kind=%s
            AND status IN ('queued','running','held')""",
            (pid, env["id"], env["generation"], kind),
        ).fetchall()
        require(
            len(operations) == 1
            and operations[0]["status"] in ("queued", "running")
            and _intent(candidate).items() <= operations[0]["intent"].items(),
            409,
            "uncertain",
            "Preview operation requires reconciliation",
        )
        return True
    require(status == "suspended", 409, "unavailable", "Preview cannot be woken")
    snap = _checkpoint(db, pid, candidate, env)
    # Suspension already fenced the previous generation, including its tickets.
    db.execute(
        "UPDATE hub_environment SET status='resuming',updated_at=clock_timestamp() WHERE id=%s",
        (env["id"],),
    )
    enqueue(
        db, access, uid("wake"), "preview_resume", env["id"], dict(_intent(candidate), point_id=snap)
    )
    return True


def check(db, op):
    pid, intent = op["project_id"], op["intent"]
    candidate, env = context(
        db, pid, intent["candidate_id"], running=op["status"] in ("running", "held"), lock=False
    )
    require(env["id"] == op["environment_id"] and _intent(candidate).items() <= intent.items())
    if op["kind"] == "preview_resume":
        require(
            env["status"] == "resuming" and _checkpoint(db, pid, candidate, env) == intent["point_id"]
        )
    else:
        require(
            env["status"] == "suspending"
            and env["source_point"] == candidate["source_point"]
            and db.execute(
                """SELECT 1 FROM hub_resource WHERE project_id=%s AND environment_id=%s
                 AND generation=%s AND kind='vm' AND external_id=%s AND released_at IS NULL""",
                (pid, env["id"], op["generation"] - 1, intent["vm_id"]),
            ).fetchone()
        )
    return candidate


def cancel_queued(db, op):
    """Only a denied, never-dispatched operation may rewind its reservation."""
    sleep = op["kind"] == "preview_suspend"
    db.execute(
        """UPDATE hub_environment e SET status=%s,generation=generation-%s,updated_at=clock_timestamp()
        WHERE e.project_id=%s AND e.id=%s AND e.kind='preview' AND e.generation=%s AND e.status=%s
        AND NOT EXISTS (SELECT 1 FROM hub_operation o WHERE o.environment_id=e.id
           AND o.id<>%s AND o.generation=e.generation AND o.status IN ('queued','running','held'))""",
        (
            "ready" if sleep else "suspended",
            int(sleep),
            op["project_id"],
            op["environment_id"],
            op["generation"],
            "suspending" if sleep else "resuming",
            op["id"],
        ),
    )


def project(db, op, receipt):
    pid, eid, info = op["project_id"], op["environment_id"], op["intent"]
    candidate = check(db, op)
    snap = receipt["point_id"]
    if op["kind"] == "preview_suspend":
        checkpoint = point(db, pid, snap)
        require(
            receipt["released"] is True
            and receipt["frozen"] is True
            and receipt["external_id"] == snap
            and checkpoint["environment_id"] == eid
            and checkpoint["generation"] == op["generation"]
            and checkpoint["captured_at"] >= op["created_at"]
        )
        require(
            db.execute(
                """UPDATE hub_resource SET released_at=clock_timestamp()
            WHERE project_id=%s AND environment_id=%s AND generation=%s AND kind='vm'
            AND external_id=%s AND released_at IS NULL RETURNING external_id""",
                (pid, eid, op["generation"] - 1, info["vm_id"]),
            ).fetchone()
        )
        status, source = "suspended", snap
    else:
        require(
            op["kind"] == "preview_resume"
            and receipt["point_id"] == info["point_id"]
            and receipt["isolated"] is True
            and receipt["production_access"] is False
            and receipt["ready"] is True
        )
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,project_id,environment_id,generation)
            VALUES ('vm',%s,%s,%s,%s)""",
            (receipt["external_id"], pid, eid, op["generation"]),
        )
        # Keep the candidate's immutable starting Point. Only this detached
        # checkpoint is due for the normal reference-aware collector.
        db.execute(
            "UPDATE hub_point SET expires_at=clock_timestamp() WHERE id=%s AND environment_id=%s",
            (snap, eid),
        )
        status, source = "ready", candidate["source_point"]
    db.execute(
        "UPDATE hub_environment SET status=%s,source_point=%s,updated_at=clock_timestamp() WHERE id=%s",
        (status, source, eid),
    )
