"""Optional operator policy for bounded repairs. No external effect or compensation approval."""

import re

from . import development, investigation, operations, reproduction, sources
from .catalog import record, service
from .identity import Problem, audit, digest, grant, require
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
    evidence = investigation.evidence(db, pid, iid, proof.get("evidence_digest"))
    require(
        proof.get("incident_id") == iid
        and proof.get("service_id") == inc["service_id"]
        and type(proof.get("budget")) is int
        and type(proof.get("already_fixed")) is bool
        and type(proof.get("reproduced")) is bool
        and isinstance(proof.get("plan_digest"), str)
        and re.fullmatch(r"[a-f0-9]{64}", proof["plan_digest"]),
        409,
        "repair",
        "Unbound repair or stale diagnostic evidence",
    )
    feature_epoch = epoch(db, pid, "investigate")
    epoch(db, pid, "agent")
    svc = operations.repair_source(db, inc, proof)
    if not svc:
        return None
    receipt_digest = reproduction.verify(db, access, iid, proof)
    tid = operations.start_repair(db, access, inc, proof)
    db.execute(
        """INSERT INTO hub_repair(incident_id,task_id,plan_digest,case_digest,actor_id,
        actor_version,member_version,service_version,feature_epoch,incident_version,evidence_digest,
        reproduction_id,reproduction_digest)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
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
            inc["incident_version"],
            evidence["evidence_digest"],
            proof["reproduction_id"],
            receipt_digest,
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
        reproduction=proof["reproduction_id"],
    )
    return tid


def current(db, access, task):
    """Check the authorization that permitted unattended edits on this exact incident."""
    pid, tid = access.project_id, task["id"]
    if access.role != "owner":
        return None
    scope = db.execute(
        """SELECT r.* FROM hub_repair r JOIN hub_incident i ON r.incident_id=i.id
        JOIN hub_feature f ON i.project_id=f.project_id AND f.feature='investigation'
        WHERE r.task_id=%s AND i.project_id=%s AND i.status='investigating' AND i.linked_task=r.task_id
        AND i.incident_version=r.incident_version AND i.service_id=%s AND i.severity IN ('P0','P1')
        AND f.enabled AND r.feature_epoch=f.epoch FOR SHARE""",
        (tid, pid, task["service_id"]),
    ).fetchone()
    if not scope or not (
        scope["actor_id"] == access.actor_id
        and scope["actor_version"] == access.actor_version
        and scope["member_version"] == access.member_version
        and scope["plan_digest"] == digest(task["plan"])
        and scope["service_version"] == service(db, pid, task["service_id"])["version"]
    ):
        return
    try:
        investigation.evidence(db, pid, scope["incident_id"], scope["evidence_digest"])
        reproduction.recheck(db, task, scope)
    except Problem as exc:
        # Withdraw unattended authority without losing a completed QA result.
        if exc.code not in ("evidence", "isolation", "reproduction"):
            raise
        return None
    return scope["incident_id"]


def cancel_queued(db, op):
    """A denied claim never reached a worker. Restore only that pending decision."""
    pid, tid = op["project_id"], op["intent"]["task_id"]
    task = record(db, pid, "tasks", tid, lock=True)
    if task["run_id"] != op["id"]:
        return
    if op["kind"] == "preview":
        eid = op["environment_id"]
        if not db.execute(
            """UPDATE hub_environment SET status='retired',source_point=NULL
            WHERE project_id=%s AND id=%s AND kind='preview' AND status='queued' AND generation=%s
            AND NOT EXISTS (SELECT 1 FROM hub_resource WHERE environment_id=%s)
            AND NOT EXISTS (SELECT 1 FROM hub_operation WHERE environment_id=%s AND id<>%s)
            RETURNING id""",
            (pid, eid, op["generation"], eid, eid, op["id"]),
        ).fetchone():
            return
        db.execute(
            "UPDATE hub_candidate SET preview_id=NULL WHERE task_id=%s AND id=%s AND preview_id=%s",
            (tid, task["candidate_id"], eid),
        )
        state = "passed"
    else:
        state = "plan_review"
        db.execute(
            "UPDATE hub_steer SET status='not_applied' WHERE run_id=%s AND status='queued'", (op["id"],)
        )
    reason = (
        "Automatic repair authorization changed. Review before continuing."
        if op["intent"].get("repair_id")
        else "Preview authorization or QA changed. Review before continuing."
    )
    db.execute(
        "UPDATE hub_task SET status=%s,reason=%s,version=version+1,updated_at=now() WHERE id=%s",
        (state, reason, tid),
    )
    development.note(db, pid, tid, reason)


def advance(db, access, tid):
    """Recheck each boundary. A scope change leaves the regular human review in place."""
    pid = access.project_id
    task = record(db, pid, "tasks", tid, lock=True)
    if task["status"] not in ("plan_review", "passed") or access.role != "owner":
        return
    incident = current(db, access, task)
    if not incident:
        return
    features = {
        r["feature"]
        for r in db.execute(
            "SELECT feature FROM hub_feature WHERE enabled AND project_id=%s FOR SHARE", (pid,)
        )
    }
    action = "approve_plan" if task["status"] == "plan_review" else "share_preview"
    if action not in development.allow(db, access, task, features) or sources.task_issue(db, task):
        return
    request = Action(action=action, version=task["version"], candidate_id=task["candidate_id"])
    development.command(
        db, access, task, request, f"repair/{tid}/{action}/{task['version']}", repair_id=incident
    )
    audit(db, access.actor_id, pid, "repair." + action, tid, incident=incident)
