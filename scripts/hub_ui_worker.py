"""Lab-only worker receipts. No VMs, model calls, outbound traffic or GitHub operations."""

import json
import subprocess
import time
from datetime import UTC, datetime
from unittest.mock import patch

from psycopg.types.json import Jsonb

from scripts.hub_ui_baseline import ROOT
from server.db import uid
from server.hub import development, monitor, operations, retention, sources, sync, workspace
from server.hub.catalog import environment
from server.hub.identity import Problem, digest, grant
from server.hub.jobs import Runner
from server.hub.lifecycle import enable, recommend, retain, save_revision
from server.hub.runtime import Hosting
from server.hub.worker import Worker
from server.hub_build import northwind_services, revision

STEPS = (
    "verify-repository",
    "enable",
    "fork",
    "suspend",
    "base43",
    "sync-conflict",
    "base44",
    "sync-clean",
    "resume",
    "agent1",
    "qa1",
    "agent2",
    "qa2",
    "preview",
    "agent3",
    "qa3",
    "preview3",
    "deliver",
    "check",
    "ops",
    "deploy",
    "settle",
    "unmerged",
    "repair-fork",
    "repair-agent",
    "repair-qa",
    "repair-preview",
    "repair-deliver",
    "repair-check",
    "freeze",
    "archive",
    "restore-development",
    "restore-preview",
    "verify",
    "capture-gaps",
    "capture-recovery",
)
STEER = "验证重复发货"


def point(db, pid, eid, **extra):
    env = environment(db, pid, eid, internal=True)
    key = uid("point")
    manifest = {
        "environment_id": eid,
        "revision_id": env["revision_id"],
        "generation": env["generation"],
        "synthetic_only": True,
        "memory": "fixture-memory",
        "ready": True,
        "production_access": False,
        "disks": {part: "fixture-" + part for part in ("boot", "postgres", "redis")},
        **extra,
    }
    retain(db, pid, eid, key, manifest, datetime.now(UTC))
    return key


class SyntheticSink:
    """A controlled receiver. Lose one acknowledgement after saving its receipt."""

    def __init__(self):
        self.saved = {}
        self.lookups = 0

    def execute(self, action, item, key):
        assert action == "reconcile_order" and item.startswith("lab-order-")
        assert key not in self.saved
        self.saved[key] = {"applied": True, "key": key, "fixture_item": item}
        if len(self.saved) == 8:
            raise TimeoutError("Lost test response")
        return self.saved[key]

    def lookup(self, key):
        self.lookups += 1
        return self.saved.get(key)


class SyntheticRoute:
    """In-memory route for the real controller. No network, containers, TLS or production credentials."""

    def __init__(self, scope, initial):
        self.scope = scope
        self.current = self.target(initial)
        self.prepared = None
        self.switches = []
        self.drained = []

    @staticmethod
    def target(desired):
        return "fixture-only-" + desired["id"]

    def read_route(self):
        return self.current

    def prepare(self, desired):
        self.prepared = self.target(desired)

    def switch(self, expected, new):
        assert self.current == expected and new == self.prepared
        self.switches.append(new)
        self.current = new

    def inspect(self, desired):
        assert self.current == self.target(desired)
        services = {
            name: dict(ready=True, version=digest(spec), image=spec["image"])
            for name, spec in desired["services"].items()
        }
        return dict(ready=True, target=self.current, services=services, tls=True, synthetic_only=True)

    def discard(self, target):
        assert self.current != target
        self.drained.append(target)


class SyncFixture:
    def __init__(self, database):
        self.database = database

    def read(self, op, snap):
        info = op["intent"]
        newer = (
            {"api": b"upstream"} if info["version"] == 43 else {"api": b"base", "worker": b"addition"}
        )
        return {
            info["old_base"]: {"api": b"base"},
            info["prior"]: {"api": b"local"},
            info["new_base"]: newer,
        }[snap]

    def stage(self, op, files, guard):
        guard()
        assert files == {"api": b"local", "worker": b"addition"}
        info = op["intent"]
        tree = workspace.tree_digest(files)
        with self.database.connect() as db, db.transaction():
            snap = point(
                db, op["project_id"], op["environment_id"], tree=tree, base_point=info["new_base"]
            )
        return dict(
            operation_id=op["id"],
            point_id=snap,
            migration_key=op["id"],
            tree=tree,
            isolated=True,
            data_preserved=True,
            migrations_applied_once=True,
            source_point=info["prior"],
            target_point=info["new_base"],
        )


class ArchiveFixture:
    project = staticmethod(retention.project)

    def __init__(self, database):
        self.database = database

    def apply(self, op, guard):
        guard()
        snap = op["intent"].get("point_id")
        if op["kind"] == "archive_freeze":
            with self.database.connect() as db, db.transaction():
                snap = point(db, op["project_id"], op["environment_id"])
        return dict(
            operation_id=op["id"],
            digest=op["digest"],
            generation=op["generation"],
            external_id="controlled-fixture-" + op["id"],
            point_id=snap,
            frozen=op["kind"] == "archive_freeze",
            released=op["kind"] == "archive_release",
            isolated=True,
            ready=True,
            production_access=False,
        )


class ReceiptFixture:
    project = staticmethod(development.project)

    def __init__(self, database, actor):
        self.database = database
        self.actor = actor
        self.runner = Runner(database)

    def verify_repository(self):
        with self.database.connect() as db, db.transaction():
            (web,) = db.execute(
                """SELECT s.id,s.project_id FROM hub_service s JOIN hub_project p ON p.id=s.project_id
                WHERE p.name='Northwind Orders' AND s.name='Web' AND s.source->>'repo'='northwind/web'"""
            ).fetchall()
            access = grant(db, self.actor, web["project_id"], "owner")

        def offline(source, app_jwt, guard):
            assert source == dict(
                project_id=access.project_id,
                service="Web",
                kind="github",
                repo="northwind/web",
                branch="main",
                directory=".",
                installation_id=17,
                repo_id=42,
                generation=1,
            )
            assert app_jwt() == "offline"
            guard()
            return "b" * 40

        with patch("server.hub.app_source.probe", autospec=True, side_effect=offline) as probe:
            result = sources.verify(
                self.database,
                access,
                web["id"],
                installation_id=17,
                repo_id=42,
                app_jwt=lambda: "offline",
            )
            probe.assert_called_once()
        assert (result["state"], result["version"]) == ("pending", 1)
        return dict(step="verify-repository", type="offline GitHub App probe", service_id=web["id"])

    def seed(self, db, pid, version, *, sources=None):
        if version == 42:
            access = grant(db, self.actor, pid, "owner")
            for feature in ("tasks", "previews", "pr"):
                enable(db, access, feature, True, "isolated browser test only")
        revision = save_revision(
            db, pid, {"source": "browser test", "synthetic": True, "version": version}
        )
        eid = uid("env")
        db.execute(
            """INSERT INTO hub_environment(id,project_id,name,kind,status,revision_id)
               VALUES (%s,%s,'Development Base','development_base','ready',%s)""",
            (eid, pid, revision),
        )
        recommend(db, pid, version, point(db, pid, eid, sources=sources or {}))

    def ops(self, db):
        """Real decision records on synthetic, offline-only deployment inputs."""
        services = db.execute(
            "SELECT id,project_id,name FROM hub_service WHERE name IN ('api','API')"
        ).fetchall()
        assert len(services) == 2
        result = {"step": "ops", "type": "synthetic inventory and order observations"}
        for service in services:
            pid, sid = service["project_id"], service["id"]
            access = grant(db, self.actor, pid, "owner")
            release = service["name"] == "api"
            enable(
                db, access, "release" if release else "compensation", True, "isolated browser test only"
            )
            images = {
                name: "sha256:" + c * 64 for name, c in zip(("web", "api", "worker"), "abc", strict=True)
            }
            initial = revision(northwind_services(images, 41))
            current = save_revision(
                db, pid, initial if release else {"source": "controlled fixture", "version": 41}
            )
            env = environment(db, pid)
            eid, gen = env["id"], env["generation"]
            db.execute(
                "UPDATE hub_environment SET revision_id=%s, status='ready' WHERE id=%s",
                (current, eid),
            )
            if release:
                self.route = SyntheticRoute((pid, eid, gen), initial)
                db.execute(
                    "INSERT INTO hub_external_state(project_id,scope,state) VALUES (%s,%s,%s)",
                    (pid, f"hosting/{eid}/{gen}", Jsonb(dict(scope=self.route.scope, revision=initial))),
                )
                target = save_revision(db, pid, revision(northwind_services(images, 42)))
                result["deployment"] = operations.deployment(db, pid, sid, eid, target)
                continue
            orders = [f"lab-order-{i}" for i in range(1105, 1121)]
            for item in orders:
                signal = dict(
                    kind="order_probe",
                    project_id=pid,
                    service_id=sid,
                    environment_id=eid,
                    deployment_id="v42",
                    id=item,
                    object_id=item,
                    expected=True,
                    observed=False,
                    due_at=90,
                    at=100,
                )
                iid = operations.observe(db, pid, signal)
            result["incident"] = iid
            result["repair"] = operations.repair(
                db,
                access,
                iid,
                {
                    "version": "v42",
                    "authorized_repo": "northwind/api",
                    "reproduced": True,
                    "budget": 1,
                    "sanitized_case": digest(orders),
                },
            )
            operations.scope_compensation(db, pid, iid, "reconcile_order", orders)
            assert result["repair"]
        return result

    @staticmethod
    def verification(db, step):
        row = db.execute("SELECT * FROM hub_incident").fetchone()
        pid, iid = row["project_id"], row["id"]
        checks = dict(
            incident_id=iid,
            production_version=row["production_version"],
            original_case=True,
            new_orders=True,
            backlog=True,
        )
        result = dict(step=step, type="synthetic incident checks", rejected=[])
        invalid = (
            {"unmerged": {}}
            if step == "unmerged"
            else {
                "wrong incident": dict(incident_id="other"),
                "wrong production version": dict(production_version="other"),
                "original case failed": dict(original_case=False),
                "new orders failed": dict(new_orders=False),
                "backlog missing": dict(backlog=None),
            }
        )
        for name, change in invalid.items():
            attempt = {k: v for k, v in {**checks, **change}.items() if v is not None}
            try:
                operations.resolve(db, pid, iid, attempt)
            except Problem as problem:
                assert (problem.status, problem.code) == (409, "incomplete")
                result["rejected"].append(name)
            else:
                raise AssertionError("Accepted invalid closure proof " + name)
        now = db.execute("SELECT resolved,version FROM hub_incident").fetchone()
        assert not now["resolved"] and now["version"] == row["version"]
        if step == "verify":
            operations.resolve(db, pid, iid, checks)
            result["accepted"] = checks
        return result

    def archive(self, step):
        driver = ArchiveFixture(self.database)
        controller = Worker(
            self.database,
            "retention-test",
            {key: driver for key in ("archive_freeze", "archive_release", "restore")},
        )
        jobs = []
        with self.database.connect() as db, db.transaction():
            task = db.execute("SELECT * FROM hub_task WHERE status='merged'").fetchone()
            if step == "freeze":
                access = grant(db, self.actor, task["project_id"], "owner")
                jobs = retention.stage(db, access, task["id"])
                assert len(jobs) == 2
                self.remaining = jobs.pop()
            elif step == "archive":
                assert not task["expires_at"]
                jobs = [self.remaining]
            else:
                jobs = [
                    r["id"]
                    for r in db.execute(
                        "SELECT id FROM hub_operation WHERE kind='restore' AND status='queued'"
                    )
                ]
                assert len(jobs) == 1
        records = [controller.tick(oid) for oid in jobs]
        if step == "archive":
            with self.database.connect() as db:
                releases = db.execute(
                    "SELECT id FROM hub_operation WHERE kind='archive_release'"
                ).fetchall()
                assert len(releases) == 2
            records.extend(controller.tick(item["id"]) for item in releases)
        assert all(r["status"] == "completed" for r in records)
        return dict(step=step, type="controlled retention receipts", operations=records)

    def run(self, step):
        if step == "verify-repository":
            return self.verify_repository()
        if step in ("freeze", "archive", "restore-development", "restore-preview"):
            return self.archive(step)
        self.repair = step.startswith("repair-")
        self.step = step.removeprefix("repair-")
        if step == "deploy":
            lease = self.runner.claim("test-hosting", ["deploy"])
            assert lease is not None
            host = Hosting(self.database, lambda scope: self.route, local_lab=True)
            receipt = self.runner.execute(lease, host)
            assert len(self.route.switches) == len(self.route.drained) == 1
            return dict(step=step, type="in-memory route only", receipt=receipt)
        if step == "settle":
            sink = SyntheticSink()
            lease = self.runner.claim("test-compensation", ["compensate"])
            assert lease is not None
            self.runner.execute(lease, operations.Compensation(self.database, sink))
            assert len(sink.saved) == 16 and sink.lookups == 1
            return dict(
                step=step, type="synthetic receiver", writes=len(sink.saved), lookups=sink.lookups
            )
        with self.database.connect() as db, db.transaction():
            if step == "ops":
                return self.ops(db)
            if step in ("unmerged", "verify"):
                return self.verification(db, step)
            if step in ("capture-gaps", "capture-recovery"):
                (incident,) = db.execute(
                    "SELECT project_id FROM hub_incident WHERE status='closed'"
                ).fetchall()
                owner = grant(db, self.actor, incident["project_id"], "owner")
                if step == "capture-recovery":
                    env = environment(db, owner.project_id)
                    now = int(time.time())
                    for at, latency in [(now - 1, 500), (now, 25)]:
                        health = dict(
                            environment_id=env["id"],
                            generation=env["generation"],
                            observed_at=at,
                            available_bytes=400,
                            reserve_bytes=100,
                            capture_bound_bytes=100,
                            segment_available=True,
                            baseline_p99_ms=25,
                            current_p99_ms=latency,
                            timeout_delta_pp=0,
                        )
                        result = monitor.captures(db, owner, health=health, now=at)
                        assert result["capture"] is None
                    assert result["pause_reason"] == "latency_recovery"
                    return dict(step=step, type="synthetic latency recovery", observed_at=now)
                enable(db, owner, "investigation", True, "isolated snapshot monitor only")
                enable(db, owner, "rolling_snapshots", True, "isolated cadence simulation")
                now = int(time.time())
                start = now // 10 * 10 - 30
                monitor.captures(db, owner, health={}, now=start)
                result = monitor.captures(db, owner, health={}, now=now)
                assert result["capture_mode"] == "pause" and result["capture"] is None
                assert result["gaps"] == [start, start + 10, start + 20]
                return dict(step=step, type="monitor without telemetry", observed_at=now, start=start)
            rows = db.execute(
                "SELECT * FROM hub_task WHERE id IN (SELECT linked_task FROM hub_incident)"
                if self.repair
                else "SELECT * FROM hub_task"
            ).fetchall()
            assert len(rows) == 1
            task = rows[0]
            if step in ("enable", "base43", "base44"):
                self.seed(db, task["project_id"], {"enable": 42, "base43": 43, "base44": 44}[step])
                return {"step": step, "type": "synthetic Development Base"}
        if step.startswith("sync-"):
            lease = self.runner.claim("browser-test", ["sync"], task["run_id"])
            assert lease
            receipt = self.runner.execute(lease, sync.Sync(SyncFixture(self.database)))
            assert receipt["conflicts"] == (1 if step == "sync-conflict" else 0)
            return {"step": step, "type": "in-memory workspace merge", "receipt": receipt}
        kind = "deliver" if self.step == "check" else self.step.rstrip("123")
        lease = self.runner.claim("browser-test", [kind], task["run_id"])
        assert lease is not None, "Missing operation " + step
        receipt = self.runner.execute(lease, self)
        return {"step": step, "type": "controlled worker receipt", "receipt": receipt}

    def apply(self, op, guard):
        intent = op["intent"]
        guard()
        result = dict(
            operation_id=op["id"],
            generation=op["generation"],
            digest=op["digest"],
            external_id="controlled-fixture-" + op["id"],
        )
        if op["kind"] == "suspend":
            with self.database.connect() as db, db.transaction():
                result.update(point_id=point(db, op["project_id"], op["environment_id"]), released=True)
        if op["kind"] in ("fork", "qa", "preview", "resume"):
            result.update(
                ready=True, isolated=True, production_access=False, point_id=intent["point_id"]
            )
        if self.step == "fork":
            with self.database.connect() as db, db.transaction():
                before = point(db, op["project_id"], op["environment_id"])
            result.update(
                before_point=before,
                plan="Check duplicate dispatch in the test fixture.",
                exploration=["Synthetic order 1105"],
                writes=0,
                live_preview="https://preview.invalid/live",
            )
        if op["kind"] == "agent":
            with self.database.connect() as db, db.transaction():
                instructions = development.step(
                    db, op, "test-step", can_apply=lambda text: text == STEER
                )
            assert instructions == ([STEER] if self.step == "agent1" else [])
            files = {"check.py": digest(self.step)}
            result["manifest"] = {
                "repo": "northwind/api",
                "branch": "main",
                "files": files,
                "tree_sha256": digest(files),
                "image": "sha256:" + digest(files),
                "base_sha": "a" * 40,
                "diff": "+ " + self.step,
                "tests": ["Synthetic order replay " + self.step],
                "services": ["API"],
                "migrations": [],
            }
        if op["kind"] == "qa":
            result["report"] = {
                "digest": intent["digest"],
                "source_point": intent["point_id"],
                "original_reproduced": True,
                "postgres": True,
                "redis": True,
                "worker": self.step != "qa1",
                "page": True,
                "migration": True,
                "tests": True,
            }
        if op["kind"] == "preview":
            version = "repair" if self.repair else ("v3" if self.step == "preview3" else "v2")
            url = "https://preview.invalid/" + version
            result.update(digest_candidate=intent["digest"], members_only=True, url=url)
        if op["kind"] == "deliver":
            assert intent["action"] == ("open_pr" if self.step == "deliver" else "check_pr")
            url = "https://pr.invalid/fixture/" + ("2" if self.repair else "1")
            state = "open" if self.step == "deliver" else ("merged" if self.repair else "closed")
            result.update(candidate_id=intent["candidate_id"], url=url, state=state)
            if state == "open":
                result.update(
                    pr=dict(
                        state=state,
                        url=url,
                        base_sha="a" * 40,
                        head_sha="b" * 40,
                        merge_tree="c" * 40,
                        conflict=False,
                    ),
                    integration=dict(
                        status="passed", target=digest(self.step), required_check_verified=False
                    ),
                )
            if state == "merged":
                result.update(pr=dict(base_sha="b" * 40, merge_sha="b" * 40))
        return result


def run_browser(database, actor, work, out, browser):
    """Private file signals let the real UI inspect intermediate queue states."""
    worker = ReceiptFixture(database, actor)
    records = []
    with subprocess.Popen(
        ["node", "scripts/browser-hub-integration.cjs"], stdin=subprocess.PIPE, text=True, cwd=ROOT
    ) as proc:
        proc.stdin.write(json.dumps({**browser, "work": str(work), "out": str(out)}))
        proc.stdin.close()
        try:
            deadline = time.monotonic() + 180
            while proc.poll() is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Browser integration did not finish")
                if len(records) < len(STEPS):
                    step = STEPS[len(records)]
                    if (work / ("request-" + step)).exists():
                        records.append(worker.run(step))
                        (out / "worker-fixtures.json").write_text(json.dumps(records, indent=2) + "\n")
                        (work / ("completed-" + step)).touch(exist_ok=False)
                time.sleep(0.04)
            if proc.returncode == 0:
                assert len(records) == len(STEPS)
            return proc.returncode
        finally:
            if proc.poll() is None:
                proc.terminate()
