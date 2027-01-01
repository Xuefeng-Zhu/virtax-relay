"""Local Q04 journey. Run python -m scripts.hub_ui_q04 after building web/dist."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from psycopg.types.json import Jsonb

from scripts.hub_ui_baseline import ROOT
from scripts.hub_ui_preview import preview_lab
from scripts.hub_ui_worker import ReceiptFixture, SyntheticRoute, point
from server.db import DB, uid
from server.hub import catalog, monitor, operations
from server.hub.identity import digest, grant, issue
from server.hub.lifecycle import enable, save_revision
from server.hub.models import Project, Service, Task
from server.hub.worker import Worker
from server.hub_build import northwind_services, revision
from server.local import postgres

DRIVER = ROOT / "scripts/browser-hub-q04.cjs"
STEPS = (
    "fork",
    "agent3",
    "qa3",
    "preview3",
    "incident",
    "settle",
    "repair-fork",
    "repair-agent",
    "repair-qa",
    "repair-preview",
    "repair-deliver",
    "repair-check",
    "release",
    "deploy",
    "verify",
)


class OfflineResponse:
    """Same isolated in-memory evidence pattern as tests/test_hub_monitor.py."""

    project = staticmethod(monitor.project)

    def __init__(self, lab, node):
        self.lab, self.node = lab, node

    def apply(self, op, guard):
        guard()
        info = op["intent"]
        common = dict(
            operation_id=op["id"],
            digest=op["digest"],
            generation=op["generation"],
            external_id=uid("synthetic"),
        )
        if op["kind"] == "capture":
            with self.lab.database.connect() as db, db.transaction():
                snap = point(db, self.lab.pid, self.lab.eid)
            return dict(common, point_id=snap)
        if op["kind"] == "recover":
            return dict(
                common,
                recovery="succeeded",
                revision_id=self.lab.current,
                writer_generation=op["generation"],
                host_id="synthetic-production",
            )
        if op["kind"] == "investigate":
            src = dict(
                point_id=info["point_id"],
                protected=True,
                verified=True,
                ready=True,
                memory="ram",
                disks=dict(boot="boot", postgres="pg", redis="cache"),
                revision=self.lab.current,
                postgres={"1105": "shipped"},
                redis={"1105": "pending"},
                pending=["1105"],
                connections=[],
                clock_ms=1000,
                ttl_ms={"a": 25},
            )
            copy = dict(
                src,
                isolated=True,
                egress_denied=True,
                diagnostics=True,
                source_readonly=True,
                production_credentials_blocked=True,
                blocked_connections=[],
                machine_id=uid("vm"),
                clock_ms=1200,
                ttl_ms={},
            )
            return monitor.investigation_receipt(op, src, copy, self.node)
        raise ValueError("Unsupported offline operation")


class Journey(ReceiptFixture):
    """One disposable project. Only local adapters can run these operations."""

    def setup(self, workspace):
        with self.database.connect() as db, db.transaction():
            self.pid = pid = catalog.create_project(
                db, {"id": self.actor}, Project(name="Northwind Orders", workspace_id=workspace)
            )["id"]
            self.access = access = grant(db, self.actor, pid, "owner")
            self.seed(db, pid, 42)
            for feature in ("investigation", "recovery", "compensation", "release"):
                enable(db, access, feature, True, "local Q04 fixture")
            self.images = {k: "sha256:" + digest(["sample", k]) for k in ("web", "worker", "api")}
            specs = northwind_services(self.images, 42)
            ids = {}
            for name in specs:
                if name in ("api", "web"):
                    spec = dict(
                        kind="app", source=dict(type="github", repo="northwind/" + name), config={}
                    )
                elif name in ("cron", "worker"):
                    spec = dict(
                        kind="app",
                        source=dict(
                            type="image", image="registry.invalid/" + name + "@" + specs[name]["image"]
                        ),
                        config={},
                    )
                else:
                    spec = dict(
                        kind="postgres" if name == "pg" else "redis",
                        source=dict(type="managed", mode="strict" if name == "pg" else "persistent"),
                    )
                ids[name] = catalog.create_service(db, access, Service(name=name, **spec))["id"]
            self.sid = ids["api"]
            env = catalog.environment(db, pid)
            self.eid = eid = env["id"]
            initial = revision(specs)
            self.current = save_revision(db, pid, initial)
            observed = {"host": "synthetic-production"}
            for name, sid in ids.items():
                observed[sid] = dict(
                    status="ready",
                    health="healthy",
                    version=42,
                    dependencies=[
                        dict(service_id=ids[d], kind="declared") for d in specs[name]["depends_on"]
                    ],
                )
            db.execute(
                "UPDATE hub_environment SET revision_id=%s,observed=%s,status='ready' WHERE id=%s",
                (self.current, Jsonb(observed), eid),
            )
            db.execute("UPDATE hub_project SET monitoring=true WHERE id=%s", (pid,))
            self.route = SyntheticRoute((pid, eid, env["generation"]), initial)
            catalog.create_task(
                db,
                access,
                Task(
                    name="Verify shipment receipts",
                    service_id=self.sid,
                    description="Replay order 1105 and check for duplicate dispatch.",
                ),
            )
        return pid

    def apply(self, op, guard):
        result = super().apply(op, guard)
        if op["kind"] == "agent":
            manifest = result["manifest"]
            manifest["services"] = ["api"]
            manifest["diff"] = (
                "+ if dispatched(order.id):\n+     return existing_receipt(order.id)"
                if self.repair
                else "+ def test_dispatch_once():\n+     replay(order=1105, attempts=2)\n+     assert receipt_count(1105) == 1"
            )
            manifest["tests"] = ["Order 1105 replay", "PostgreSQL and Redis state", "Worker dispatch"]
        if op["kind"] == "fork":
            result["plan"] = (
                "Guard dispatch against retries. Check the original order and the backlog."
                if self.repair
                else "Replay order 1105 twice. Check for one shipment receipt."
            )
        return result

    def incident(self):
        now = int(time.time())
        node = dict(
            id="n1",
            pool="development",
            isolated=True,
            healthy=True,
            production=False,
            host="synthetic-development",
            valid_until=now + 600,
            free=1,
        )
        driver = OfflineResponse(self, node)
        worker = Worker(self.database, "q04", {k: driver for k in ("capture", "recover", "investigate")})
        orders = [f"lab-order-{i}" for i in range(1105, 1121)]
        with self.database.connect() as db, db.transaction():
            for item in orders:
                iid = operations.observe(
                    db,
                    self.pid,
                    dict(
                        kind="order_probe",
                        project_id=self.pid,
                        environment_id=self.eid,
                        service_id=self.sid,
                        deployment_id=self.current,
                        id=item,
                        object_id=item,
                        expected=True,
                        observed=False,
                        due_at=now - 10,
                        at=now,
                    ),
                )
            capture = monitor.captures(db, self.access, now=now)["operation_id"]
        captured = worker.tick(capture)
        assert captured["status"] == "completed"
        with self.database.connect() as db, db.transaction():
            jobs = monitor.respond(db, self.access, iid, now=now, nodes=[node])
        for key in ("recover", "investigate"):
            response = worker.tick(jobs[key])
            assert response["status"] == "completed"
        with self.database.connect() as db, db.transaction():
            investigation = db.execute(
                "SELECT point_id, diagnostics FROM hub_investigation WHERE incident_id=%s", (iid,)
            ).fetchone()
            assert investigation["point_id"] == captured["receipt"]["point_id"]
            assert investigation["diagnostics"]["investigable"]
            repair = operations.repair(
                db,
                self.access,
                iid,
                dict(
                    version=self.current,
                    authorized_repo="northwind/api",
                    reproduced=True,
                    budget=1,
                    sanitized_case=digest(orders),
                ),
            )
            assert repair
            operations.scope_compensation(db, self.pid, iid, "reconcile_order", orders)
        return dict(
            incident=iid,
            repair=repair,
            point_id=investigation["point_id"],
            simulated=["orders", "snapshot", "recovery", "investigation"],
        )

    def release(self):
        with self.database.connect() as db, db.transaction():
            (candidate,) = db.execute("""SELECT c.manifest FROM hub_candidate c
                JOIN hub_task t ON t.id=c.task_id JOIN hub_incident i ON i.linked_task=t.id
                WHERE t.status='merged' AND c.status='accepted'""").fetchall()
            specs = northwind_services(self.images, 43)
            specs["api"]["image"] = candidate["manifest"]["image"]
            target = save_revision(db, self.pid, revision(specs))
            self.target = target
            return dict(deployment=operations.deployment(db, self.pid, self.sid, self.eid, target))

    def run(self, step):
        if step == "incident":
            return self.incident()
        if step == "release":
            return self.release()
        return super().run(step)


def browser(lab, work, out, config, report):
    """The browser requests each fixture only after the expected UI transition."""
    with subprocess.Popen(["node", DRIVER], stdin=subprocess.PIPE, text=True, cwd=ROOT) as proc:
        try:
            with proc.stdin as stream:
                json.dump({**config, "pid": lab.pid, "work": str(work), "out": str(out)}, stream)
            deadline = time.monotonic() + 180
            while proc.poll() is None:
                if time.monotonic() > deadline:
                    raise TimeoutError("Q04 browser journey timeout")
                done = len(report["steps"])
                if done < len(STEPS):
                    step = STEPS[done]
                    if (work / ("request-" + step)).exists():
                        report["steps"].append(dict(step=step, receipt=lab.run(step)))
                        (work / ("completed-" + step)).touch(exist_ok=False)
                time.sleep(0.05)
            assert proc.returncode == 0 and len(report["steps"]) == len(STEPS)
        finally:
            if proc.poll() is None:
                proc.terminate()


def verify(lab, report):
    with lab.database.connect() as db:
        for name, sql in {
            "approvals": "SELECT kind,status FROM hub_review",
            "incident": "SELECT severity,recovery,status,resolved,compensation_count,compensation_status FROM hub_incident",
            "tasks": "SELECT name,status,pr_status FROM hub_task",
            "rollouts": "SELECT name,status,revision_id FROM hub_deployment",
        }.items():
            report[name] = db.execute(sql).fetchall()
        assert catalog.environment(db, lab.pid)["revision_id"] == lab.target
        assert not db.execute("SELECT 1 FROM hub_production_write").fetchone()
    assert report["incident"] == [
        dict(
            severity="P1",
            recovery="succeeded",
            status="closed",
            resolved=True,
            compensation_count=16,
            compensation_status="completed",
        )
    ]
    assert report["rollouts"] == [dict(name="Deploy api", status="deployed", revision_id=lab.target)]
    assert sorted(r["status"] for r in report["tasks"]) == ["accepted", "merged"]
    assert sorted(r["kind"] for r in report["approvals"]) == [
        "compensation",
        "deployment",
        "task",
        "task",
    ]
    assert all(r["status"] == "approved" for r in report["approvals"])
    assert report["guest_fixture_requests"].count(["fixed", "POST", "/orders"]) == 1


def main():
    if not __debug__:
        raise RuntimeError("Q04 requires Python assertions")
    for key in list(os.environ):
        if key not in {"PATH", "HOME", "TMPDIR", "USER", "LANG", "LC_ALL"}:
            del os.environ[key]
    dist = ROOT / "web/dist"
    if not (dist / "index.html").is_file():
        raise RuntimeError("Build the UI with npm --prefix web run build")
    (ROOT / "output").mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="hub-ui-q04-", dir=ROOT / "output"))
    print(out, flush=True)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True, cwd=ROOT).strip()

    files = [
        Path(__file__).resolve(),
        DRIVER,
        dist / "index.html",
        *sorted((dist / "assets").glob("*.*s")),
        ROOT / "scripts/hub_ui_worker.py",
        ROOT / "scripts/hub_ui_preview.py",
        *sorted((ROOT / "server/hub").glob("*.py")),
    ]
    report = dict(
        scope="Local Q04. Real web, FastAPI and PostgreSQL. Synthetic incident, guest, VM, recovery, agent, QA, PR, routing and compensation. No production verification.",
        started=datetime.now(UTC).isoformat(),
        head=git("rev-parse", "HEAD"),
        changes=git("status", "--short").splitlines(),
        sha256={str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
        runs={},
        blocked_connections=0,
        passed=False,
    )

    def local_only(event, args):
        if event == "socket.connect":
            address = args[1]
            if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1"):
                report["blocked_connections"] += 1
                raise PermissionError("Only loopback connections allowed in Q04")

    sys.addaudithook(local_only)
    try:
        for width, zoom in ((1440, 2), (320, 1), (390, 1), (1440, 1)):
            title = str(width) if zoom == 1 else f"{width}-zoom-{zoom * 100}"
            destination = out / title
            destination.mkdir()
            run = report["runs"][title] = dict(steps=[], passed=False)
            with (
                tempfile.TemporaryDirectory(prefix="relay-q04-", dir="/tmp") as scratch,
                postgres(Path(scratch)) as url,
            ):
                database = DB(url)
                work = Path(scratch)
                with preview_lab(work, database, run) as config:
                    with database.connect() as db, db.transaction():
                        actor, workspace, owner = issue(db, "Reviewer", workspace_name="Q04 Lab")
                    lab = Journey(database, actor)
                    run["project"] = lab.setup(workspace)
                    browser(lab, work, destination, dict(**config, owner=owner, width=width, zoom=zoom), run)
                verify(lab, run)
            assert report["blocked_connections"] == 0
            run["passed"] = True
            print(f"PASS {width}px at {zoom * 100}%", flush=True)
        report["passed"] = True
    finally:
        report["finished"] = datetime.now(UTC).isoformat()
        (out / "run.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
