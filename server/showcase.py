"""Public Hub transport. No controller routes, provider clients or cloud credentials."""

import hashlib
import json
import os
import re
import secrets
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from durable import Conflict, Engine
from scripts.verify_hub_trial import read_trial, verify

from .db import DB
from .local import ROOT
from .showcase_hub import Journey, compute, directory, find, read, require, seed

ASSETS = ROOT / "web/showcase-dist"
QUEUE = "relay.public.hub"
COOKIE = "relay_hub_guest"
BASE = "/api/hub"


def evidence():
    trial = read_trial()
    report = verify(trial)
    obs = trial["copy_observation"]
    return dict(
        report=report,
        marker=obs["memory"][:12],
        disks=list(obs["disks"]),
        postgres=obs["postgres"]["1105"],
        redis=obs["redis"]["1105"],
    )


def fail(status, message):
    return JSONResponse({"error": {"message": message}}, status_code=status)


def prune(conn):
    # Sessions expire together with their approval graphs. Keep cleanup bounded.
    ids = [
        r["tenant"]
        for r in conn.execute(
            "SELECT tenant FROM relay_guests WHERE expires_at<=now() LIMIT 50 FOR UPDATE SKIP LOCKED"
        )
    ]
    if ids:
        for table in ("dw_events", "dw_inbox", "dw_steps"):
            conn.execute(
                f"DELETE FROM {table} WHERE run_id IN (SELECT id FROM dw_runs WHERE queue=%s AND tenant=ANY(%s))",
                (QUEUE, ids),
            )
        conn.execute("DELETE FROM dw_runs WHERE queue=%s AND tenant=ANY(%s)", (QUEUE, ids))
        conn.execute("DELETE FROM relay_guests WHERE tenant=ANY(%s)", (ids,))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def create_app(url=None, *, local=False):
    db = DB(url or os.environ["SHOWCASE_DATABASE_URL"])
    engine = Engine(db, queue=QUEUE)
    proof = evidence()

    @asynccontextmanager
    async def lifespan(app):
        engine.migrate()
        with db.connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS relay_guests (
              tenant text PRIMARY KEY, state jsonb NOT NULL,
              expires_at timestamptz NOT NULL DEFAULT now()+interval '24 hours')""")
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    admission = threading.BoundedSemaphore(8)

    @app.exception_handler(HTTPException)
    async def error(request, exc):
        return fail(exc.status_code, exc.detail)

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        api = request.url.path.startswith("/api/")
        if api and (
            request.headers.get("x-relay-demo") != "1"
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            return fail(403, "Open the demo in this browser.")
        if api:
            if not admission.acquire(blocking=False):
                return fail(429, "Try again shortly.")
            try:
                if request.method == "POST":
                    size = request.headers.get("content-length", "")
                    if not size.isdigit() or int(size) > 16384:
                        return fail(413, "Keep the demo input under 16 KB.")
                    try:
                        data = await request.json()
                        if not isinstance(data, dict) or "\\u0000" in json.dumps(data):
                            raise ValueError()
                        json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
                        request.state.data = data
                    except (ValueError, RecursionError):
                        return fail(422, "Check the submitted fields.")
                response = await call_next(request)
            finally:
                admission.release()
            response.headers["Cache-Control"] = "private, no-store"
        else:
            response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        )
        return response

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/app")
    @app.get("/")
    def home():
        return FileResponse(ASSETS / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/symbol.svg")
    def logo():
        return FileResponse(ASSETS / "symbol.svg")

    @app.get("/demo/evidence")
    def archive():
        return proof

    @app.get(BASE)
    @app.get(BASE + "/compute")
    @app.get(BASE + "/projects/{pid}/{section}")
    @app.get(BASE + "/projects/{pid}/{section}/{key}")
    @app.get(BASE + "/projects/{pid}/{section}/{key}/logs")
    def get(request: Request, response: Response, environment_id: str = "prod"):
        pid = request.path_params.get("pid", "")
        section = request.path_params.get("section", "")
        key = request.path_params.get("key", "")
        tenant = digest(request.cookies.get(COOKIE, ""))
        with db.connect() as conn, conn.transaction():
            row = conn.execute(
                "SELECT state FROM relay_guests WHERE tenant=%s AND expires_at>now()", (tenant,)
            ).fetchone()
            if not row:
                if pid:
                    raise HTTPException(409, "Session expired. Reload to start again.")
                conn.execute("SELECT pg_advisory_xact_lock(208884)")
                prune(conn)
                if conn.execute("SELECT count(*) AS n FROM relay_guests").fetchone()["n"] >= 1500:
                    raise HTTPException(429, "Demo capacity reached. Try again later.")
                token = secrets.token_hex(32)
                state = seed()
                conn.execute(
                    "INSERT INTO relay_guests(tenant,state) VALUES(%s,%s)", (digest(token), Jsonb(state))
                )
                response.set_cookie(
                    COOKIE,
                    token,
                    max_age=86400,
                    httponly=True,
                    secure=not local,
                    samesite="lax",
                    path=BASE,
                )
            else:
                state = row["state"]
        if request.url.path == BASE + "/compute":
            return compute(state)
        if not pid:
            return directory(state)
        return read(
            find(state["projects"], pid),
            section,
            key,
            environment_id,
            request.url.path.endswith("/logs"),
        )

    @app.post(BASE + "/{path:path}")
    def post(path: str, request: Request, response: Response):
        token = request.cookies.get(COOKIE, "")
        tenant = digest(token)
        key = request.headers.get("idempotency-key", "")
        if not re.fullmatch("[a-zA-Z0-9_-]{1,96}", key):
            raise HTTPException(400, "Missing request identifier.")
        data = request.state.data
        signature = digest(json.dumps([path, data], sort_keys=True))
        with db.connect() as conn, conn.transaction():
            row = conn.execute(
                "SELECT state FROM relay_guests WHERE tenant=%s AND expires_at>now() FOR UPDATE",
                (tenant,),
            ).fetchone()
            require(row, "Reload to start a new demo.")
            state = row["state"]
            if path == "reset":
                conn.execute("UPDATE relay_guests SET expires_at=now() WHERE tenant=%s", (tenant,))
                response.delete_cookie(COOKIE, path=BASE)
                return {"id": "reset"}
            if key in state["receipts"]:
                prev, record = state["receipts"][key]
                require(signature == prev)
                return {"id": record}
            require(len(state["receipts"]) < 160, "Reset the demo to start a new session.")
            try:
                record = Journey(engine, conn, tenant, proof).write(state, path.split("/"), data)
            except ValidationError:
                raise HTTPException(422, "Check the submitted fields. Use sample values only.") from None
            except Conflict:
                raise HTTPException(409, "This decision is no longer pending.") from None
            state["receipts"][key] = [signature, record]
            require(len(json.dumps(state)) < 128000, "Demo capacity reached. Reset to start again.")
            conn.execute("UPDATE relay_guests SET state=%s WHERE tenant=%s", (Jsonb(state), tenant))
            return {"id": record}

    app.mount("/assets", StaticFiles(directory=ASSETS / "assets", check_dir=False))
    return app
