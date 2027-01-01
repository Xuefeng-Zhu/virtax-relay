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
            "SELECT point_id, version FROM hub_base WHERE project_id=%s FOR SHARE", (pid,)
        ).fetchone()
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
        and base["version"] == info["base_version"]
        and epoch(db, pid, "investigate") == info["investigation_epoch"],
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


def verify(db, access, iid, proof):
    """Bind the policy's observation to the audited result and current Base."""
    pid = access.project_id
    op = jobs.operation(db, pid, proof["reproduction_id"])
    require(
        op["status"] == "completed"
        and op["kind"] == "reproduce"
        and op["actor_id"] == access.actor_id
        and op["service_id"] == proof["service_id"]
    )
    jobs.check(db, op)
    info, receipt = op["intent"], op["receipt"]
    require(
        info["incident_id"] == iid
        and info["evidence_digest"] == proof["evidence_digest"]
        and info["digest"] == proof["sanitized_case"]
        and _report(op, receipt)["observed"] == proof["observation_digest"]
        and db.execute(
            """SELECT 1 FROM hub_audit WHERE project_id=%s AND object_id=%s
                AND actor_id=%s AND event='completed' AND detail->>'receipt_digest'=%s FOR SHARE""",
            (pid, op["id"], access.actor_id, digest(receipt)),
        ).fetchone(),
        409,
        "reproduction",
        "Reproduction proof changed",
    )
