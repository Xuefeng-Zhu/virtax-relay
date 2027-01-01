"""Detail and decision endpoints, always authorized against the latest record."""

import re

from . import development, impact, qa, sources
from .catalog import record, service
from .identity import audit, digest, require


def _actions(db, access, section, row):
    features = {
        r["feature"]
        for r in db.execute(
            """SELECT feature FROM hub_feature WHERE project_id=%s
        AND enabled FOR SHARE""",
            (access.project_id,),
        )
    }
    if section == "tasks":
        return development.allow(db, access, row, features)
    if access.role != "owner":
        return []
    if section == "deployments" and "release" in features and row["status"] == "review":
        from .operations import release_authorized

        return (
            ["approve_deployment"] if release_authorized(db, access.project_id, row["binding"]) else []
        )
    if section == "incidents":
        result = []
        if (
            "compensation" in features
            and row.get("compensation_status") == "review"
            and impact.current(db, row)
        ):
            result.append("approve_compensation")
        if (
            row.get("resolved") is True
            and row["status"] != "closed"
            and impact.current(db, row, closing=True)
        ):
            result.append("close")
        return result
    return []


def _integration_evidence(db, task):
    """Show the last observed merge result, never a claim about current branch rules."""
    rows = db.execute(
        """SELECT o.receipt,a.detail->>'receipt_digest' AS audit_digest,a.at
        FROM hub_operation o JOIN hub_audit a ON a.project_id=o.project_id
          AND a.actor_id=o.actor_id AND a.event='completed' AND a.object_id=o.id
        WHERE o.project_id=%s AND o.id=%s AND o.kind='deliver' AND o.status='completed'
          AND o.intent->>'task_id'=%s AND o.intent->>'candidate_id'=%s
          AND o.receipt->>'operation_id'=o.id AND o.receipt->>'digest'=o.digest
          AND o.receipt->>'candidate_id'=%s AND o.receipt->>'state'='open' AND o.receipt->>'url'=%s""",
        (
            task["project_id"],
            task["run_id"],
            task["id"],
            task["candidate_id"],
            task["candidate_id"],
            task["pr_url"],
        ),
    ).fetchall()
    if len(rows) != 1 or digest(rows[0]["receipt"]) != rows[0]["audit_digest"]:
        return None
    receipt = rows[0]["receipt"]
    result, pr = receipt.get("integration"), receipt.get("pr")
    if not isinstance(result, dict) or not isinstance(pr, dict):
        return None
    if (
        result.get("status") not in ("pending", "passed", "failed", "conflict")
        or pr.get("state") != "open"
        or pr.get("url") != task["pr_url"]
        or not all(
            isinstance(pr.get(k), str) and re.fullmatch("[a-f0-9]{40}", pr[k])
            for k in ("head_sha", "base_sha")
        )
    ):
        return None
    if result["status"] in ("passed", "failed") and (
        pr.get("conflict") is not False
        or not pr.get("merge_tree")
        or not isinstance(result.get("target"), str)
        or not re.fullmatch("[0-9a-f]{64}", result["target"])
    ):
        return None
    return dict(
        status=result["status"],
        base_sha=pr["base_sha"],
        head_sha=pr["head_sha"],
        checked_at=rows[0]["at"],
    )


def _deployment_evidence(db, row):
    binding = row.get("binding") or {}
    image = binding.get("image", "").rsplit("@", 1)[-1]
    evidence = []
    if merged := binding.get("merge"):
        evidence.extend(
            [
                f"PR #{merged['pr_number']} · merge commit {merged['commit_sha']}",
                f"Build {merged['build_id']} · checks passed",
            ]
        )
        if merged.get("repair"):
            evidence.append("Incident " + merged["repair"]["incident_id"])
    if launch := binding.get("launch"):
        evidence.append(
            f"First launch · {len(launch['images'])} services · {launch['migration_count']} migration steps"
        )
        evidence.extend(f"{name} · {pin}" for name, pin in sorted(launch["images"].items()))
    elif isinstance(binding.get("dependencies"), list) and isinstance(binding.get("migrations"), list):
        deps, steps = len(binding["dependencies"]), len(binding["migrations"])
        evidence.append(
            f"{deps} declared {'dependency' if deps == 1 else 'dependencies'} · "
            f"{steps} migration {'step' if steps == 1 else 'steps'}"
        )
    if row["status"] == "queued":
        held = db.execute(
            """SELECT 1 FROM hub_production_write w JOIN hub_operation o ON o.id=w.operation_id
            WHERE w.environment_id=%s AND o.project_id=%s AND o.kind='deploy' AND o.status='held'
            AND o.intent->>'target'=%s""",
            (row["environment_id"], row["project_id"], row["id"]),
        ).fetchone()
        evidence.append(
            "Outcome unknown. Verify the active route and running images before continuing."
            if held
            else "Approved for this environment. Waiting for a deployment result."
        )
    if row["status"] in ("deployed", "rejected"):
        current = db.execute(
            """SELECT revision_id,generation,observed->%s::text->>'image' AS image
            FROM hub_environment WHERE project_id=%s AND id=%s""",
            (row["service_id"], row["project_id"], row["environment_id"]),
        ).fetchone()
        if current and current["generation"] == binding.get("generation"):
            if current["revision_id"] == row["revision_id"]:
                evidence.append("The environment reports this target revision.")
                observed = (current["image"] or "").rsplit("@", 1)[-1]
                if re.fullmatch("sha256:[0-9a-f]{64}", observed):
                    if observed == image:
                        evidence.append(f"Verified running image · {observed}")
                    else:
                        evidence.append(f"Running image differs from approval · {observed}")
            elif current["revision_id"] == row["from_version"]:
                evidence.append("The environment reports the previous revision.")
            else:
                evidence.append("The environment has moved to another revision.")
    return {
        "source_ref": image if re.fullmatch("sha256:[0-9a-f]{64}", image) else None,
        "evidence": evidence,
    }


def _incident_evidence(db, row):
    # Only aggregate counts. Never expose order IDs, receipts, queue payloads or incident captures.
    counts = db.execute(
        """SELECT
            (SELECT count(*) FROM hub_observation WHERE project_id=%s AND incident_id=%s) AS signals,
            (SELECT count(*) FROM hub_compensation WHERE incident_id=%s AND status='completed'
                AND version=(SELECT max(version) FROM hub_compensation WHERE incident_id=%s)) AS done""",
        (row["project_id"], row["id"], row["id"], row["id"]),
    ).fetchone()
    evidence = [f"{counts['signals']} recorded observations"]
    if row.get("compensation_status") == "review":
        evidence.append(
            f"Compensation scope v{row['version']} requires separate approval."
            if impact.current(db, row)
            else "Impact has changed or could not be verified. Approval is paused."
        )
    if row.get("compensation_count") is not None:
        evidence.append(
            f"{counts['done']} of {row['compensation_count']} compensation receipts confirmed"
        )
    if row["resolved"]:
        evidence.append("Original failure, new orders and backlog verified for the recorded revision.")
    elif row.get("compensation_status") == "completed":
        evidence.append(
            "Receipts confirmed. Verify the original failure, new orders and backlog before closing."
        )
    return evidence


def detail(db, access, section, oid, *, previews=False):
    row = record(db, access.project_id, section, oid)
    result = {
        k: v for k, v in row.items() if k not in ("binding", "approval", "internal", "raw", "episode")
    }
    result["actions"] = _actions(db, access, section, row)
    result.update(
        db.execute(
            """SELECT
        (SELECT name FROM hub_service WHERE project_id=%s AND id=%s) AS service_name,
        (SELECT name FROM hub_environment WHERE project_id=%s AND id=%s) AS environment_name""",
            (access.project_id, row.get("service_id"), access.project_id, row.get("environment_id")),
        ).fetchone()
    )
    result["events"] = db.execute(
        """SELECT timestamp,message FROM hub_activity
        WHERE project_id=%s AND target_id=%s ORDER BY seq""",
        (access.project_id, oid),
    ).fetchall()
    if section == "deployments":
        result.update(_deployment_evidence(db, row))
    elif section == "incidents":
        result["evidence"] = _incident_evidence(db, row)
    elif section == "tasks":
        result["archives"] = (
            db.execute(
                """SELECT a.environment_id,e.name,e.kind,a.expires_at FROM hub_archive a
            JOIN hub_environment e ON e.id=a.environment_id JOIN hub_point p ON p.id=a.point_id
            WHERE e.project_id=%s AND a.task_id=%s AND a.status='retained'
            AND a.expires_at>clock_timestamp() AND p.status='ready'
            AND (p.expires_at IS NULL OR p.expires_at>clock_timestamp())
            AND EXISTS(SELECT 1 FROM hub_feature WHERE project_id=e.project_id AND feature='tasks' AND enabled)
            ORDER BY e.name,e.id""",
                (access.project_id, oid),
            ).fetchall()
            if access.role != "viewer"
            else []
        )
        result["restores"] = db.execute(
            """SELECT o.id,o.status,o.environment_id,e.name,o.intent->>'archive_source' AS archive_source
            FROM hub_operation o JOIN hub_environment e ON e.id=o.environment_id
            WHERE o.project_id=%s AND o.kind='restore' AND o.intent->>'task_id'=%s
            ORDER BY o.created_at DESC""",
            (access.project_id, oid),
        ).fetchall()
        # Links always point at the authenticated control page. The guest address is private.
        location = f"#/p/{access.project_id}/tasks/{oid}"
        previews = (
            previews
            and not row["expires_at"]
            and row["status"] not in ("archived", "abandoned", "merged")
        )
        result["live_preview"] = None
        if previews and row.get("live_preview") and access.role != "viewer":
            result["live_preview"] = location
        candidates = db.execute(
            """SELECT c.id,c.version,c.digest,c.status,c.reason,c.source_point,c.qa_id,c.report,c.manifest,
            c.preview IS NOT NULL AND c.status IN ('review','accepted') AS shared,
            c.manifest->>'diff' AS diff,c.manifest->'tests' AS tests,
            (SELECT coalesce(jsonb_agg(jsonb_build_object(
               'name',a.name,'message',m.message,'timestamp',m.created_at) ORDER BY m.created_at), '[]')
               FROM hub_preview_comment m JOIN hub_actor a ON m.actor_id=a.id
               WHERE m.project_id=c.project_id AND m.candidate_id=c.id
               AND m.version=c.version AND m.digest=c.digest) AS comments
            FROM hub_candidate c WHERE c.project_id=%s AND c.task_id=%s ORDER BY c.version DESC""",
            (access.project_id, oid),
        ).fetchall()
        results = (
            qa.results(db, row, candidates, service(db, access.project_id, row["service_id"])["version"])
            if candidates
            else {}
        )
        result["candidates"] = []
        for item in candidates:
            c = {
                k: item[k]
                for k in (
                    "id",
                    "version",
                    "digest",
                    "status",
                    "reason",
                    "shared",
                    "diff",
                    "tests",
                    "comments",
                )
            }
            c["qa"] = results[c["id"]]
            c["preview"] = location + "?candidate=" + c["id"] if previews and c["shared"] else None
            result["candidates"].append(c)
        if results.get(row["candidate_id"], {}).get("state") == "unverified":
            result["actions"] = [
                a
                for a in result["actions"]
                if a not in ("share_preview", "accept", "open_pr", "check_pr")
            ]
            result["reason"] = (
                "QA results could not be verified for this service version. Test a new candidate."
            )
        if row["status"] == "pr_open" and results.get(row["candidate_id"], {}).get("state") == "passed":
            result["integration"] = _integration_evidence(db, row)
        if issue := sources.task_issue(db, row):
            result["actions"] = [a for a in result["actions"] if a not in sources.SOURCE_ACTIONS]
            result["reason"] = issue
            result["source_blocked"] = True
        elif row["status"] == "backlog" and "plan" not in result["actions"] and access.role != "viewer":
            result["reason"] = "A ready Development Base and project task access are required."
    return result


def act(db, access, section, oid, body, key):
    row = record(db, access.project_id, section, oid, lock=True)
    require(row["version"] == body.version, 409, "stale", "Record changed. Review the latest version.")
    require(
        body.action in _actions(db, access, section, row),
        409,
        "unavailable",
        "Action unavailable for this version",
    )
    if section == "tasks":
        development.command(db, access, row, body, key)
    else:
        from .operations import approve

        approve(db, access, row, body, key)
    audit(db, access.actor_id, access.project_id, body.action, oid, version=body.version)
    return {"id": oid}
