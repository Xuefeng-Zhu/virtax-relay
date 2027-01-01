"""Agent planning and candidate isolation. Only worker receipts can advance execution."""

import re
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from ..db import uid
from . import sources, sync
from .catalog import decide, record, request_review, service
from .identity import digest, grant, require
from .jobs import enqueue
from .lifecycle import fork, point

QA_CHECKS = ("original_reproduced", "postgres", "redis", "worker", "page", "migration", "tests")


def note(db, pid, oid, message):
    db.execute(
        "INSERT INTO hub_activity(project_id,target_id,message) VALUES (%s,%s,%s)", (pid, oid, message)
    )


def allow(db, access, task, features):
    if access.role == "viewer" or "tasks" not in features:
        return []
    state = task["status"]
    if state == "backlog":
        return (
            ["plan"]
            if db.execute("SELECT 1 FROM hub_base WHERE project_id=%s", (access.project_id,)).fetchone()
            else []
        )
    if state == "plan_review":
        return ["approve_plan", "suspend"]
    if state == "running":
        return ["steer"]
    if state == "suspended":
        return ["resume", "sync"] if sync.target(db, task) else ["resume"]
    if state == "passed" and "previews" in features:
        return ["share_preview"]
    if state in ("review", "accepted", "pr_open", "pr_closed", "failed"):
        result = []
        if access.role == "owner":
            if state == "review":
                result.append("accept")
            if state in ("accepted", "pr_open") and "pr" in features:
                result.append("open_pr" if state == "accepted" else "check_pr")
            result.append("archive")
        if task["budget"] > 0:
            result.append("revise")
        return result
    return []


def start(db, access, task, key):
    pid, tid = access.project_id, task["id"]
    base = require(db.execute("SELECT * FROM hub_base WHERE project_id=%s FOR SHARE", (pid,)).fetchone())
    eid = fork(db, pid, "task", task["name"], base["point_id"])
    branch = uid("branch")
    run = enqueue(
        db,
        access,
        key,
        "fork",
        eid,
        {
            "point_id": base["point_id"],
            "task_id": tid,
            "branch_id": branch,
            "phase": "explore",
            "read_only": True,
        },
        sid=task["service_id"],
    )
    db.execute(
        """UPDATE hub_task SET status='planning',environment_id=%s,base_version=%s,base_point=%s,run_id=%s,
        branch_id=%s,version=version+1,updated_at=now() WHERE id=%s""",
        (eid, base["version"], base["point_id"], run, branch, tid),
    )
    note(db, pid, tid, f"Planning from Development Base v{base['version']}")


def candidate(db, task):
    row = require(
        db.execute(
            "SELECT * FROM hub_candidate WHERE task_id=%s AND id=%s FOR UPDATE",
            (task["id"], task["candidate_id"]),
        ).fetchone()
    )
    require(row["digest"] == digest(row["manifest"]), 409, "changed", "Candidate changed")
    return row


def command(db, access, task, body, key, *, repair_id=None):
    pid, tid = access.project_id, task["id"]
    action = body.action
    if action in sources.SOURCE_ACTIONS:
        issue = sources.task_issue(db, task)
        require(not issue, 409, "source", issue)
    if action == "plan":
        return start(db, access, task, key)
    if action == "sync":
        return sync.start(db, access, task, key)
    if action == "steer":
        require(body.message, 422, "instruction", "Empty instruction")
        db.execute(
            """INSERT INTO hub_steer(task_id,run_id,branch_id,actor_id,message,status,member_version,actor_version)
            VALUES (%s,%s,%s,%s,%s,'queued',%s,%s)""",
            (
                tid,
                task["run_id"],
                task["branch_id"],
                access.actor_id,
                body.message,
                access.member_version,
                access.actor_version,
            ),
        )
        note(db, pid, tid, "Instruction queued for the next safe step")
        return
    if action in ("revise", "archive"):
        db.execute(
            """UPDATE hub_review SET status='superseded' WHERE project_id=%s AND kind='task'
                      AND target_id=%s AND status='pending'""",
            (pid, tid),
        )
        if action == "archive":
            request_archive(db, pid, tid, "abandoned")
        else:
            db.execute(
                """UPDATE hub_task SET status='plan_review',candidate_id=NULL,version=version+1,
                updated_at=now() WHERE id=%s""",
                (tid,),
            )
            note(db, pid, tid, "Previous preview retained. Review the plan for the next candidate.")
        return
    eid = task["environment_id"]
    intent = {"task_id": tid, "branch_id": task["branch_id"]}
    if repair_id:
        intent["repair_id"] = repair_id
    if action == "approve_plan":
        require(
            task["budget"] > 0 and task["plan"] and task["before_point"],
            409,
            "budget",
            "No approved capacity",
        )
        kind, status = "agent", "running"
        intent.update(
            plan_digest=digest(task["plan"]), before_point=task["before_point"], budget=task["budget"]
        )
    elif action in ("suspend", "resume"):
        kind, status = action, action + "ing" if action == "suspend" else "resuming"
        if action == "resume":
            from .catalog import environment

            intent["point_id"] = point(db, pid, environment(db, pid, eid)["source_point"])["id"]
        db.execute(
            "UPDATE hub_environment SET generation=generation+1,status=%s WHERE id=%s", (status, eid)
        )
    else:
        item = candidate(db, task)
        require(
            action == "check_pr" or item["id"] == body.candidate_id, 409, "stale", "Candidate changed"
        )
        require(item["report"] and item["report"].get("passed") is True, 409, "qa", "QA incomplete")
        svc = service(db, pid, task["service_id"])
        intent.update(candidate_id=item["id"], digest=item["digest"])
        if action == "share_preview":
            require(item["preview_id"] is None, 409, "exists", "Review preview already exists")
            eid = fork(db, pid, "preview", f"{task['name']} · v{item['version']}", item["source_point"])
            db.execute("UPDATE hub_candidate SET preview_id=%s WHERE id=%s", (eid, item["id"]))
            intent.update(point_id=item["source_point"])
            kind, status = "preview", "preparing_preview"
        elif action == "accept":
            require(
                item["preview"] and item["status"] == "review",
                409,
                "preview",
                "Share a fixed preview first",
            )
            decide(db, access, "task", task, body.review_id)
            accepted = {
                "actor_id": access.actor_id,
                "actor_version": access.actor_version,
                "member_version": access.member_version,
                "service_version": svc["version"],
                "digest": item["digest"],
                "report_digest": digest(item["report"]),
            }
            db.execute(
                "UPDATE hub_candidate SET accepted=%s,status='accepted' WHERE id=%s",
                (Jsonb(accepted), item["id"]),
            )
            db.execute(
                "UPDATE hub_task SET status='accepted',version=version+1,updated_at=now() WHERE id=%s",
                (tid,),
            )
            note(db, pid, tid, "Candidate accepted. No pull request has been sent.")
            return
        else:
            accepted = item["accepted"]
            require(
                accepted
                and accepted["actor_id"] == access.actor_id
                and accepted["actor_version"] == access.actor_version
                and accepted["member_version"] == access.member_version
                and accepted["service_version"] == svc["version"]
                and accepted["report_digest"] == digest(item["report"])
                and accepted["digest"] == item["digest"],
                409,
                "changed",
                "New acceptance required",
            )
            kind, status = "deliver", "delivering"
            intent.update(action=action, acceptance=accepted)
    run = enqueue(db, access, key, kind, eid, intent, sid=task["service_id"])
    db.execute(
        "UPDATE hub_task SET status=%s,run_id=%s,version=version+1,updated_at=now(),reason=NULL WHERE id=%s",
        (status, run, tid),
    )
    note(db, pid, tid, f"{action.replace('_', ' ').capitalize()} queued")


def step(db, op, step_id, *, can_apply):
    """A write-capable worker calls this inside a lease-fenced transaction at a safe point."""
    task = record(db, op["project_id"], "tasks", op["intent"]["task_id"], lock=True)
    require(
        op["kind"] == "agent"
        and task["status"] == "running"
        and task["run_id"] == op["id"]
        and task["branch_id"] == op["intent"]["branch_id"],
        409,
        "stale",
        "Execution ended",
    )
    pending = db.execute(
        """SELECT * FROM hub_steer WHERE task_id=%s AND run_id=%s AND branch_id=%s
        AND status='queued' ORDER BY id FOR UPDATE""",
        (task["id"], op["id"], task["branch_id"]),
    ).fetchall()
    result = []
    for row in pending:
        authorized = db.execute(
            """SELECT 1 FROM hub_member m JOIN hub_actor a ON a.id=m.actor_id
            WHERE m.project_id=%s AND a.id=%s AND m.version=%s AND a.version=%s AND a.token_digest IS NOT NULL
            AND m.role IN ('owner','developer') FOR SHARE OF a,m""",
            (task["project_id"], row["actor_id"], row["member_version"], row["actor_version"]),
        ).fetchone()
        if not authorized:
            db.execute("UPDATE hub_steer SET status='not_applied' WHERE id=%s", (row["id"],))
            continue
        if not can_apply(row["message"]):
            db.execute("UPDATE hub_steer SET status='requires_approval' WHERE id=%s", (row["id"],))
            db.execute(
                """UPDATE hub_task SET plan=plan || E'\n' || %s,status='plan_review',version=version+1
                WHERE id=%s""",
                (row["message"], task["id"]),
            )
            db.execute(
                "UPDATE hub_environment SET generation=generation+1 WHERE id=%s",
                (task["environment_id"],),
            )
            break
        db.execute(
            "UPDATE hub_steer SET status='applied',step=%s,applied_at=now() WHERE id=%s",
            (step_id, row["id"]),
        )
        result.append(row["message"])
        note(db, task["project_id"], task["id"], f"Instruction {row['id']} applied at {step_id}")
    return result


def propose(db, access, task, manifest, *, repair_id=None):
    svc = service(db, access.project_id, task["service_id"])
    source = svc["source"]
    require(
        source["type"] == "github"
        and manifest["repo"] == source["repo"]
        and manifest["branch"] == source["branch"]
        and manifest["tree_sha256"] == digest(manifest["files"])
        and manifest["files"]
        and all(re.fullmatch("[0-9a-f]{64}", v) for v in manifest["files"].values())
        and re.fullmatch("sha256:[0-9a-f]{64}", manifest["image"])
        and re.fullmatch("[a-f0-9]{40}", manifest["base_sha"])
        and manifest["diff"]
        and manifest["tests"]
        and manifest["services"]
        and "migrations" in manifest,
        409,
        "candidate",
        "Incomplete or mismatched source evidence",
    )
    tid = task["id"]
    require(task["budget"] > 0 and task["status"] == "running", 409, "budget", "Execution stopped")
    cid = uid("candidate")
    number = db.execute(
        "SELECT coalesce(max(version),0)+1 AS next FROM hub_candidate WHERE task_id=%s", (tid,)
    ).fetchone()["next"]
    qa = fork(db, task["project_id"], "qa", f"QA · {number}", task["before_point"])
    db.execute(
        """INSERT INTO hub_candidate(id,task_id,project_id,version,digest,manifest,source_point,qa_id,status)
       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'testing')""",
        (
            cid,
            tid,
            task["project_id"],
            number,
            digest(manifest),
            Jsonb(manifest),
            task["before_point"],
            qa,
        ),
    )
    run = enqueue(
        db,
        access,
        cid,
        "qa",
        qa,
        {
            "task_id": tid,
            "point_id": task["before_point"],
            "candidate_id": cid,
            "digest": digest(manifest),
            **({"repair_id": repair_id} if repair_id else {}),
        },
        sid=task["service_id"],
    )
    db.execute(
        """UPDATE hub_task SET status='testing',version=version+1,candidate_id=%s,budget=budget-1,run_id=%s
        WHERE id=%s""",
        (cid, run, tid),
    )
    return cid


def safe_link(url):
    parts = urlsplit(url)
    require(
        parts.scheme == "https"
        and parts.hostname
        and not parts.username
        and not parts.password
        and not parts.query
        and not parts.fragment,
        409,
        "endpoint",
        "Invalid preview endpoint",
    )
    return url


def project(db, op, receipt):
    """Commit verified worker output under the same lease and transaction as the workflow result."""
    pid = op["project_id"]
    tid = op["intent"]["task_id"]
    task = record(db, pid, "tasks", tid, lock=True)
    require(task["run_id"] == op["id"], 409, "stale", "Task run changed")
    kind = op["kind"]
    repair_id = op["intent"].get("repair_id")
    access = grant(db, op["actor_id"], pid, "developer")
    if kind in ("fork", "qa", "preview", "resume"):
        require(
            receipt["isolated"] is True
            and receipt["ready"] is True
            and receipt["production_access"] is False,
            409,
            "isolation",
            "Unverified environment",
        )
        require(receipt["point_id"] == op["intent"]["point_id"], 409, "point", "Wrong point")
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,project_id,environment_id,generation)
          VALUES ('vm',%s,%s,%s,%s)""",
            (receipt["external_id"], pid, op["environment_id"], op["generation"]),
        )
        db.execute("UPDATE hub_environment SET status='ready' WHERE id=%s", (op["environment_id"],))
    if kind == "fork":
        before = point(db, pid, receipt["before_point"])
        require(
            before["environment_id"] == task["environment_id"]
            and receipt["plan"]
            and receipt["exploration"]
            and receipt["writes"] == 0,
            409,
            "explore",
            "Incomplete read-only exploration",
        )
        status = "plan_review"
        db.execute(
            "UPDATE hub_task SET before_point=%s,plan=%s,live_preview=%s WHERE id=%s",
            (
                before["id"],
                receipt["plan"],
                safe_link(receipt["live_preview"]) if receipt.get("live_preview") else None,
                tid,
            ),
        )
    elif kind == "agent":
        db.execute(
            "UPDATE hub_steer SET status='not_applied' WHERE run_id=%s AND status='queued'", (op["id"],)
        )
        if receipt.get("stopped") == "repeated_patch":
            require(
                task["status"] == "running"
                and task["budget"] > 0
                and "manifest" not in receipt
                and not db.execute(
                    "SELECT 1 FROM hub_agent_write WHERE operation_id=%s", (op["id"],)
                ).fetchone()
            )
            reason = "Repeated or unchanged patch. No files written or build started."
            db.execute(
                """UPDATE hub_task SET status='failed',reason=%s,budget=budget-1,version=version+1,
                updated_at=now() WHERE id=%s""",
                (reason, tid),
            )
            note(db, pid, tid, reason)
            return
        propose(db, access, task, receipt["manifest"], repair_id=repair_id)
        return
    elif kind == "qa":
        c = candidate(db, task)
        report = receipt["report"]
        require(
            report.get("digest") == c["digest"]
            and c["qa_id"] == op["environment_id"]
            and report.get("source_point") == c["source_point"],
            409,
            "qa",
            "Unbound report",
        )
        passed = all(report.get(k) is True for k in QA_CHECKS)
        status = "passed" if passed else "failed"
        db.execute(
            "UPDATE hub_candidate SET status=%s,report=%s,reason=%s WHERE id=%s",
            (
                status,
                Jsonb(dict(report, passed=passed)),
                None if passed else "QA evidence failed or incomplete",
                c["id"],
            ),
        )
        from .repair import current

        if not passed and (
            task["budget"] <= 0
            or (repair_id and current(db, access, task) != repair_id)
            or sources.task_issue(db, task)
        ):
            reason = (
                "QA failed. Budget exhausted."
                if task["budget"] <= 0
                else "Automatic repair or repository authorization changed."
            )
            db.execute("UPDATE hub_task SET reason=%s WHERE id=%s", (reason, tid))
            note(db, pid, tid, reason)
        elif not passed:
            retry = enqueue(
                db,
                access,
                "retry:" + c["id"],
                "agent",
                task["environment_id"],
                {
                    "task_id": tid,
                    "branch_id": task["branch_id"],
                    "before_point": task["before_point"],
                    "plan_digest": digest(task["plan"]),
                    "budget": task["budget"],
                    "failed": c["id"],
                    **({"repair_id": repair_id} if repair_id else {}),
                },
                sid=task["service_id"],
            )
            db.execute("UPDATE hub_task SET run_id=%s WHERE id=%s", (retry, tid))
            status = "running"
    elif kind == "preview":
        c = candidate(db, task)
        require(
            receipt["digest_candidate"] == c["digest"]
            and receipt["members_only"] is True
            and c["preview_id"] == op["environment_id"],
            409,
            "preview",
            "Invalid preview",
        )
        status = "review"
        db.execute(
            "UPDATE hub_candidate SET preview=%s,status='review' WHERE id=%s",
            (safe_link(receipt["url"]), c["id"]),
        )
    elif kind == "deliver":
        require(
            receipt["candidate_id"] == task["candidate_id"]
            and receipt["state"] in ("open", "closed", "merged")
        )
        status = "merged" if receipt["state"] == "merged" else "pr_" + receipt["state"]
        db.execute(
            "UPDATE hub_task SET pr_url=%s,pr_status=%s WHERE id=%s",
            (safe_link(receipt["url"]), receipt["state"], tid),
        )
    elif kind == "suspend":
        snap = point(db, pid, receipt["point_id"])
        require(
            snap["environment_id"] == task["environment_id"]
            and receipt["released"] is True
            and snap["generation"] == op["generation"]
        )
        status = "suspended"
        db.execute(
            """UPDATE hub_outbox SET status='confirmed',receipt=%s
            WHERE operation_id=%s AND project_id=%s AND action='hibernate'""",
            (Jsonb({"point_id": snap["id"]}), op["id"], pid),
        )
        db.execute(
            "UPDATE hub_resource SET released_at=now() WHERE environment_id=%s AND released_at IS NULL",
            (task["environment_id"],),
        )
        db.execute(
            "UPDATE hub_environment SET status='suspended',source_point=%s WHERE id=%s",
            (snap["id"], task["environment_id"]),
        )
    else:
        require(kind == "resume")
        status = "plan_review"
    version = db.execute(
        "UPDATE hub_task SET status=%s,version=version+1,updated_at=now() WHERE id=%s RETURNING version",
        (status, tid),
    ).fetchone()["version"]
    note(db, pid, tid, status.replace("_", " ").capitalize())
    if kind == "fork" or (kind == "qa" and repair_id and status == "passed"):
        from .repair import advance

        advance(db, access, tid)
    if status == "review":
        request_review(db, pid, "task", tid, version, task["name"])
    elif status == "merged":
        from .base import queue_tip

        sha = receipt["pr"]["base_sha"]
        require(re.fullmatch(r"[0-9a-f]{40}", sha) and receipt["pr"]["merge_sha"])
        queue_tip(db, pid, task["service_id"], sha)
        request_archive(db, pid, tid, "merged")


def request_archive(db, pid, tid, disposition):
    require(disposition in ("merged", "abandoned"))
    if disposition == "abandoned":
        db.execute(
            """UPDATE hub_task SET status='abandoned',version=version+1,updated_at=now()
            WHERE project_id=%s AND id=%s""",
            (pid, tid),
        )
    db.execute(
        """INSERT INTO hub_archive_request(task_id,disposition) VALUES (%s,%s)
        ON CONFLICT DO NOTHING""",
        (tid, disposition),
    )
    note(db, pid, tid, "Archive requested. Keep the workspace until every snapshot is verified.")
