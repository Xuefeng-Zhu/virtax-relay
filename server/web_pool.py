"""One private host listener for the bounded BYOC browser trial.

Only a successful browser pulse AND an actual SDK observation may renew a
lease. The scheduler itself never fabricates a browser heartbeat.
"""

import re
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from scripts.byoc_native import OWNER, Trial, inventory

from . import compute
from .controller import Conflict
from .db import snapshot
from .jobs import Action
from .native_pool import NativePool
from .workload import same_state

OBSERVE_SECONDS = 12
PULSE_GRACE = 8


def since(db, pool):
    return db.execute(
        "SELECT extract(epoch FROM clock_timestamp()-%s)::float AS seconds",
        (pool["last_seen"],),
    ).fetchone()["seconds"]


class BrowserPool(NativePool):
    actions = frozenset({"pause", "resume", "select", "cancel"})

    def __init__(self, adapter, node, installation):
        super().__init__(adapter, node, installation)
        self.trail = []
        self.hold_until = 0

    def record(self, kind, **data):
        self.trail.append(dict(kind=kind, ns=time.monotonic_ns(), **data))

    def pulse(self, db):
        super().refresh(db)

    def refresh(self, database):
        # Fleet.tick normally calls this method to refresh a host-side session.
        # Here a timer on the host is deliberately NOT a liveness source.
        self.database = database

    def can_dispatch(self, db):
        rows = compute.pool_rows(db, OWNER.tenant)
        if not rows or rows[0]["status"] in ("disconnected", "unlinked"):
            return False
        pool = rows[0]
        age = since(db, pool)
        if age >= PULSE_GRACE or pool["status"] == "stale":
            kind = "stale" if pool["status"] == "stale" else "silent"
            if self.run_id and not any(
                e["kind"] == kind and e["generation"] == pool["generation"] for e in self.trail
            ):
                count = db.execute(
                    "SELECT count(*) AS n FROM fleet_events WHERE run_id=%s AND kind='dispatch'",
                    (self.run_id,),
                ).fetchone()["n"]
                self.record(
                    kind,
                    age_s=age,
                    dispatches=count,
                    generation=pool["generation"],
                    last_seen=pool["last_seen"],
                    status=pool["status"],
                    permitted=False,
                )
            return False
        return time.monotonic() >= self.hold_until and super().can_dispatch(db)


class WebTrial(Trial):
    def __init__(self, database, link, directory):
        super().__init__(database, link)
        self.directory = directory
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.saved = {}
        self.failed = False
        if self.rid or any(inventory(link.adapter.client).values()):
            raise Conflict("Use a fresh dedicated installation and private trial directory")
        self.catalog = link.observe()

    def emit(self):
        import json

        report = dict(
            session=self.process, pid=self.pid, catalog=self.catalog, trail=self.link.trail, **self.saved
        )
        if self.rid:
            report.update(run=self.read(), events=self.history(), pool=self.pool())
        temp = self.directory / "web.tmp"
        temp.write_text(json.dumps(report, default=str, indent=2) + "\n")
        temp.replace(self.directory / "web.json")

    def inspect(self):
        state = self.read()
        resources = {r["id"]: r for r in state["resources"]}
        for branch in state["branches"]:
            obj = resources[branch["machine_id"]]
            if obj["destroyed"]:
                continue
            args = dict(
                run_id=self.rid,
                machine_id=obj["id"],
                disk_id=obj["disk_id"],
                owner_op_id=obj["operation_id"],
            )
            machine = self.link.adapter._machine(args)
            if branch["phase"] == "hibernated" and machine.phase == "hibernated" and not machine.on:
                continue
            result = self.link.adapter.apply("inspect", "verify-" + self.process, args, recover=False)
            if result["worker_id"] != self.link.node or not same_state(result["state"], branch["state"]):
                raise Conflict("Guest no longer matches the ledger")
            if branch["name"] == "main" and "witness" not in self.saved:
                self.saved["witness"] = dict(result, machine_id=obj["id"])

    def configure(self, key, body):
        if body.pool_id != "linux" or (body.action == "link" and body.nodes != [self.link.node]):
            raise Conflict("Select the authorized worker")
        with self.lock:
            with self.db.connect() as db:
                pools = compute.pool_rows(db, OWNER.tenant)
                prior = db.execute(
                    "SELECT 1 FROM cloud_requests WHERE tenant='atlas' AND key=%s", (key,)
                ).fetchone()
                if prior:
                    return compute.configure(self.db, OWNER, key, body, inventory=self.link.inventory)
                if body.generation != (pools[0]["generation"] if pools else 0):
                    raise Conflict("Refresh the pool generation")
                age = since(db, pools[0]) if pools else 0
            if body.action == "reconnect" and self.rid:
                if pools[0]["status"] not in ("stale", "disconnected"):
                    raise Conflict("The grant is still current")
                self.link.observe()
                self.inspect()
            pool = self.link.configure(self.db, OWNER, key, body.action, body.generation)
            kind = {
                "link": "linked",
                "reconnect": "reconnected",
                "disconnect": "disconnected",
                "unlink": "unlinked",
            }[body.action]
            count = sum(e["kind"] == "dispatch" for e in self.history()) if self.rid else 0
            self.link.record(kind, generation=pool["generation"], age_s=age, dispatches=count)
            if body.action == "unlink":
                self.saved["inventory"] = inventory(self.link.adapter.client)
            self.emit()
            with self.db.connect() as db:
                return compute.workspace(db, OWNER, inventory=self.link.inventory)

    def submit(self, key, body, rid=None):
        with self.lock:
            if rid is None and (body.title != "Duration parser" or body.deadline_seconds != 600):
                raise Conflict("Only the fixed synthetic task is enabled")
            response = self.fleet.post(OWNER, key, body, rid)
            if not self.rid:
                self.rid = response["id"]
                self.link.record("queued", run_id=self.rid)
            self.emit()
            return response

    def step(self):
        with self.lock:
            if not self.rid or "cancelled" in self.saved:
                return
            before = len(self.link.trail)
            if not self.fleet.tick():
                if len(self.link.trail) != before:
                    self.emit()
                return
            state = self.read()
            status = self.state()["status"]
            if state["branches"] and "first" not in self.saved:
                # An explicit observation interval gives the operator time to see
                # the live VM. It expires independently of the browser lease.
                self.link.hold_until = time.monotonic() + OBSERVE_SECONDS
                self.saved["first"] = state
                self.link.record(
                    "running",
                    machine_id=state["branches"][0]["machine_id"],
                    observation_seconds=OBSERVE_SECONDS,
                )
            if status == "review" and state["selected"] and "selected" not in self.saved:
                self.saved["selected"] = state
                self.link.record("selected", sha256=state["selected"]["sha256"])
            elif status == "review" and "reviewed" not in self.saved:
                self.saved["reviewed"] = state
                self.link.record("review")
            if status == "cancelled":
                self.saved["cancelled"] = True
                self.link.record("cancelled")
            self.emit()

    def loop(self):
        try:
            while not self.stopped.wait(0.3):
                self.step()
        except Exception as exc:
            self.failed = True
            self.link.record("blocked", error=type(exc).__name__)
            self.emit()


def application(trial, *, background=True):
    @asynccontextmanager
    async def lifespan(app):
        thread = threading.Thread(target=trial.loop, daemon=True)
        if background:
            thread.start()
        try:
            yield
        finally:
            trial.stopped.set()
            if background:
                thread.join(25)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def gate(request: Request, call_next):
        h = request.headers
        if (
            h.getlist("x-relay-profile") != ["atlas-owner"]
            or h.getlist("host") != ["127.0.0.1"]
            or request.url.query
            or "authorization" in h
            or "cookie" in h
        ):
            return JSONResponse({"detail": "Outside this installation"}, status_code=403)
        if request.method == "POST" and request.url.path != "/api/link/pulse":
            keys = h.getlist("idempotency-key")
            if len(keys) != 1 or not re.fullmatch(r"relay\.ui1:atlas:owner:[a-f0-9-]{36}", keys[0]):
                return JSONResponse({"detail": "A browser operation key is required"}, status_code=400)
        if trial.failed:
            return JSONResponse(
                {"detail": "Native scheduling stopped. Inspect the host ledger."}, status_code=503
            )
        return await call_next(request)

    @app.exception_handler(Conflict)
    def rejected(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.post("/api/link/pulse")
    def pulse(body: dict):
        if body:
            raise HTTPException(400, "No parameters")
        # An SDK mutation can briefly hold this lock. A pulse queued behind
        # it must not renew a grant after the browser's request timed out.
        if not trial.lock.acquire(timeout=2):
            raise HTTPException(409, "Browser heartbeat expired while waiting")
        try:
            trial.link.pulse(trial.db)
        finally:
            trial.lock.release()
        return {"ok": True}

    @app.get("/api/workspace")
    def workspace():
        with trial.db.connect() as db:
            return compute.workspace(db, OWNER, inventory=trial.link.inventory)

    @app.post("/api/workspace/compute")
    def configure(body: compute.PoolChange, request: Request):
        return trial.configure(request.headers["idempotency-key"], body)

    @app.get("/api/jobs")
    def jobs():
        with trial.db.connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            return trial.fleet.listing(db, OWNER)

    @app.get("/api/jobs/{rid}")
    def detail(rid: str):
        with trial.db.connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            job = trial.fleet.listing(db, OWNER, rid)
            run = db.execute(
                "SELECT * FROM runs WHERE id=%s AND provider='virtax' AND tenant='atlas'", (rid,)
            ).fetchone()
            if not run:
                raise HTTPException(404, "Unknown job")
            state = snapshot(db, run)
            state["single_server"] = True
            events = db.execute(
                "SELECT kind,detail,at FROM fleet_events WHERE run_id=%s ORDER BY seq", (rid,)
            ).fetchall()
            return dict(job=job, run=state, events=events)

    @app.post("/api/jobs", status_code=202)
    def queue(body: compute.CloudManifest, request: Request):
        return trial.submit(request.headers["idempotency-key"], body)

    @app.post("/api/jobs/{rid}/actions", status_code=202)
    def control(rid: str, body: Action, request: Request):
        return trial.submit(request.headers["idempotency-key"], body, rid)

    @app.get("/api/runs/{rid}/artifact")
    def artifact(rid: str):
        with trial.db.connect() as db:
            trial.fleet.listing(db, OWNER, rid)
            item = db.execute("SELECT source FROM artifacts WHERE run_id=%s", (rid,)).fetchone()
            if not item:
                raise HTTPException(404, "Select an artifact first")
            return Response(
                item["source"],
                media_type="text/plain",
                headers={"Content-Disposition": 'attachment; filename="duration.py"'},
            )

    return app
