"""The Hub has a separate authenticated surface and no demo identity fallback."""

import os
from contextlib import contextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg.errors import UniqueViolation
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .. import hub_preview
from ..local import ROOT
from . import catalog, models, sources
from .identity import Problem, authenticate, grant, once, require, set_role
from .store import migrate

BASE = "/api/hub"
PROJECT = BASE + "/projects/{pid}"


def error(status, code, message):
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def create_app(database, *, attached=False, preview=None):
    if preview is None and os.environ.get("RELAY_HUB_PREVIEW_DOMAIN"):
        preview = hub_preview.Settings(
            os.environ.get("RELAY_HUB_CONTROL_ORIGIN", ""), os.environ["RELAY_HUB_PREVIEW_DOMAIN"]
        )
    migrate(database, attached=attached)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.database = database
    hosts = ["localhost", "127.0.0.1", "testserver"]
    if preview:
        hosts.append(urlsplit(preview.control_origin).hostname)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            if request.headers.get("origin", str(request.base_url).rstrip("/")) != str(
                request.base_url
            ).rstrip("/"):
                return error(403, "origin", "Use the same origin")
            if (
                request.method == "POST"
                and request.headers.get("content-type", "").split(";")[0] != "application/json"
            ):
                return error(415, "content_type", "Expected JSON")
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return error(exc.status, exc.code, str(exc))

    @app.exception_handler(UniqueViolation)
    async def conflict(request, exc):
        return error(409, "conflict", "Resource already exists")

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        return error(422, "invalid", "Check the submitted fields")

    @contextmanager
    def session(request, pid=None, role="viewer"):
        with database.connect() as db, db.transaction():
            actor = authenticate(db, request.headers.get("authorization", ""))
            access = grant(db, actor["id"], pid, role) if pid else actor
            yield db, access

    def write(db, request, actor_id, body, action, *, pending=None):
        key = request.headers.get("idempotency-key", "")
        return once(db, actor_id, key, [request.url.path, body.model_dump()], action, pending=pending)

    @app.get(BASE)
    def home(request: Request):
        with session(request) as (db, actor):
            return catalog.directory(db, actor)

    @app.post(BASE + "/projects")
    def project(request: Request, body: models.Project):
        with session(request) as (db, actor):
            require(
                actor["workspace_id"] == body.workspace_id and actor["role"] == "owner",
                403,
                "forbidden",
                "Workspace owner required",
            )
            return write(db, request, actor["id"], body, lambda: catalog.create_project(db, actor, body))

    @app.post(PROJECT + "/members")
    def member(request: Request, pid: str, body: models.Member):
        with session(request, pid, "owner") as (db, access):
            return write(
                db,
                request,
                access.actor_id,
                body,
                lambda: set_role(db, access, body.actor_id, body.role),
            )

    @app.post(PROJECT + "/services")
    def service(request: Request, pid: str, body: models.Service):
        with session(request, pid, "owner") as (db, access):
            return write(
                db, request, access.actor_id, body, lambda: catalog.create_service(db, access, body)
            )

    @app.post(PROJECT + "/services/{sid}/access")
    def repository_access(request: Request, pid: str, sid: str, body: models.SourceDecision):
        with session(request, pid, "owner") as (db, access):
            return write(
                db,
                request,
                access.actor_id,
                body,
                lambda: dict(sources.decide(db, access, sid, body.action, body.version), id=sid),
            )

    @app.post(PROJECT + "/tasks")
    def task(request: Request, pid: str, body: models.Task):
        with session(request, pid, "developer") as (db, access):
            return write(
                db, request, access.actor_id, body, lambda: catalog.create_task(db, access, body)
            )

    @app.post(PROJECT + "/tasks/{tid}/restore")
    def restore(request: Request, pid: str, tid: str, body: models.Restore):
        from .retention import request_restore

        with session(request, pid, "developer") as (db, access):

            def queue():
                oid = request_restore(
                    db, access, tid, body.environment_id, request.headers["idempotency-key"]
                )
                return {"id": oid}

            return write(db, request, access.actor_id, body, queue)

    @app.get(PROJECT + "/services/{sid}/logs")
    def logs(request: Request, pid: str, sid: str, environment_id: str | None = None):
        with session(request, pid) as (db, access):
            return catalog.logs(db, access, sid, environment_id)

    @app.get(PROJECT + "/services/{sid}/telemetry")
    def service_telemetry(request: Request, pid: str, sid: str, environment_id: str | None = None):
        from .telemetry import summary

        with session(request, pid) as (db, access):
            return summary(db, access, environment_id, sid)

    @app.get(PROJECT + "/{section}")
    def collection(request: Request, pid: str, section: str, environment_id: str | None = None):
        with session(request, pid) as (db, access):
            return catalog.collection(db, access, section, environment_id)

    @app.get(PROJECT + "/{section}/{oid}")
    def detail(request: Request, pid: str, section: str, oid: str):
        with session(request, pid) as (db, access):
            from .workflow import detail

            return detail(db, access, section, oid, previews=preview is not None)

    @app.post(PROJECT + "/preview/{mode}/{oid}/ticket")
    def ticket(request: Request, pid: str, mode: str, oid: str, body: hub_preview.Ticket):
        from . import preview_power

        require(
            preview and str(request.base_url).rstrip("/") == preview.control_origin,
            409,
            "disabled",
            "Preview gateway unavailable",
        )
        with session(request, pid) as (db, access):
            # Only remember that a ticket was issued. A retry must never recover a bearer value.
            issued = {}
            waiting = {"issued": False}

            def mint():
                if mode == "fixed" and preview_power.pending(db, access, oid, body.digest):
                    return waiting
                issued.update(hub_preview.issue_ticket(db, access, preview, mode, oid, body))
                return {"issued": True}

            if write(db, request, access.actor_id, body, mint, pending=waiting) == waiting:
                return JSONResponse(
                    {"status": "waking", "retry_after_ms": 1000},
                    status_code=202,
                    headers={"Cache-Control": "no-store", "Retry-After": "1"},
                )
            return require(issued, 409, "replayed", "Request a fresh preview ticket")

    @app.post(PROJECT + "/preview/fixed/{oid}/suspend")
    def suspend(request: Request, pid: str, oid: str, body: hub_preview.Ticket):
        from . import preview_power

        require(preview and str(request.base_url).rstrip("/") == preview.control_origin)
        with session(request, pid, "owner") as (db, access):
            return write(
                db,
                request,
                access.actor_id,
                body,
                lambda: {"id": preview_power.suspend(db, access, oid, body.digest)},
            )

    @app.post(PROJECT + "/preview/fixed/{oid}/comments")
    def comment(request: Request, pid: str, oid: str, body: hub_preview.Feedback):
        with session(request, pid) as (db, access):
            return write(
                db, request, access.actor_id, body, lambda: hub_preview.comment(db, access, oid, body)
            )

    @app.post(PROJECT + "/{section}/{oid}/actions")
    def act(request: Request, pid: str, section: str, oid: str, body: models.Action):
        with session(request, pid, "developer") as (db, access):
            from .workflow import act

            return write(
                db,
                request,
                access.actor_id,
                body,
                lambda: act(db, access, section, oid, body, request.headers["idempotency-key"]),
            )

    web = ROOT / "web/dist"
    if web.is_dir():

        class UI(StaticFiles):
            async def get_response(self, path, scope):
                if path in (".", "index.html"):
                    return HTMLResponse(
                        (web / "index.html").read_text().replace("<html ", '<html data-hub="true" ', 1)
                    )
                return await super().get_response(path, scope)

        app.mount("/", UI(directory=web, html=True), name="ui")
    return app
