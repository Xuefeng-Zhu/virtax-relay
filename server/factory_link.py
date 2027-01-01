"""Factory link binding for GitHub-backed tasks.

All database access runs through the caller's connection/transaction using
psycopg3 mapping rows and %s placeholders. No credentials are stored,
logged or returned; webhook raw bodies are never persisted. Revocation is
restriction-only: nothing in this module ever un-revokes a grant.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any, Mapping

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS github_grants (
    installation bigint  NOT NULL,
    repo_id      bigint  NOT NULL,
    mode         text    NOT NULL CHECK (mode IN ('app', 'simulation')),
    epoch        bigint  NOT NULL DEFAULT 0,
    revoked      boolean NOT NULL DEFAULT false,
    PRIMARY KEY (installation, repo_id, mode)
);
CREATE TABLE IF NOT EXISTS github_deliveries (
    delivery    text PRIMARY KEY,
    event       text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS github_issue_claims (
    tenant     text NOT NULL,
    mode       text NOT NULL CHECK (mode IN ('app', 'simulation')),
    repo_id    bigint NOT NULL,
    issue_id   bigint NOT NULL,
    task_sid   text NOT NULL,
    issue      jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant, mode, repo_id, issue_id)
);
"""

# Server-side revision pin for offline simulation tasks.

_MODES = ("app", "simulation")
_REV_RE = re.compile(r"^[0-9a-f]{40}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,254}$")
_DELIVERY_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")
_EVENT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class Link(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    repo_id: int
    installation: int
    base: str
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    issue_number: int | None = None
    epoch: int


def _fail(status: int, detail: str) -> None:
    raise HTTPException(status_code=status, detail=detail)


def _get(v: Any, key: str, default: Any = None) -> Any:
    if isinstance(v, Mapping):
        return v.get(key, default)
    return getattr(v, key, default)


def _set(v: Any, key: str, value: Any) -> None:
    if isinstance(v, dict):
        v[key] = value
    else:
        setattr(v, key, value)


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _safe_branch(name: Any) -> bool:
    if not isinstance(name, str) or not _BRANCH_RE.match(name):
        return False
    return (
        ".." not in name
        and "//" not in name
        and "@{" not in name
        and not name.endswith("/")
        and not name.endswith(".lock")
    )


def _header(headers: Mapping[str, str], name: str) -> str | None:
    for key in (name, name.lower(), "-".join(p.capitalize() for p in name.split("-"))):
        value = headers.get(key)
        if value is not None:
            return value
    return None


def _issue(wire: Any, number: int) -> dict[str, Any]:
    try:
        raw = wire.issue(number)
    except Exception:
        _fail(409, "issue unavailable")
    if not isinstance(raw, Mapping):
        _fail(502, "invalid issue metadata")
    num, issue_id = raw.get("number"), raw.get("issue_id")
    title, body = raw.get("title"), raw.get("body")
    if not _is_int(num) or num != number or not _is_int(issue_id) or not isinstance(title, str):
        _fail(502, "invalid issue metadata")
    if body is None:
        body = ""
    if not isinstance(body, str):
        _fail(502, "invalid issue metadata")
    return {"number": num, "issue_id": issue_id, "title": title, "body": body}


def inspect(db: Any, wire: Any) -> dict[str, Any]:
    try:
        raw = wire.inspect()
    except HTTPException:
        raise
    except Exception:
        _fail(502, "wire inspection failed")
    if not isinstance(raw, Mapping):
        _fail(502, "invalid wire metadata")
    repo = raw.get("repo")
    repo_id = raw.get("repo_id")
    installation = raw.get("installation")
    mode = raw.get("mode")
    default_branch = raw.get("default_branch")
    if (
        not isinstance(repo, str)
        or not repo
        or not _is_int(repo_id)
        or not _is_int(installation)
        or mode not in _MODES
        or not _safe_branch(default_branch)
    ):
        _fail(502, "invalid wire metadata")
    row = db.execute(
        "SELECT epoch, revoked FROM github_grants "
        "WHERE installation = %s AND repo_id = %s AND mode = %s",
        (installation, repo_id, mode),
    ).fetchone()
    return {
        "repo": repo,
        "repo_id": repo_id,
        "installation": installation,
        "mode": mode,
        "default_branch": default_branch,
        "epoch": int(row["epoch"]) if row else 0,
        "revoked": bool(row["revoked"]) if row else False,
    }


def _check_head(meta: Mapping[str, Any], wire: Any, base: str, revision: str, v: Any) -> None:
    if not _safe_branch(base):
        _fail(409, "unsafe base branch")
    if meta["mode"] == "simulation":
        if base != meta["default_branch"]:
            _fail(409, "simulation allows default branch only")
        if _get(v, "blueprint"):
            _fail(409, "simulation allows offline tasks only")
        from .workstreams import BASE_PIN
        if wire.head(base) != BASE_PIN:
            raise HTTPException(status_code=409, detail="head pin mismatch")
        head: Any = BASE_PIN
    else:
        if _get(v, "field_id") != "nextTask":
            _fail(409, "app pins require nextTask field")
        snap = _get(v, "snapshot")
        if not isinstance(snap, Mapping) or snap.get("revision") != revision:
            _fail(409, "snapshot mismatch")
        if snap.get("repo") != meta["repo"] or (
            "repo_id" in snap
            and snap["repo_id"] is not None
            and snap["repo_id"] != meta["repo_id"]
        ):
            _fail(409, "snapshot mismatch")
        try:
            head = wire.head(base)
        except Exception:
            head = None
    if head != revision:
        _fail(409, "base head changed")


def pin(db: Any, wire: Any, link: Link, v: Any) -> dict[str, Any]:
    if _get(v, "factory") is None:
        _fail(409, "factory binding required")
    meta = inspect(db, wire)
    if meta["revoked"]:
        _fail(409, "grant revoked")
    if meta["epoch"] != link.epoch:
        _fail(409, "epoch changed")
    if meta["repo_id"] != link.repo_id or meta["installation"] != link.installation:
        _fail(409, "repository or installation changed")
    _check_head(meta, wire, link.base, link.revision, v)
    issue = _issue(wire, link.issue_number) if link.issue_number is not None else None
    bound = dict(meta)
    bound["base"] = link.base
    bound["revision"] = link.revision
    bound["issue"] = issue
    _set(v, "github", bound)
    return bound


def verify(db: Any, wire: Any, v: Any) -> None:
    gh = _get(v, "github")
    if gh is None:
        return  # unbound task: no-op
    if not isinstance(gh, Mapping):
        _fail(409, "invalid binding")
    meta = inspect(db, wire)
    if meta["revoked"]:
        _fail(409, "grant revoked")
    if meta["epoch"] != gh.get("epoch"):
        _fail(409, "epoch changed")
    if (
        meta["repo_id"] != gh.get("repo_id")
        or meta["installation"] != gh.get("installation")
        or meta["mode"] != gh.get("mode")
        or meta["repo"] != gh.get("repo")
    ):
        _fail(409, "repository or installation changed")
    base, revision = gh.get("base"), gh.get("revision")
    if not isinstance(revision, str) or not _REV_RE.match(revision):
        _fail(409, "invalid binding")
    _check_head(meta, wire, base, revision, v)
    issue = gh.get("issue")
    if issue is not None:
        if not isinstance(issue, Mapping) or not _is_int(issue.get("number")):
            _fail(409, "invalid binding")
        current = _issue(wire, issue["number"])
        if (
            current["issue_id"] != issue.get("issue_id")
            or current["title"] != issue.get("title")
            or current["body"] != issue.get("body")
        ):
            _fail(409, "issue changed")


def claim(db: Any, tenant: str, sid: str, v: Any) -> None:
    gh = _get(v, "github")
    if not isinstance(gh, Mapping):
        return
    issue = gh.get("issue")
    if not isinstance(issue, Mapping):
        return
    mode, repo_id, issue_id = gh.get("mode"), gh.get("repo_id"), issue.get("issue_id")
    if mode not in _MODES or not _is_int(repo_id) or not _is_int(issue_id):
        _fail(409, "invalid binding")
    summary = {"number": issue.get("number"), "issue_id": issue_id, "title": issue.get("title")}
    row = db.execute(
        "INSERT INTO github_issue_claims (tenant, mode, repo_id, issue_id, task_sid, issue) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (tenant, mode, repo_id, issue_id) DO NOTHING "
        "RETURNING task_sid",
        (tenant, mode, repo_id, issue_id, sid, Jsonb(summary)),
    ).fetchone()
    if row is not None:
        return
    existing = db.execute(
        "SELECT task_sid FROM github_issue_claims "
        "WHERE tenant = %s AND mode = %s AND repo_id = %s AND issue_id = %s",
        (tenant, mode, repo_id, issue_id),
    ).fetchone()
    owner = existing["task_sid"] if existing else "unknown"
    _fail(409, f"issue already claimed by task {owner}")


def webhook(
    db: Any,
    wire: Any,
    secret: bytes,
    headers: Mapping[str, str],
    raw: bytes,
) -> dict[str, Any]:
    if not secret:
        _fail(500, "webhook not configured")
    signature = _header(headers, "x-hub-signature-256") or ""
    if not signature.startswith("sha256="):
        _fail(401, "bad signature")
    expected = hmac.new(secret, raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature[len("sha256="):], expected):
        _fail(401, "bad signature")
    delivery = _header(headers, "x-github-delivery") or ""
    event = _header(headers, "x-github-event") or ""
    if not _DELIVERY_RE.match(delivery) or not _EVENT_RE.match(event):
        _fail(400, "invalid delivery headers")
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        _fail(400, "invalid payload")
    if not isinstance(payload, dict):
        _fail(400, "invalid payload")
    # Durable dedupe; committed by the caller together with any effect below.
    claimed = db.execute(
        "INSERT INTO github_deliveries (delivery, event) VALUES (%s, %s) "
        "ON CONFLICT (delivery) DO NOTHING RETURNING delivery",
        (delivery, event),
    ).fetchone()
    if claimed is None:
        return {"ok": True, "duplicate": True}
    installation = payload.get("installation")
    inst_id = installation.get("id") if isinstance(installation, dict) else None
    repository = payload.get("repository")
    repo_id = repository.get("id") if isinstance(repository, dict) else None
    # Wire attributes only: inspect() may no longer work for a dead installation.
    w_inst = getattr(wire, "installation", None)
    w_repo = getattr(wire, "repo_id", None)
    w_mode = getattr(wire, "mode", None)
    if not _is_int(w_inst) or not _is_int(w_repo) or w_mode not in _MODES:
        _fail(500, "wire not configured")
    if (inst_id is not None and inst_id != w_inst) or (repo_id is not None and repo_id != w_repo):
        return {"ok": True, "ignored": True}
    action = payload.get("action")
    revoke = False
    if event == "installation" and action in ("deleted", "suspend"):
        revoke = inst_id == w_inst
    elif event == "installation_repositories" and action == "removed":
        removed = payload.get("repositories_removed")
        ids = (
            {r.get("id") for r in removed if isinstance(r, dict)}
            if isinstance(removed, list)
            else set()
        )
        revoke = w_repo in ids and (inst_id is None or inst_id == w_inst)
    if revoke:
        # Restriction-only: bump epoch and revoke; never restore via events.
        db.execute(
            "INSERT INTO github_grants (installation, repo_id, mode, epoch, revoked) "
            "VALUES (%s, %s, %s, 1, true) "
            "ON CONFLICT (installation, repo_id, mode) DO UPDATE SET "
            "epoch = github_grants.epoch + 1, revoked = true",
            (w_inst, w_repo, w_mode),
        )
    return {"ok": True}
