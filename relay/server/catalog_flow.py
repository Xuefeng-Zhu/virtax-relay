"""Catalog flow: opt-in public source imports and catalog run iteration. Untrusted text and model output are data only, never executed."""

import hashlib
import json
import os
import re
import threading
from typing import Literal

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import catalog_checks, catalog_source, compute
from .access import Access
from .catalog_source import _location
from .controller import Conflict

MAX_SOURCES = 8
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
REVISION_RE = re.compile(r"[0-9a-f]{40}")
KEY_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
SAFE_PUNCT = set(" .,!?:;()/-'")
FETCH_LOCK = threading.Lock()


def _safe_text(value):
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 320
        and any(c.isalpha() for c in value)
        and all(32 <= ord(c) < 127 and (c.isalnum() or c in SAFE_PUNCT) for c in value)
    )


def _fields(source):
    try:
        data = json.loads(source["text"])
    except (KeyError, TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        k: v for k, v in data.items() if isinstance(k, str) and KEY_RE.fullmatch(k) and _safe_text(v)
    }


def _brief(repo, revision, path, source):
    return {
        "repo": repo,
        "revision": revision,
        "path": path,
        "sha256": source["sha256"],
        "fields": _fields(source),
        "license_path": source["license_path"],
    }


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ImportRequest(Strict):
    repo: str
    revision: str
    path: str
    consent: bool = Field(strict=True)

    @field_validator("consent")
    @classmethod
    def consent_must_be_true(cls, v):
        if v is not True:
            raise ValueError("consent must be true")
        return v


class Rules(Strict):
    required: str
    forbidden: str
    limit: int


class CatalogBrief(Strict):
    kind: Literal["catalog"]
    repo: str
    revision: str
    path: str
    sha256: str
    field: str
    request: str
    rules: Rules
    max_attempts: int = Field(ge=1, le=2)
    pool_id: Literal["linux", "cluster"]
    pool_generation: int
    consent: bool = Field(strict=True)

    @field_validator("consent")
    @classmethod
    def consent_must_be_true(cls, v):
        if v is not True:
            raise ValueError("consent must be true")
        return v

    def hydrate(self, database, actor) -> "CatalogBody":
        if actor.role != "owner":
            raise HTTPException(403, "forbidden")
        with database.connect() as db, db.transaction():
            compute.validate_actor(db, actor, lock=True)
            row = db.execute(
                "SELECT source FROM catalog_sources WHERE tenant=%s AND repo=%s"
                " AND revision=%s AND path=%s",
                (actor.tenant, self.repo, self.revision, self.path),
            ).fetchone()
        if row is None or row["source"].get("sha256") != self.sha256:
            raise HTTPException(422, "unknown or mismatched source")
        if self.field not in _fields(row["source"]):
            raise HTTPException(422, "field not allowed for source")
        body = {**self.model_dump(), "source": row["source"]}
        try:
            catalog_checks.validate(body)
        except ValueError:
            raise HTTPException(422, "invalid catalog body") from None
        return CatalogBody(**body)


class CatalogBody(CatalogBrief):
    source: dict


def migrate(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_sources (
            tenant text NOT NULL, repo text NOT NULL, revision text NOT NULL,
            path text NOT NULL, source jsonb NOT NULL,
            PRIMARY KEY (tenant, repo, revision, path))""")
    db.execute(
        "ALTER TABLE repo_runs ADD COLUMN IF NOT EXISTS catalog_attempt integer NOT NULL DEFAULT 0"
    )


def _lookup(db, tenant, repo, revision, path):
    return db.execute(
        "SELECT source FROM catalog_sources WHERE tenant=%s AND repo=%s AND revision=%s AND path=%s",
        (tenant, repo, revision, path),
    ).fetchone()


def _count(db, tenant):
    return db.execute("SELECT count(*) AS n FROM catalog_sources WHERE tenant=%s", (tenant,)).fetchone()[
        "n"
    ]


def _import(database, actor, key, repo, revision, path):
    with database.connect() as db, db.transaction():
        compute.validate_actor(db, actor, lock=True)
        compute.bind_request(actor, key)
        row = _lookup(db, actor.tenant, repo, revision, path)
        if row:
            return _brief(repo, revision, path, row["source"])
        if _count(db, actor.tenant) >= MAX_SOURCES:
            raise Conflict("source limit reached")
    with FETCH_LOCK:  # one fetch at a time, never inside a DB transaction
        with database.connect() as db, db.transaction():
            row = _lookup(db, actor.tenant, repo, revision, path)
            if row:
                return _brief(repo, revision, path, row["source"])
        try:
            source = catalog_source.fetch_source(repo, revision, path)
            catalog_source.validate_source(source)
        except Exception:
            raise HTTPException(
                422,
                "fetch failed: expected a commit-pinned raw catalog file of at most 32 KiB ending with a trailing LF, written in flat English, including the standard root MIT notice",
            ) from None
        if (source.get("repo"), source.get("revision"), source.get("path")) != (repo, revision, path):
            raise HTTPException(422, "source identity mismatch")
        if hashlib.sha256(source["text"].encode("utf-8")).hexdigest() != source.get("sha256"):
            raise HTTPException(422, "source digest mismatch")
        if not _fields(source):
            raise HTTPException(422, "no usable fields")
        with database.connect() as db, db.transaction():
            compute.validate_actor(db, actor, lock=True)
            row = _lookup(db, actor.tenant, repo, revision, path)
            if row:
                return _brief(repo, revision, path, row["source"])
            if _count(db, actor.tenant) >= MAX_SOURCES:
                raise Conflict("source limit reached")
            db.execute(
                "INSERT INTO catalog_sources (tenant, repo, revision, path, source)"
                " VALUES (%s, %s, %s, %s, %s)",
                (actor.tenant, repo, revision, path, Jsonb(source)),
            )
        return _brief(repo, revision, path, source)


def install_catalog(app, database, Actor, Key):
    router = APIRouter()  # include before any dynamic /api/repository/{id} routes

    @router.get("/api/repository/imports")
    def list_imports(actor: Actor):
        enabled = os.environ.get("RELAY_PUBLIC_IMPORT") == "1"
        with database.connect() as db, db.transaction():
            compute.validate_actor(db, actor, lock=True)
            rows = db.execute(
                "SELECT repo, revision, path, source FROM catalog_sources"
                " WHERE tenant=%s ORDER BY repo, revision, path LIMIT %s",
                (actor.tenant, MAX_SOURCES),
            ).fetchall()
        return {
            "enabled": enabled,
            "sources": [_brief(r["repo"], r["revision"], r["path"], r["source"]) for r in rows],
        }

    @router.post("/api/repository/import")
    def import_source(payload: ImportRequest, actor: Actor, key: Key):
        if os.environ.get("RELAY_PUBLIC_IMPORT") != "1":
            raise HTTPException(403, "forbidden")
        if actor.role != "owner":
            raise HTTPException(403, "forbidden")
        if not re.fullmatch(
            re.escape(f"relay.ui1:{actor.tenant}:owner:")
            + r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
            str(key),
        ):
            raise HTTPException(403, "invalid idempotency key")
        repo, revision, path = payload.repo, payload.revision, payload.path
        if not REPO_RE.fullmatch(repo) or not REVISION_RE.fullmatch(revision):
            raise HTTPException(422, "invalid source reference")
        try:
            _location(repo, revision, path)
        except ValueError:
            raise HTTPException(422, "invalid source reference") from None
        try:
            return _import(database, actor, key, repo, revision, path)
        except Conflict:
            raise HTTPException(409, "conflict") from None

    app.include_router(router)


def _result(attempts, passed=False):
    return {"attempts": attempts, "passed": passed} if attempts else None


def _agent_ok(agent):
    try:
        catalog_checks._validate_agent(agent)
        return True
    except ValueError:
        return False


def _lock_row(db, rid, body):
    row = db.execute("SELECT * FROM repo_runs WHERE id=%s FOR UPDATE", (rid,)).fetchone()
    if row is None or row["status"] != "running" or row["body"] != body:
        return None, "run state changed"
    actor = Access(row["tenant"], "owner", fleet=True)
    compute.validate_actor(db, actor, lock=True)
    if compute.require_pool(db, actor, body["pool_id"]) != body["pool_generation"]:
        return None, "pool generation mismatch"
    return row, None


def _done(row):
    return len((row["result"] or {}).get("attempts") or [])


def _claim(database, rid, body, number, attempts):
    try:
        with database.connect() as db, db.transaction():
            row, note = _lock_row(db, rid, body)
            if note:
                return "held", _result(attempts), note
            if row["catalog_attempt"] != _done(row) or _done(row) != number - 1:
                return "held", _result(attempts), "attempt claim stale"
            db.execute("UPDATE repo_runs SET catalog_attempt=%s WHERE id=%s", (number, rid))
    except Exception:
        return "held", _result(attempts), "authorization failed"
    return None


def _persist(database, rid, body, number, attempt, attempts):
    try:
        with database.connect() as db, db.transaction():
            row, note = _lock_row(db, rid, body)
            if note:
                return "held", _result(attempts), note
            if row["catalog_attempt"] != number or _done(row) != number - 1:
                return "held", _result(attempts), "attempt claim stale"
            prior = (row["result"] or {}).get("attempts") or []
            result = {"attempts": prior + [attempt], "passed": bool(attempt["passed"])}
            db.execute("UPDATE repo_runs SET result=%s WHERE id=%s", (Jsonb(result), rid))
    except Exception:
        return "held", _result(attempts), "persistence failed"
    return None


def iterate(database, rid, body, proposer=None):
    if proposer is None:  # runtime import: monkeypatch catalog_agent.propose to override
        from . import catalog_agent

        proposer = catalog_agent.propose
    attempts = []
    for number in range(1, body["max_attempts"] + 1):
        held = _claim(database, rid, body, number, attempts)
        if held:
            return held
        try:
            proposal, agent = proposer(body, attempts[-1] if attempts else None)
            if not isinstance(proposal, str) or not _agent_ok(agent):
                raise ValueError("invalid proposal record")
            attempt = {**catalog_checks.assess(body, proposal), "agent": agent, "number": number}
        except Exception:
            return "held", _result(attempts), "proposal failed"
        held = _persist(database, rid, body, number, attempt, attempts)
        if held:
            return held
        attempts.append(attempt)
        if attempt["passed"]:
            return "verified", {"attempts": attempts, "passed": True}, "all checks passed"
    return "rejected", {"attempts": attempts, "passed": False}, "checks failed"
