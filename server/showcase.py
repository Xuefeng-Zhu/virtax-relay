"""Public Northwind walkthrough. Only the demo queue and reviewed archive are accessible."""

import hashlib
import os
import re
import secrets
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from durable import Conflict, Engine
from scripts.verify_hub_trial import read_trial, verify

from .db import DB
from .local import ROOT

ASSETS = ROOT / "web/showcase-dist"
QUEUE = "relay.northwind.v1"
COOKIE = "relay_visit"
STEPS = {
    "prepare": "activity",
    "deploy": "approval",
    "monitor": "activity",
    "investigate": "approval",
    "fork": "activity",
    "repair": "activity",
    "release": "approval",
    "check": "activity",
    "retry": "approval",
    "recover": "activity",
}
GRAPH = {
    "steps": {
        key: {"kind": kind, "name": key, "after": [previous] if previous else []}
        for (key, kind), previous in zip(STEPS.items(), [None, *list(STEPS)[:-1]], strict=True)
    }
}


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


def prune(db):
    # Only this dedicated demo queue. Lock in the same order as the engine.
    ids = [
        row["id"]
        for row in db.execute(
            """SELECT id FROM dw_runs WHERE queue=%s AND created_at < now() - interval '24 hours'
           ORDER BY created_at LIMIT 200 FOR UPDATE SKIP LOCKED""",
            (QUEUE,),
        )
    ]
    if ids:
        for sql in (
            "DELETE FROM dw_events WHERE run_id=ANY(%s)",
            "DELETE FROM dw_inbox WHERE run_id=ANY(%s)",
            "DELETE FROM dw_steps WHERE run_id=ANY(%s)",
            "DELETE FROM dw_runs WHERE id=ANY(%s)",
        ):
            db.execute(sql, (ids,))


def create_app(url=None, *, local=False):
    db = DB(url or os.environ["SHOWCASE_DATABASE_URL"])
    engine = Engine(db, queue=QUEUE)
    proof = evidence()
    # Results of bounded, scripted activities. Never accept commands, repository URLs or credentials.
    handlers = {
        "prepare": lambda *_: {"checks": 7, "shipped_count": 1},
        "monitor": lambda *_: {"healthy": 6, "stuck": 16},
        "fork": lambda *_: {"order": 1105, "marker": proof["marker"]},
        "repair": lambda *_: {"qa": [7101, 7102], "preview": [7101, 7102]},
        "check": lambda *_: {"new_order": "shipped", "backlog": 16},
        "recover": lambda *_: {"requeued": 16, "shipped": 18},
    }
    wake = threading.Event()
    stop = threading.Event()

    def work():
        while not stop.is_set():
            try:
                if engine.tick("showcase", handlers, skip_locked=True):
                    continue
            except Exception:
                # Retry transient disconnects without logging connection strings.
                print("Demo worker paused. Retrying.", flush=True)
            wake.wait(4)
            wake.clear()

    @asynccontextmanager
    async def lifespan(app):
        engine.migrate()
        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        try:
            yield
        finally:
            stop.set()
            wake.set()
            worker.join(timeout=5)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    admission = threading.BoundedSemaphore(8)

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if request.method == "POST" and (
            request.headers.get("x-relay-demo") != "1"
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            return Response(status_code=403)
        if request.url.path.startswith("/demo/"):
            if not admission.acquire(blocking=False):
                return Response(status_code=429)
            try:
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

    @app.get("/")
    def home():
        return FileResponse(ASSETS / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/symbol.svg")
    def logo():
        return FileResponse(ASSETS / "symbol.svg")

    @app.get("/demo/evidence")
    def archive():
        return proof

    def state(request, response, action=None):
        token = request.cookies.get(COOKIE, "")
        if action == "reset" or not re.fullmatch(r"[0-9a-f]{64}", token):
            if action not in (None, "reset"):
                raise HTTPException(409, "Refresh your session")
            token = secrets.token_hex(32)
            response.set_cookie(
                COOKIE,
                token,
                max_age=86400,
                httponly=True,
                secure=not local,
                samesite="lax",
                path="/demo",
            )
            return {"steps": {}, "status": "new"}
        tenant = hashlib.sha256(token.encode()).hexdigest()
        with db.connect() as conn, conn.transaction():
            if action == "create":
                conn.execute("SELECT pg_advisory_xact_lock(208884)")
                prune(conn)
                count = conn.execute(
                    "SELECT count(*) AS n FROM dw_runs WHERE queue=%s", (QUEUE,)
                ).fetchone()
                if count["n"] >= 3000:
                    raise HTTPException(429, "Demo capacity reached")
                rid = engine.start(tenant, "northwind", GRAPH, db=conn)
            else:
                run = conn.execute(
                    "SELECT id FROM dw_runs WHERE tenant=%s AND queue=%s AND request_key='northwind'",
                    (tenant, QUEUE),
                ).fetchone()
                if not run:
                    if action:
                        raise HTTPException(409, "Start a new task")
                    return {"steps": {}, "status": "new"}
                rid = run["id"]
                if action:
                    try:
                        engine.approve(tenant, rid, action, action, "visitor", True, db=conn)
                    except Conflict:
                        raise HTTPException(409, "Refresh to review the current step") from None
        if action:
            wake.set()
        current = engine.describe(tenant, rid)
        return {
            "status": current["status"],
            "steps": {
                key: {"status": s["status"], "result": s["output"] if s["kind"] == "activity" else None}
                for key, s in current["steps"].items()
            },
        }

    @app.get("/demo/state")
    def status(request: Request, response: Response):
        return state(request, response)

    @app.post("/demo/{action}")
    def advance(action: str, request: Request, response: Response):
        if action not in ("create", "reset") and STEPS.get(action) != "approval":
            raise HTTPException(404)
        return state(request, response, action)

    app.mount("/assets", StaticFiles(directory=ASSETS / "assets", check_dir=False))
    return app
