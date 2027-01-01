"""Compare the candidate projection with the original, audited QA result."""

from collections import defaultdict

from .identity import digest, require

QA_CHECKS = ("original_reproduced", "postgres", "redis", "worker", "page", "migration", "tests")


def _verified(task, item, op, version):
    intent, receipt = op["intent"], op["receipt"]
    if not isinstance(intent, dict) or not isinstance(receipt, dict):
        return False
    report = receipt.get("report")
    point = item["source_point"]
    return (
        op["status"] == "completed"
        and op["service_id"] == task["service_id"]
        and op["service_version"] == version
        and op["environment_id"] == item["qa_id"]
        and op["digest"] == digest(["qa", item["qa_id"], task["service_id"], intent])
        and intent.get("candidate_id") == item["id"]
        and intent.get("task_id") == task["id"]
        and intent.get("point_id") == point
        and intent.get("digest") == item["digest"] == digest(item["manifest"])
        and (task["candidate_id"] != item["id"] or task["before_point"] == point)
        and receipt.get("operation_id") == op["id"]
        and receipt.get("digest") == op["digest"]
        and receipt.get("generation") == op["generation"]
        and receipt.get("external_id") == op["external_id"]
        and op["external_id"]
        and receipt.get("point_id") == point
        and receipt.get("ready") is True
        and receipt.get("isolated") is True
        and receipt.get("production_access") is False
        and op["audit_digest"] == digest(receipt)
        and isinstance(report, dict)
        and report.get("source_point") == point
        and report.get("digest") == item["digest"]
        and digest(item["report"])
        == digest(dict(report, passed=all(report.get(k) is True for k in QA_CHECKS)))
    )


def results(db, task, items, service_version, *, lock=False):
    """One read per task. Keep arbitrary runner output out of the public projection."""
    if not items:
        return {}
    operations = defaultdict(list)
    rows = db.execute(
        """SELECT o.*,a.detail->>'receipt_digest' AS audit_digest
        FROM hub_operation o JOIN hub_audit a
          ON a.project_id=o.project_id AND a.object_id=o.id AND a.actor_id=o.actor_id
          AND a.event='completed'
        WHERE o.project_id=%s AND o.kind='qa' AND o.request_key=ANY(%s)"""
        + (" FOR SHARE OF o,a" if lock else ""),
        (task["project_id"], [item["id"] for item in items]),
    )
    for op in rows:
        operations[op["request_key"]].append(op)
    output = {}
    for item in items:
        matches = operations[item["id"]]
        qa = dict(state="unverified", checks={}, source_point=item["source_point"], service_version=None)
        if item["status"] == "testing" and item["report"] is None and not matches:
            qa["state"] = "pending"
        elif len(matches) == 1 and _verified(task, item, matches[0], service_version):
            report = item["report"]
            qa.update(
                state="passed" if report["passed"] else "failed",
                service_version=service_version,
                checks={k: report[k] for k in QA_CHECKS if type(report.get(k)) is bool},
            )
        output[item["id"]] = qa
    return output


def require_pass(db, task, item, service_version):
    status = results(db, task, [item], service_version, lock=True)[item["id"]]["state"]
    require(status == "passed", 409, "qa", "QA evidence changed or incomplete. Test a new candidate.")
