"""Optional operator policy for bounded repairs. No external effect or compensation approval."""

import re

from . import development, operations
from .catalog import record, service
from .identity import audit, digest, grant, require
from .lifecycle import epoch
from .models import Action


def authorize(db, access, iid, proof):
    pid = access.project_id
    require(grant(db, access.actor_id, pid, "owner") == access)
    inc = record(db, pid, "incidents", iid, lock=True)
    if inc["linked_task"]:
        return inc["linked_task"]
    if inc["status"] != "investigating" or inc["severity"] not in ("P0", "P1"):
        return None
    original = require(
        db.execute(
            """SELECT i.diagnostics FROM hub_investigation i
        JOIN hub_environment e ON i.environment_id=e.id
        WHERE i.incident_id=%s AND e.project_id=%s AND e.kind='investigation'
        AND e.status='ready' FOR SHARE""",
            (iid, pid),
        ).fetchone()
    )["diagnostics"]
    require(
        original["investigable"] is True
        and proof["evidence_digest"] == original["evidence_digest"]
        and proof.get("incident_id") == iid
        and proof.get("service_id") == inc["service_id"]
        and type(proof.get("budget")) is int
        and proof.get("already_fixed") is False
        and proof.get("reproduced") is True
        and re.fullmatch(r"[a-f0-9]{64}", proof["plan_digest"]),
        409,
        "repair",
        "Unbound repair or stale diagnostic evidence",
    )
    feature_epoch = epoch(db, pid, "investigate")
    epoch(db, pid, "agent")
    tid = operations.repair(db, access, iid, proof)
    if tid:
        svc = service(db, pid, inc["service_id"])
        db.execute(
            """INSERT INTO hub_repair(incident_id,task_id,plan_digest,case_digest,actor_id,
            actor_version,member_version,service_version,feature_epoch)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                iid,
                tid,
                proof["plan_digest"],
                proof["sanitized_case"],
                access.actor_id,
                access.actor_version,
                access.member_version,
                svc["version"],
                feature_epoch,
            ),
        )
        audit(
            db,
            access.actor_id,
            pid,
            "repair.authorized",
            tid,
            incident=iid,
            case=proof["sanitized_case"],
        )
    return tid


def advance(db, access, tid):
    """Recheck each boundary. A scope change leaves the regular human review in place."""
    pid = access.project_id
    task = record(db, pid, "tasks", tid, lock=True)
    if task["status"] not in ("plan_review", "passed") or access.role != "owner":
        return
    scope = db.execute(
        """SELECT r.* FROM hub_repair r JOIN hub_incident i ON r.incident_id=i.id
        JOIN hub_feature f ON i.project_id=f.project_id AND f.feature='investigation'
        WHERE r.task_id=%s AND i.project_id=%s AND i.status='investigating' AND i.linked_task=r.task_id
        AND f.enabled AND r.feature_epoch=f.epoch FOR SHARE""",
        (tid, pid),
    ).fetchone()
    if not scope or not (
        scope["actor_id"] == access.actor_id
        and scope["actor_version"] == access.actor_version
        and scope["member_version"] == access.member_version
        and scope["plan_digest"] == digest(task["plan"])
        and scope["service_version"] == service(db, pid, task["service_id"])["version"]
    ):
        return
    features = {
        r["feature"]
        for r in db.execute(
            "SELECT feature FROM hub_feature WHERE enabled AND project_id=%s FOR SHARE", (pid,)
        )
    }
    action = "approve_plan" if task["status"] == "plan_review" else "share_preview"
    if action not in development.allow(db, access, task, features):
        return
    request = Action(action=action, version=task["version"], candidate_id=task["candidate_id"])
    development.command(db, access, task, request, f"repair/{tid}/{action}/{task['version']}")
    audit(db, access.actor_id, pid, "repair." + action, tid, incident=scope["incident_id"])
