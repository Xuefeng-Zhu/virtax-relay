import asyncio
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from http.client import HTTPException as TransportError
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import Access, authenticate
from .controller import Command, Conflict, Start, Worker, submit
from .db import DB, public, snapshot
from .execution import fleet_snapshot
from .provider import Emulator

Key = Annotated[
    str, Header(alias="Idempotency-Key", min_length=8, max_length=128, pattern="^[A-Za-z0-9._:-]+$")
]


def seed(database, worker):
    with database.connect() as db:
        if db.execute("SELECT 1 FROM runs WHERE provider='emulator' LIMIT 1").fetchone():
            return

        def run(cmd, rid=None):
            op = submit(db, "emulator", str(uuid4()), cmd, rid)
            worker.tick()
            saved = db.execute("SELECT * FROM operations WHERE id=%s", (op["id"],)).fetchone()
            if saved["status"] != "succeeded":
                raise RuntimeError("Demo fixture failed: " + saved["kind"])
            return saved

        start = run(Start(provider="emulator"))
        rid, main = start["run_id"], start["result"]["branch_id"]

        def step(kind, bid=main, **fields):
            return run(Command(kind=kind, branch_id=bid, generation=1, **fields), rid)["result"]

        cp = step("checkpoint")["checkpoint_id"]
        for name, strategy in (("quick-fix", "quick"), ("full-fix", "robust")):
            bid = step("fork", name=name, checkpoint_id=cp)["branch_id"]
            step("mutate", bid, strategy=strategy)
        step("effect", bid, effect_key="build-report")


def application(
    url,
    provider="emulator",
    *,
    preload=False,
    background=True,
    adapter=None,
    ci_folder=None,
    fleet=False,
    cloud=False,
    fleet_slots=3,
    fleet_tenant_slots=2,
    hub_attached=False,
):
    if provider == "hub":
        if preload or cloud or fleet or ci_folder is not None or adapter is not None:
            raise ValueError("Hub mode has its own execution and authentication boundary")
        from .hub.api import create_app

        return create_app(DB(url), attached=hub_attached)
    if hub_attached:
        raise ValueError("Attaching a Cloud ledger requires Hub mode")
    if ci_folder is not None and provider != "emulator":
        raise ValueError("The synthetic CI lab requires the emulator")
    if ci_folder is not None:
        from .receiver import request as read_ci
    database = DB(url)
    operators_file = os.environ.get("RELAY_OPERATORS_FILE")
    if cloud and (not fleet or provider != "emulator" or adapter is not None):
        raise ValueError("Cloud preview requires the dedicated local Fleet emulator")
    if adapter is None:
        if provider == "virtax":
            from .runner import NativeRunner

            adapter = NativeRunner()
        elif provider == "emulator":
            adapter = Emulator(database)
        else:
            raise ValueError("Unknown provider")
    single_server = provider == "virtax" and getattr(adapter, "endpoint", "").startswith("one-server:")
    worker = Worker(database, provider, adapter)
    worker.ci_folder = ci_folder
    stop, wake = threading.Event(), threading.Event()

    scheduler = None
    if fleet:
        from .fleet import Fleet
        from .jobs import Action, Manifest

        JobSpec = Manifest
        JobAction = Action
        if cloud:
            from . import compute, factory
            from .templates import TemplateFleet, install_templates

            JobSpec = factory.FactoryManifest
            JobAction = factory.FactoryAction
        scheduler = (TemplateFleet if cloud else Fleet)(
            worker, fleet_slots, fleet_tenant_slots, cloud=cloud
        )

    def loop(slot):
        while not stop.is_set():
            try:
                worked = scheduler.tick(slot) if scheduler else worker.tick()
                if worked:
                    continue
            except Exception as exc:
                logging.error(
                    "Worker interrupted (%s). Recovering from committed intents.", type(exc).__name__
                )
            wake.wait(0.20 if scheduler else 0.65)
            wake.clear()

    @asynccontextmanager
    async def lifespan(_):
        database.migrate()
        if provider == "virtax" and hasattr(adapter, "endpoint"):
            database.bind_native(adapter.endpoint)
        if scheduler:
            scheduler.migrate(scoped=operators_file is not None)
        else:
            with database.connect() as db:
                if db.execute("SELECT to_regclass('fleet_jobs') IS NOT NULL AS fleet").fetchone()[
                    "fleet"
                ]:
                    raise RuntimeError("A fleet ledger requires --fleet")
        if cloud and operators_file is None:
            app.state.repository.start(background, stop)
            app.state.workstreams.start()
        if not scheduler and preload and provider == "emulator" and operators_file is None:
            seed(database, worker)
        threads = [
            threading.Thread(target=loop, args=(i + 1,), daemon=True, name=f"reconciler-{i + 1}")
            for i in range(fleet_slots if scheduler else 1)
        ]
        if background:
            for thread in threads:
                thread.start()
        try:
            yield
        finally:
            stop.set()
            wake.set()
            if background:
                if hasattr(adapter, "interrupt"):
                    adapter.interrupt()
                for thread in threads:
                    await asyncio.to_thread(thread.join)
            if scheduler:
                worker.residents.close()
            if hasattr(adapter, "close"):
                adapter.close()

    def identify(request: Request):
        if cloud:
            return compute.identify(database, operators_file, request)
        if request.headers.getlist("x-relay-profile"):
            raise HTTPException(401, "This controller does not accept workspace profiles")
        actor = authenticate(operators_file, request.headers.getlist("authorization"))
        return Access(actor.tenant or "local", actor.role, fleet=True) if scheduler else actor

    # FastAPI caches this dependency only within one request, including on /api/controller.
    Actor = Annotated[Access, Depends(identify)]
    app = FastAPI(title="Virtax Relay", lifespan=lifespan, dependencies=[Depends(identify)])
    app.state.worker = worker
    app.state.fleet = scheduler
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def local(request: Request, call_next):
        origin = request.headers.get("origin")
        if (
            request.method != "GET"
            and origin
            and origin != f"{request.url.scheme}://{request.url.netloc}"
        ):
            return JSONResponse({"detail": "Foreign origin refused"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Conflict)
    async def conflict(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/api/controller")
    def controller():
        if cloud:
            return dict(provider=provider, cloud=True, simulated=True)
        # Compare these identities across an operator-initiated crash trial.
        # No process control is exposed over HTTP.
        with database.connect() as db:
            started = db.execute("SELECT pg_postmaster_start_time() AS started").fetchone()
            return dict(
                provider=provider,
                single_server=single_server,
                pid=os.getpid(),
                postgres_started_at=started["started"],
            )

    @app.get("/api/runs")
    def runs(actor: Actor):
        with database.connect() as db:
            listing = db.execute(
                """SELECT r.id, r.task, r.created_at, a.sha256 AS selected,
                                   (SELECT count(*) FROM branches b WHERE b.run_id=r.id) AS branches
                                   FROM runs r LEFT JOIN artifacts a ON a.run_id=r.id
                                   WHERE r.provider=%s AND r.tenant IS NOT DISTINCT FROM %s
                                   AND r.task = ANY(%s::text[]) ORDER BY EXISTS(SELECT 1 FROM resources x
                                   WHERE x.run_id=r.id AND x.kind='machine' AND NOT x.destroyed) DESC,
                                   r.created_at DESC""",
                (provider, actor.tenant, actor.tasks),
            ).fetchall()
            if actor.tenant is not None:
                return dict(
                    provider=provider,
                    runs=listing,
                    tenant=actor.tenant,
                    role=actor.role,
                    **({"fleet": True} if scheduler else {}),
                )
            return dict(provider=provider, runs=listing)

    def visible_run(db, rid, actor):
        run = db.execute(
            """SELECT * FROM runs WHERE id=%s AND provider=%s
               AND tenant IS NOT DISTINCT FROM %s AND task = ANY(%s::text[])""",
            (rid, provider, actor.tenant, actor.tasks),
        ).fetchone()
        if not run:
            raise HTTPException(404, "Run not found")
        return run

    @app.get("/api/runs/{rid}")
    def read_run(rid: str, actor: Actor):
        with database.connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            state = snapshot(db, visible_run(db, rid, actor))
            if single_server:
                state["single_server"] = True
        return decorate(state, rid)

    def decorate(state, rid):
        if scheduler and state["task"] == "invoice":
            state["invoice"] = worker.residents.snapshot(rid)
            return state
        if ci_folder is not None:
            # Never hold the snapshot transaction across receiver I/O. This
            # observation is advisory. Only the receiver commit can guard HEAD.
            head = None
            try:
                code, body = read_ci(ci_folder, "GET", "/head/" + rid)
                if code == 200 and isinstance(body, dict) and set(body) == {"revision"}:
                    value = body["revision"]
                    if isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value):
                        head = value
            except (OSError, TransportError, ValueError, RuntimeError, RecursionError):
                pass
            state["ci"] = {"base_revision": head, "synthetic": True}
        return state

    if scheduler:
        if cloud:
            install_templates(app, scheduler, Actor, Key, wake)
            if operators_file is None:
                from . import workstreams
                from .repository import install_repository

                app.state.repository = install_repository(app, database, Actor, Key)
                app.state.workstreams = workstreams.install(app, database, Actor, Key, wake)
                scheduler.workstreams = app.state.workstreams

            @app.get("/api/workspace")
            def workspace(actor: Actor):
                with database.connect() as db, db.transaction():
                    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    return compute.workspace(db, actor)

            @app.post("/api/workspace/compute")
            def configure_pool(body: compute.PoolChange, key: Key, actor: Actor):
                result = compute.configure(database, actor, key, body)
                wake.set()
                return result

            @app.post("/api/workspace/members")
            def configure_access(body: compute.MemberChange, key: Key, actor: Actor):
                return compute.configure(database, actor, key, body)

        @app.get("/api/jobs")
        def jobs(actor: Actor):
            with database.connect() as db, db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                return scheduler.listing(db, actor)

        @app.get("/api/jobs/{rid}")
        def detail(rid: str, actor: Actor):
            with database.connect() as db, db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                job = scheduler.listing(db, actor, rid)
                state = snapshot(db, visible_run(db, rid, actor))
                events = db.execute(
                    "SELECT kind,detail,at FROM fleet_events WHERE run_id=%s ORDER BY seq", (rid,)
                ).fetchall()
            response = dict(job=job, run=decorate(state, rid), events=events)
            response["execution"] = fleet_snapshot(job, state, events)
            if cloud and "brief" in job["manifest"]:
                response["acceptance"] = factory.acceptance(job["manifest"], state["branches"])
            return response

        @app.post("/api/jobs", status_code=202)
        def queue(body: JobSpec, key: Key, actor: Actor):
            accepted = scheduler.post(actor, key, body)
            wake.set()
            return accepted

        @app.post("/api/jobs/{rid}/actions", status_code=202)
        def control(rid: str, body: JobAction, key: Key, actor: Actor):
            accepted = scheduler.post(actor, key, body, rid)
            wake.set()
            return accepted

    @app.get("/api/runs/{rid}/artifact")
    def artifact(rid: str, actor: Actor):
        with database.connect() as db:
            item = db.execute(
                """SELECT a.source, r.task FROM artifacts a JOIN runs r ON r.id=a.run_id
                   WHERE a.run_id=%s AND r.provider=%s AND r.tenant IS NOT DISTINCT FROM %s
                   AND r.task = ANY(%s::text[])""",
                (rid, provider, actor.tenant, actor.tasks),
            ).fetchone()
            if not item:
                raise HTTPException(404, "No verified artifact selected")
            return Response(
                item["source"],
                media_type="text/plain",
                headers={"Content-Disposition": f'attachment; filename="{item["task"]}.py"'},
            )

    def accept(actor, cmd, key, rid=None):
        if scheduler:
            raise Conflict("Use the bounded fleet job API")
        with database.connect() as db:
            if rid is not None:
                visible_run(db, rid, actor)
            accepted = submit(db, provider, key, cmd, rid, tenant=actor.tenant)
        wake.set()
        return public(accepted)

    @app.post("/api/runs", status_code=202)
    def start(body: Start, key: Key, actor: Actor):
        actor.require_start(body.task)
        return accept(actor, body, key)

    @app.post("/api/runs/{rid}/operations", status_code=202)
    def operate(rid: str, body: Command, key: Key, actor: Actor):
        actor.require_command(body)
        if body.kind in ("approve", "publish", "reconcile_ci") and ci_folder is None:
            raise Conflict("Start the separate synthetic receiver with ./demo --ci")
        # A move on a one-server installation can never be dispatched. Reject
        # it before the worker marks a healthy branch as uncertain.
        if single_server and body.kind == "move":
            raise Conflict("Moving a machine requires a multi-server installation")
        return accept(actor, body, key, rid)

    web = Path(__file__).resolve().parent.parent / "web/dist"
    if web.is_dir():

        class UI(StaticFiles):
            async def get_response(self, path, scope):
                if scheduler and path in (".", "index.html"):
                    index = (
                        (web / "index.html").read_text().replace("<html ", '<html data-fleet="true" ', 1)
                    )
                    if cloud:
                        index = index.replace("<html ", '<html data-cloud="true" ', 1)
                    return HTMLResponse(index)
                return await super().get_response(path, scope)

        app.mount("/", UI(directory=web, html=True), name="ui")
    return app
