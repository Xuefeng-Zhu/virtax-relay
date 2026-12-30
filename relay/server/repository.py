"""Synthetic Software Factory repository runs (local exercise only).

Installed only in the unscoped cloud profile. Real public tasks require an
explicitly opted-in local terminal: RELAY_PUBLIC_AGENT=confirm, a TTY, and
one typed 'RUN <full-id>' per controller start. Simulated pool grant only.
"""

import hashlib
import json
import os
import queue
import re
import sys
import threading
import uuid
from typing import Literal

from fastapi import HTTPException, Response
from psycopg.types.json import Jsonb
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from . import catalog_checks, catalog_flow, code_repair, compute
from .access import Access
from .catalog_flow import CatalogBrief
from .controller import Conflict
from .repo_agent import generate
from .repo_patch import PIN, REPO, bundle

ID_RE = re.compile(r"ra_[0-9a-f]{32}")
UUID_RE = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
REQUEST_RE = re.compile(r"[A-Za-z0-9 ,.\-]{20,200}")
EXAMPLE_RE = re.compile(r"-?[0-9]{1,3}(?:\.[0-9]{1,2})? ?(?:fortnights?|fn)", re.IGNORECASE)
MAX_EXPECTED = 2_000_000_000_000
ACTIVE = ("awaiting_agent", "running")


class Example(BaseModel):
    model_config = {"extra": "forbid"}

    input: str
    expected: StrictInt


class Brief(BaseModel):
    model_config = {"extra": "forbid"}

    repo: str
    revision: str
    request: str
    examples: list[Example]
    pool_id: Literal["linux", "cluster"]
    pool_generation: StrictInt = Field(ge=1, lt=2**31)
    consent: StrictBool

    @field_validator("repo", "revision")
    @classmethod
    def _pin(cls, v: str, info) -> str:
        want = REPO if info.field_name == "repo" else PIN
        if v != want:
            raise ValueError(f"{info.field_name} must equal the pinned value")
        return v

    @field_validator("request")
    @classmethod
    def _request(cls, v: str) -> str:
        low = v.lower()
        if not REQUEST_RE.fullmatch(v):
            raise ValueError("request must be 20-200 chars of [A-Za-z0-9 ,.-]")
        if "fortnight" not in low or not re.search(r"\bfn\b", low):
            raise ValueError("request must mention fortnight and fn")
        if any(len(w) > 18 for w in v.split()):
            raise ValueError("max word length is 18")
        return v

    @field_validator("examples")
    @classmethod
    def _examples(cls, v: list[Example]) -> list[Example]:
        if not 2 <= len(v) <= 5:
            raise ValueError("need 2-5 examples")
        seen: set[str] = set()
        for ex in v:
            if not ex.input.isascii() or not EXAMPLE_RE.fullmatch(ex.input):
                raise ValueError(f"bad example input: {ex.input!r}")
            if ex.input.casefold() in seen:
                raise ValueError(f"duplicate example input: {ex.input!r}")
            seen.add(ex.input.casefold())
            if abs(ex.expected) > MAX_EXPECTED:
                raise ValueError("expected out of range")
        return v

    @field_validator("consent")
    @classmethod
    def _consent(cls, v: bool) -> bool:
        if v is not True:
            raise ValueError("consent must be true")
        return v


class CodeBrief(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["code"]
    max_attempts: StrictInt = Field(ge=1, le=3)
    examples: list[Example]
    request: str
    repo: str
    revision: str
    pool_id: Literal["linux", "cluster"]
    consent: StrictBool
    pool_generation: StrictInt = Field(ge=1, lt=2**31)

    @model_validator(mode="after")
    def _check_repair(self) -> "CodeBrief":
        code_repair.validate(self.model_dump())
        return self


class Coordinator:
    def __init__(self, database) -> None:
        self.database = database
        self.enabled = False
        self._queue: queue.Queue[str] = queue.Queue()
        self._lock = threading.Lock()
        self._keys: set[str] = set()
        self._confirmed = False

    def start(self, background: bool, stop: threading.Event) -> None:
        with self.database.connect() as db, db.transaction():
            db.execute(
                "CREATE TABLE IF NOT EXISTS repo_runs ("
                "id text PRIMARY KEY, tenant text NOT NULL, status text NOT NULL,"
                " body jsonb NOT NULL, result jsonb, note text NOT NULL DEFAULT '',"
                " key text NOT NULL, fingerprint text NOT NULL,"
                " pool_id text NOT NULL, pool_generation bigint NOT NULL,"
                " created_at timestamptz NOT NULL DEFAULT now())"
            )
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS repo_runs_tenant_key ON repo_runs (tenant, key)"
            )
            catalog_flow.migrate(db)
            db.execute(
                "UPDATE repo_runs SET status='held', note='interrupted by restart'"
                " WHERE status IN ('awaiting_agent','running')"
            )
        self.enabled = bool(
            background
            and os.environ.get("RELAY_PUBLIC_AGENT") == "confirm"
            and sys.stdin is not None
            and sys.stdin.isatty()
        )
        if self.enabled:
            threading.Thread(target=self._daemon, args=(stop,), name="repository", daemon=True).start()

    def submit(self, body: Brief | CodeBrief | CatalogBrief, key: str, actor) -> str:
        if actor.role != "owner":
            raise HTTPException(status_code=403, detail="owner role required")
        key = str(key)
        prefix = f"relay.ui1:{actor.tenant}:owner:"
        if not key.startswith(prefix) or not UUID_RE.fullmatch(key[len(prefix) :]):
            raise HTTPException(status_code=403, detail="idempotency key out of scope")
        data = body.model_dump()
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        with self._lock:
            with self.database.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(204185)")
                row = db.execute(
                    "SELECT id, fingerprint FROM repo_runs WHERE tenant=%s AND key=%s",
                    (actor.tenant, key),
                ).fetchone()
                if row is not None:
                    if row["fingerprint"] != fingerprint:
                        raise Conflict("idempotency key replay with different body")
                    return row["id"]
                if not self.enabled:
                    raise HTTPException(status_code=403, detail="repository disabled")
                if self._keys and key not in self._keys:
                    raise Conflict("controller already bound to a different key")
                access = Access(actor.tenant, "owner", fleet=True)
                compute.bind_request(access, key)
                compute.validate_actor(db, access, lock=True)
                if compute.require_pool(db, access, body.pool_id) != body.pool_generation:
                    raise Conflict("stale pool generation")
                busy = db.execute(
                    "SELECT 1 FROM repo_runs WHERE tenant=%s AND status = ANY(%s) LIMIT 1",
                    (actor.tenant, list(ACTIVE)),
                ).fetchone()
                if busy is not None:
                    raise Conflict("a run is already pending or running")
                rid = "ra_" + uuid.uuid4().hex
                db.execute(
                    "INSERT INTO repo_runs (id, tenant, status, body, key,"
                    " fingerprint, pool_id, pool_generation)"
                    " VALUES (%s,%s,'awaiting_agent',%s,%s,%s,%s,%s)",
                    (
                        rid,
                        actor.tenant,
                        Jsonb(data),
                        key,
                        fingerprint,
                        body.pool_id,
                        body.pool_generation,
                    ),
                )
            self._keys.add(key)
            self._queue.put(rid)
        return rid

    def confirm(self, rid: str, answer: str, runner=generate) -> dict:
        """One-shot decision: 'RUN <full id>' approves, anything else declines."""
        with self._lock:
            if self._confirmed:
                raise Conflict("controller already used")
            self._confirmed = True
        parts = str(answer).split()
        approved = len(parts) == 2 and parts[0] == "RUN" and parts[1] == rid
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (rid,))
            row = db.execute("SELECT * FROM repo_runs WHERE id=%s FOR UPDATE", (rid,)).fetchone()
            if row is None:
                raise Conflict("unknown run")
            if row["status"] != "awaiting_agent":
                raise Conflict(f"run is {row['status']}")
            if not approved:
                return self._hold(db, rid, "declined by operator")
            access = Access(row["tenant"], "owner", fleet=True)
            compute.validate_actor(db, access, lock=True)
            try:
                stale = compute.require_pool(db, access, row["pool_id"]) != row["pool_generation"]
            except Conflict:
                stale = True
            if stale:
                return self._hold(db, rid, "stale pool generation")
            cur = db.execute(
                "UPDATE repo_runs SET status='running' WHERE id=%s AND status='awaiting_agent'",
                (rid,),
            )
            if cur.rowcount != 1:
                raise Conflict("run left awaiting state")
            body = row["body"]
        if body.get("kind") in {"catalog", "code"}:
            iterate = code_repair.iterate if body["kind"] == "code" else catalog_flow.iterate
            try:
                status, result, note = iterate(self.database, rid, body)
            except Exception:
                return self._finish(rid, "held", None, "unexpected error; no retry")
            return self._finish(rid, status, result, note)
        try:
            result = runner(body)  # model runs outside any transaction
        except Exception:
            return self._finish(rid, "held", None, "agent error")
        passed = isinstance(result, dict) and result.get("passed") is True
        return self._finish(rid, "verified" if passed else "rejected", result, "")

    @staticmethod
    def _hold(db, rid: str, note: str) -> dict:
        db.execute("UPDATE repo_runs SET status='held', note=%s WHERE id=%s", (note, rid))
        return {"id": rid, "status": "held"}

    def _finish(self, rid: str, status: str, result, note: str) -> dict:
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (rid,))
            row = db.execute("SELECT * FROM repo_runs WHERE id=%s FOR UPDATE", (rid,)).fetchone()
            if row is None or row["status"] != "running":
                raise Conflict("run is not running")
            access = Access(row["tenant"], "owner", fleet=True)
            compute.validate_actor(db, access, lock=True)
            try:
                stale = compute.require_pool(db, access, row["pool_id"]) != row["pool_generation"]
            except Exception:
                stale = True
            if stale:
                status, result, note = "held", None, "pool generation changed"

            if status == "held" and row["body"].get("kind") in {"catalog", "code"}:
                previous_attempts = (row["result"] or {}).get("attempts", [])
                failed_attempts = [
                    attempt for attempt in previous_attempts if attempt.get("passed") is False
                ]
                result = {"passed": False, "attempts": failed_attempts} if failed_attempts else None
            db.execute(
                "UPDATE repo_runs SET status=%s, result=%s, note=%s WHERE id=%s",
                (status, Jsonb(result) if result is not None else None, note, rid),
            )
        return {"id": rid, "status": status}

    def _daemon(self, stop: threading.Event) -> None:
        if sys.stdin is None:
            return
        while not stop.is_set():
            try:
                rid = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                with self.database.connect() as db:
                    row = db.execute(
                        "SELECT id, tenant, body FROM repo_runs WHERE id = %s", (rid,)
                    ).fetchone()
                if row is None:
                    continue
                body = row["body"]
                print(f"[repository] pending id={row['id']}", flush=True)
                print(f"[repository] request={body.get('request')!r}", flush=True)
                if isinstance(body, dict) and body.get("kind") == "catalog":
                    field_text = json.loads(body["source"]["text"])[body["field"]]
                    print(
                        "consent: file="
                        + repr(body["path"])
                        + " sha="
                        + repr(body["sha256"])
                        + " field="
                        + repr(body["field"]),
                        flush=True,
                    )
                    print("rules=" + repr(body["rules"]), flush=True)
                    print("max_attempts=" + repr(body["max_attempts"]), flush=True)
                    print("attempt=1 blind_to_rules=True input=" + repr(field_text), flush=True)
                    if body["max_attempts"] == 2:
                        print(
                            "attempt=2 blind_to_rules=False feedback=" + repr(body["rules"]), flush=True
                        )
                else:
                    print(f"[repository] examples={body.get('examples')!r}", flush=True)
                    if body.get("kind") == "code":
                        print(
                            f"[repository] up to {body['max_attempts']} Vibe sessions (up to 8 turns each). First draft sees public source and request only. Corrections receive the previous file and failed cases including expected and actual values. Stop on pass, repeat or uncertainty.",
                            flush=True,
                        )
                print(
                    f"[{row['tenant']}] pin repo={body.get('repo')!r}"
                    f" revision={body.get('revision')!r}"
                    f" pool_id={body.get('pool_id')!r}"
                    f" pool_generation={body.get('pool_generation')!r}",
                    flush=True,
                )
                print(
                    "[repository] PUBLIC ONLY. Verify Pro PAYG is off. Type RUN <full id>"
                    " to approve or anything else to decline",
                    flush=True,
                )
                raw = os.read(sys.stdin.fileno(), 128)  # never inside a transaction
                answer = raw.decode("utf-8", "replace")
                if not answer:
                    self.confirm(rid, "")
                    return
                self.confirm(rid, answer.strip())
            except Exception as exc:
                print(f"[repository] {type(exc).__name__}", flush=True)
            return  # one confirmed run per controller start


def install_repository(app, database, Actor, Key):
    """Register endpoints; caller installs only in the unscoped cloud profile."""
    coordinator = Coordinator(database)
    catalog_flow.install_catalog(app, database, Actor, Key)  # register before dynamic routes

    def _row(rid: str, tenant: str) -> dict:
        if not ID_RE.fullmatch(rid):
            raise HTTPException(status_code=404, detail="run not found")
        with database.connect() as db:
            row = db.execute(
                "SELECT * FROM repo_runs WHERE id=%s AND tenant=%s", (rid, tenant)
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="run not found")
        return row

    @app.get("/api/repository")
    def list_runs(actor: Actor):
        with database.connect() as db:
            rows = db.execute(
                "SELECT id, status, body, created_at FROM repo_runs"
                " WHERE tenant=%s ORDER BY created_at DESC LIMIT 20",
                (actor.tenant,),
            ).fetchall()
        return {
            "enabled": coordinator.enabled and not coordinator._keys and not coordinator._confirmed,
            "runs": [
                {"id": r["id"], "status": r["status"], "body": r["body"], "created_at": r["created_at"]}
                for r in rows
            ],
        }

    @app.get("/api/repository/{rid}")
    def get_run(rid: str, actor: Actor):
        row = _row(rid, actor.tenant)
        return {
            "id": row["id"],
            "status": row["status"],
            "body": row["body"],
            "created_at": row["created_at"],
            "result": row["result"],
            "note": row["note"],
        }

    @app.get("/api/repository/{rid}/draft")
    def get_draft(rid: str, actor: Actor):
        row = _row(rid, actor.tenant)
        if row["status"] != "verified" or row["result"] is None:
            raise Conflict("no verified result attached to this run")
        try:
            export = {"catalog": catalog_checks.bundle, "code": code_repair.bundle}.get(
                row["body"].get("kind"), bundle
            )
            payload = export(
                {
                    "id": row["id"],
                    "status": row["status"],
                    "body": row["body"],
                    "result": row["result"],
                }
            )
        except (ValueError, RuntimeError) as exc:
            raise Conflict("bundle failed") from exc
        return Response(
            content=payload,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{rid}.zip"'},
        )

    @app.post("/api/repository")
    def post_run(body: Brief | CodeBrief | CatalogBrief, key: Key, actor: Actor):
        if isinstance(body, CatalogBrief):
            body = body.hydrate(database, actor)
        return {"id": coordinator.submit(body, key, actor)}

    return coordinator
