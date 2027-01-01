import uuid
import hashlib
import json
import re

from fastapi import HTTPException

from . import compute, repo_patch
from .db import policy
from psycopg.types.json import Jsonb


def _clean_text(value, limit=120):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"[@#]", " ", value)
    return " ".join(text.split()).strip()[:limit]


def _pr_issue_title(gh):
    issue = gh.get("issue") if isinstance(gh, dict) else None
    if not isinstance(issue, dict):
        return None
    return _clean_text(issue.get("title")) or None


def _pr_title(gh, path):
    return _pr_issue_title(gh) or f"Update {path}"


def _pr_message(gh, path, sha):
    return f"{_pr_title(gh, path)} ({sha[:12]})"


def _pr_body(gh, path, sha, selection, branch, run_id):
    from fastapi import HTTPException

    try:
        title = _pr_title(gh, path)
        base = _clean_text(str(gh.get("base", "")), 120)
        revision = _clean_text(str(gh.get("revision", "")), 120)
        label = _clean_text(str(selection.get("branch", "")), 120)
        file_path = _clean_text(str(path), 120)
        digest = _clean_text(str(sha), 120)
        run = _clean_text(str(run_id), 120)

        attempts = branch.get("attempts") or []
        if not attempts:
            raise ValueError("missing attempts")
        report = attempts[-1] or {}

        listed = 0
        kinds = []
        for key in ("checks", "tests"):
            value = report.get(key)
            if isinstance(value, list):
                listed += len(value)
                kinds.append(key)

        lines = [
            title,
            "",
            f"File: {file_path}",
            f"SHA-256: {digest}",
            f"Base commit: {base} (revision {revision})",
            f"Candidate: {label}",
            f"Attempts: {len(attempts)}",
            f"Run ID: {run}",
        ]
        if kinds:
            lines.append(
                "Final attempt report lists "
                f"{listed} {' and '.join(kinds)}; only these reported items are counted."
            )
        else:
            lines.append("Final attempt report contains no check or test lists.")
        return "\n".join(lines)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="failed to build PR description")


def authority(s, db, actor, sid):
    from .workstreams import digest, _runtime

    if actor.role != "owner":
        raise HTTPException(status_code=403, detail="owner role required")
    compute.validate_actor(db, actor, lock=True)
    task = s._load(db, actor, sid)
    v = task["versions"][-1]
    if (
        v.get("stage") != "selected" or v["number"] != task["version"]
        or not v.get("approved_by") or digest(v) != v["digest"]
        or not v.get("github") or not v.get("factory")
    ):
        raise HTTPException(status_code=409, detail="version not releasable")
    s._pool_check(db, actor, v)
    wire = s.wire_for(actor)
    if _runtime(v).validate_report(v, v["report"]) is False:
        raise HTTPException(status_code=409, detail="invalid report")
    rid = v["run_id"]
    pol = policy(db, rid)
    _cap = db.execute("SELECT budget_limit FROM runs WHERE id=%s AND tenant=%s FOR UPDATE", (rid, actor.tenant)).fetchone()
    if _cap is None or _cap["budget_limit"] != v["budget"]:
        raise HTTPException(status_code=403, detail="budget cap mismatch")

    if not isinstance(pol, dict) or pol.get("allowed") is not True or pol.get("version") != 1:
        raise HTTPException(status_code=409, detail="policy denied")
    sel = v["selection"]
    if not isinstance(sel, dict) or not isinstance(sel.get("branch"), str) or not isinstance(sel.get("sha256"), str):
        raise HTTPException(status_code=409, detail="invalid selection")
    row = db.execute(
        "SELECT a.sha256,a.source,b.generation FROM artifacts a "
        "JOIN branches b ON a.run_id=b.run_id AND a.branch_id=b.id AND a.generation=b.generation "
        "JOIN runs r ON r.id=a.run_id WHERE r.tenant=%s AND a.run_id=%s AND b.name=%s "
        "AND b.state->>'sha256'=a.sha256 AND b.state->'passed'='true'::jsonb",
        (actor.tenant, rid, sel["branch"]),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=409, detail="no matching artifact")
    source = row["source"]
    if not row["sha256"] == sel["sha256"] == hashlib.sha256(source.encode("utf-8")).hexdigest():
        raise HTTPException(status_code=409, detail="sha256 mismatch")
    branch_ok = any(
        b.get("name") == sel["branch"]
        and b.get("attempts")
        and b["attempts"][-1].get("passed") is True
        and b["attempts"][-1].get("sha256") == sel["sha256"]
        for b in v["report"]["branches"]
    )
    spent = v.get("spent")
    budget = v.get("budget")
    if (
        not branch_ok
        or not isinstance(spent, (int, float))
        or not isinstance(budget, (int, float))
        or spent < 0
        or budget < 0
        or spent > budget
    ):
        raise HTTPException(status_code=409, detail="precondition failed")
    if v["github"].get("mode") == "simulation":
        path, original = "index.js", repo_patch.base()
    else:
        path = v["report"]["path"]
        original = v["snapshot"]["files"][path]
    parts = path.split("/") if isinstance(path, str) else []
    if (
        not parts or "\\" in path or path.startswith("/")
        or any(p in ("", ".", "..") or p.startswith(".") for p in parts)
        or not re.search(r"\.(js|ts|jsx|tsx)$", path)
    ):
        raise HTTPException(status_code=409, detail="unsafe path")
    if wire.content(path, v["github"]["revision"]) != original:
        raise HTTPException(status_code=409, detail="content mismatch")
    if original == source:
        raise HTTPException(status_code=409, detail="no changes")
    gh = v["github"]
    plan = {k: gh[k] for k in ("mode", "repo_id", "repo", "base", "revision", "installation", "epoch")}
    sha = sel["sha256"]
    plan.update(
        head="relay/" + rid, path=path, sha256=sha, version=v["number"],
        digest=v["digest"], run_id=rid, branch=sel["branch"],
        generation=row["generation"], policy=1,
        title=_pr_title(gh, path),
        message=_pr_message(gh, path, sha),
        body=_pr_body(gh, path, sha, sel, next(b for b in v["report"]["branches"] if b["name"] == sel["branch"]), rid),
    )
    approval = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return wire, plan, source, approval

def preview(s, actor, sid):
    with s.database.connect() as db, db.transaction():
        wire, plan, source, approval = authority(s, db, actor, sid)
        row = db.execute(
            "SELECT status, attempts, result, params FROM operations WHERE run_id=%s AND kind='github_pr' AND request_key='github:one'",
            (plan["run_id"],),
        ).fetchone()
        receipt = None if row is None else {"status": row["status"], "attempts": row["attempts"], "result": row["result"]}
        if receipt is not None and row["params"] != plan:
            raise HTTPException(status_code=409, detail="preview params do not match plan")
        return {"plan": plan, "approval": approval, "receipt": receipt}


def publish(s, actor, sid, approval):
    with s.database.connect() as db, db.transaction():
        wire, plan, source, current = authority(s, db, actor, sid)
        if approval != current:
            raise HTTPException(status_code=409, detail="stale approval")
        row = db.execute(
            "SELECT status, attempts, result, params FROM operations WHERE run_id=%s AND kind='github_pr' AND request_key='github:one' FOR UPDATE",
            (plan["run_id"],),
        ).fetchone()
        if row is not None:
            if row["params"] != plan:
                raise HTTPException(status_code=409, detail="operation conflict")
            return {"plan": plan, "approval": current, "receipt": {"status": row["status"], "attempts": row["attempts"], "result": row["result"]}}
        if wire.head(plan["head"]) is not None or wire.lookup(plan) is not None:
            raise HTTPException(status_code=409, detail="already exists")
        db.execute(
            "INSERT INTO operations(id,run_id,request_key,kind,status,params,attempts) VALUES(%s,%s,'github:one','github_pr','review',%s,1)",
            (uuid.uuid4().hex, plan["run_id"], Jsonb(plan)),
        )
    with s.database.connect() as db, db.transaction():
        wire, plan, source, current = authority(s, db, actor, sid)
        if approval != current:
            raise HTTPException(status_code=409, detail="stale approval")
        row = db.execute(
            "SELECT status, attempts, result, params FROM operations WHERE run_id=%s AND kind='github_pr' AND request_key='github:one' FOR UPDATE",
            (plan["run_id"],),
        ).fetchone()
        if row is None or row["params"] != plan:
            raise HTTPException(status_code=409, detail="operation conflict")
        if row["status"] == "review":
            try:
                wire.write(plan, source)
            except Exception:
                pass
    return reconcile(s, actor, sid)


def reconcile(s, actor, sid):
    with s.database.connect() as db, db.transaction():
        wire, plan, source, approval = authority(s, db, actor, sid)
        row = db.execute(
            "SELECT status, attempts, result, params FROM operations WHERE run_id=%s AND kind='github_pr' AND request_key='github:one' FOR UPDATE",
            (plan["run_id"],),
        ).fetchone()
        if row is None:
            return {"plan": plan, "approval": approval, "receipt": None}
        if row["params"] != plan:
            raise HTTPException(status_code=409, detail="operation conflict")
        status, attempts, result = row["status"], row["attempts"], row["result"]
        try:
            looked = wire.lookup(plan)
            if not isinstance(looked, dict):
                raise ValueError("lookup returned non-dict")
        except Exception:
            looked = None
        if not isinstance(looked, dict):
            return {"plan": plan, "approval": approval, "receipt": {"status": status, "attempts": attempts, "result": result}}
        num, commit, state = looked.get("number"), looked.get("commit"), looked.get("state")
        valid = (
            type(num) is int and num > 0
            and isinstance(commit, str) and len(commit) == 40
            and commit == commit.lower() and all(c in "0123456789abcdef" for c in commit)
            and state in ("open", "closed", "merged")
        )
        if not valid:
            return {"plan": plan, "approval": approval, "receipt": {"status": status, "attempts": attempts, "result": result}}
        url = None if plan.get("mode") == "simulation" else f"https://github.com/{plan['repo']}/pull/{num}"
        new_result = {"number": num, "commit": commit, "state": state, "url": url}
        if looked.get("url") != url:
            raise HTTPException(status_code=409, detail="url mismatch")
        if status == "succeeded":
            if isinstance(result, dict) and result.get("number") == num and result.get("commit") == commit and new_result != result:
                db.execute(
                    "UPDATE operations SET result=%s WHERE run_id=%s AND request_key='github:one'",
                    (Jsonb(new_result), plan["run_id"]),
                )
                result = new_result
            return {"plan": plan, "approval": approval, "receipt": {"status": status, "attempts": attempts, "result": result}}
        db.execute(
            "UPDATE operations SET status='succeeded', result=%s, finished_at=now() WHERE run_id=%s AND request_key='github:one'",
            (Jsonb(new_result), plan["run_id"]),
        )
        return {"plan": plan, "approval": approval, "receipt": {"status": "succeeded", "attempts": attempts, "result": new_result}}
