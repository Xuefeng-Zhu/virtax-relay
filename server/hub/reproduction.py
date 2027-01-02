"""Run a sanitized incident case on a clean Base before a repair Task exists."""

import re

from . import investigation, jobs
from .catalog import record
from .identity import digest, require
from .lifecycle import epoch, fork


def _current(db, pid, iid, sid, evidence):
    incident = record(db, pid, "incidents", iid, lock=True)
    require(
        incident["service_id"] == sid
        and incident["severity"] in ("P0", "P1")
        and not incident["linked_task"],
        409,
        "incident",
        "Incident scope changed",
    )
    investigation.evidence(db, pid, iid, evidence)
    return require(
        db.execute(
            """SELECT b.point_id,b.version,p.manifest,p.revision_id FROM hub_base b
            JOIN hub_point p ON p.project_id=b.project_id AND p.id=b.point_id
            JOIN hub_environment e ON e.project_id=b.project_id AND e.id=p.environment_id
            WHERE b.project_id=%s AND p.status='ready'
            AND (p.expires_at IS NULL OR p.expires_at>clock_timestamp())
            AND e.kind='development_base' AND e.status='ready'
            AND e.generation=p.generation AND e.revision_id=p.revision_id
            AND p.manifest->'synthetic_only'='true'::jsonb
            AND p.manifest->'production_access'='false'::jsonb FOR SHARE""",
            (pid,),
        ).fetchone(),
        409,
        "reproduction",
        "No clean Development Base available",
    )


def queue(db, access, iid, sid, evidence, case):
    pid = access.project_id
    require(access.role == "owner" and re.fullmatch("[a-f0-9]{64}", case))
    base = _current(db, pid, iid, sid, evidence)
    intent = dict(
        incident_id=iid,
        evidence_digest=evidence,
        digest=case,
        point_id=base["point_id"],
        base_version=base["version"],
        base_digest=digest(base["manifest"]),
        investigation_epoch=epoch(db, pid, "investigate"),
    )
    key = "reproduce-" + digest([sid, intent])
    prior = db.execute(
        """SELECT environment_id FROM hub_operation
        WHERE project_id=%s AND actor_id=%s AND request_key=%s""",
        (pid, access.actor_id, key),
    ).fetchone()
    eid = (
        prior["environment_id"]
        if prior
        else fork(db, pid, "integration", "Incident reproduction", base["point_id"])
    )
    return jobs.enqueue(db, access, key, "reproduce", eid, intent, sid=sid)


def check(db, op, env):
    pid, info = op["project_id"], op["intent"]
    base = _current(db, pid, info["incident_id"], op["service_id"], info["evidence_digest"])
    require(
        env["kind"] == "integration"
        and env["source_point"] == info["point_id"] == base["point_id"]
        and env["revision_id"] == base["revision_id"]
        and base["version"] == info.get("base_version")
        and digest(base["manifest"]) == info.get("base_digest")
        and epoch(db, pid, "investigate") == info.get("investigation_epoch"),
        409,
        "stale",
        "Incident reproduction inputs changed",
    )


def _report(op, receipt):
    info, report = op["intent"], receipt.get("report")
    require(
        receipt.get("isolated") is True
        and receipt.get("production_access") is False
        and receipt.get("ready") is True
        and isinstance(report, dict)
        and report.get("source_point") == receipt.get("point_id") == info["point_id"]
        and report.get("original_reproduced") is True
        and report.get("digest") == info["digest"]
        and isinstance(report.get("observed"), str)
        and re.fullmatch("[a-f0-9]{64}", report["observed"]),
        409,
        "reproduction",
        "Unverified reproduction",
    )
    return report


def project(db, op, receipt):
    _report(op, receipt)
    db.execute(
        """INSERT INTO hub_resource(kind,external_id,project_id,environment_id,generation)
        VALUES ('vm',%s,%s,%s,%s)""",
        (receipt["external_id"], op["project_id"], op["environment_id"], op["generation"]),
    )
    db.execute("UPDATE hub_environment SET status='reproduced' WHERE id=%s", (op["environment_id"],))


def _audited(db, pid, oid):
    require(isinstance(oid, str) and oid, 409, "reproduction", "Missing reproduction job")
    rows = db.execute(
        """SELECT o.*,a.actor_id AS auditor,a.detail->>'receipt_digest' AS audit_digest
        FROM hub_operation o JOIN hub_audit a ON a.object_id=o.id AND a.project_id=o.project_id
        WHERE o.project_id=%s AND o.id=%s AND o.kind='reproduce' AND o.status='completed'
        AND a.event='completed' LIMIT 2 FOR SHARE""",
        (pid, oid),
    ).fetchall()
    require(len(rows) == 1, 409, "reproduction", "Expected one audited reproduction")
    (op,) = rows
    info, receipt = op["intent"], op["receipt"]
    require(
        op["auditor"] == op["actor_id"]
        and isinstance(info, dict)
        and info.get("point_id")
        and info.get("digest")
        and op["digest"] == digest(["reproduce", op["environment_id"], op["service_id"], info])
        and isinstance(receipt, dict)
        and receipt.get("operation_id") == oid
        and receipt.get("digest") == op["digest"]
        and receipt.get("generation") == op["generation"]
        and op["external_id"]
        and receipt.get("external_id") == op["external_id"]
        and op["audit_digest"] == digest(receipt),
        409,
        "reproduction",
        "Reproduction receipt changed",
    )
    _report(op, receipt)
    return op


def verify(db, access, iid, proof):
    """Bind the policy's observation to the audited result and current Base."""
    op = _audited(db, access.project_id, proof.get("reproduction_id"))
    info = op["intent"]
    require(
        op["actor_id"] == access.actor_id
        and op["service_id"] == proof["service_id"]
        and info.get("incident_id") == iid
        and info.get("evidence_digest") == proof["evidence_digest"]
        and info["digest"] == proof["sanitized_case"]
        and op["receipt"]["report"]["observed"] == proof.get("observation_digest"),
        409,
        "reproduction",
        "Reproduction proof changed",
    )
    jobs.check(db, op)
    return op["audit_digest"]


def recheck(db, task, scope):
    """After linking, the Task owns its Base even when the recommendation advances."""
    op = _audited(db, task["project_id"], scope["reproduction_id"])
    info = op["intent"]
    base = db.execute(
        "SELECT manifest FROM hub_point WHERE project_id=%s AND id=%s FOR SHARE",
        (task["project_id"], task["base_point"]),
    ).fetchone()
    require(
        op["audit_digest"] == scope["reproduction_digest"]
        and op["actor_id"] == scope["actor_id"]
        and op["actor_version"] == scope["actor_version"]
        and op["member_version"] == scope["member_version"]
        and op["service_id"] == task["service_id"]
        and op["service_version"] == scope["service_version"]
        and info.get("incident_id") == scope["incident_id"]
        and info.get("investigation_epoch") == scope["feature_epoch"]
        and info.get("evidence_digest") == scope["evidence_digest"]
        and info["digest"] == scope["case_digest"]
        and info["point_id"] == task["base_point"]
        and info.get("base_version") == task["base_version"]
        and base
        and info.get("base_digest") == digest(base["manifest"]),
        409,
        "reproduction",
        "Reproduction no longer matches the repair grant",
    )
