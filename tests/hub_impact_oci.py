"""Optional local O03 continuation of the merge experiment. VM receipts are test doubles."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from queue import Queue
from threading import Event
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb
from test_hub_monitor import Probe
from test_hub_workflow import Driver, action, prepare

from scripts.hub_host_docker import wait
from scripts.hub_order_impact import OrderCompensation, OrderImpact
from scripts.hub_order_monitor import OrderMonitor
from scripts.hub_orders import ORDERS
from scripts.hub_recovery import FORMATS
from scripts.hub_repair_lab import check_receipts
from server.hub import impact, lifecycle, monitor, operations, repair, reproduction, sources
from server.hub.app_recovery import RUNTIME_FAILURES
from server.hub.identity import Problem, digest, grant
from server.hub.jobs import Runner
from server.hub.orchestrator import Controller
from server.hub.response import Recovery
from server.hub.runtime import _manifest
from server.hub.worker import Worker
from server.hub_host import Unhealthy

PLAN = "Reproduce the express order mismatch and restore Worker v17 compatibility"
# Fixed synthetic inputs. No identifiers, bodies or credentials from the investigation.
REPLAY = [{"id": i, "shipping": "express"} for i in range(7101, 7117)] + [
    {"id": 7117, "shipping": "standard"}
]


def regression_case(orders):
    return digest(dict(api=42, worker=17, orders=orders, submissions=2))


class Inventory(Probe):
    """Only the VM inventory is controlled. Use the capture worker's actual clock."""

    def apply(self, op, guard):
        assert op["kind"] in ("capture", "investigate")
        if op["kind"] == "capture":
            with self.h.database.connect() as db:
                self.now = db.execute("SELECT clock_timestamp() AS at").fetchone()["at"].timestamp()
        return super().apply(op, guard)


class Incident:
    def __init__(self, h, host, rid, runs, replay, *, journey=None):
        self.h = h
        self.replay = replay
        self.journey = journey
        self.host = host
        self.rid = rid
        self.runs = runs
        self.reader = OrderImpact(host)
        self.collector = OrderMonitor(h.database, h.owner, h.sid, host)
        self.ids = [str(o["id"]) for o in ORDERS]

    @contextmanager
    def watching(self):
        """Collect continuously, independent of the two bursts of fixture traffic."""
        updates = Queue()
        stop = Event()
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="order-monitor") as pool:
            job = pool.submit(self.collector.watch, stop, on_change=updates.put)
            job.add_done_callback(lambda _: updates.put(None))
            try:
                yield updates
            finally:
                stop.set()
                job.result(timeout=75)

    def expect_discovery(self, updates, expected):
        host = self.host
        try:
            wait(lambda: host._exec("redis", "redis-cli", "LLEN", "dead") == str(len(expected)))
        except Unhealthy as exc:
            states = host._sql("SELECT state,count(*) FROM orders GROUP BY state ORDER BY state")
            counts = {k: host._exec("redis", "redis-cli", "LLEN", k) for k in ("dispatch", "dead")}
            services = host.docker(
                "ps", "-a", "--filter", "label=" + host.label, "--format", "{{.Names}} {{.Status}}"
            )
            raise AssertionError(f"Orders failed to settle: {states}, {counts}, {services}") from exc
        self.dead = host._exec("redis", "redis-cli", "--json", "LRANGE", "dead", "0", "-1")
        failed = {str(i): state for i, state in host.tls()["orders"] if state == "incompatible"}
        # The collector never receives fixture IDs or counts. It may observe the first burst
        # in multiple batches before all the orders have settled.
        sample = updates.get(timeout=75)
        while sample and len(sample["items"]) < len(expected):
            assert set(sample["items"]) < set(expected)
            prior = sample
            sample = updates.get(timeout=75)
            assert sample and sample["incident"] == prior["incident"]
            assert set(prior["items"]) < set(sample["items"])
            sample["added"] += prior["added"]
        assert sample and sample["items"] == sorted(failed) == expected
        assert sample["revision"] == self.rid and sample["generation"] == host.scope[2]
        return sample, failed

    def trace(self):
        return self.host._exec("observer", "cat", "/tmp/receipts.jsonl")

    def check_tools(self, controller, fingerprint, trace):
        read = controller.investigation(self.iid, fingerprint)
        assert read("queue") == {"pending": 15, "disagreements": 15}
        assert read("order", order_id=1105) == {"postgres": "incompatible", "redis": "pending"}
        decisions = {}
        for phase in ("before", "waiting", "after"):
            for origin in ("inherited", "new", "retry", "cron"):
                outcomes = []
                for order_id, fmt in ((1105, 2), (1121, 1)):
                    outcome = read(
                        "replay",
                        request=dict(operation="ship", order_id=order_id, format=fmt),
                        phase=phase,
                        origin=origin,
                        allow_mock=True,
                    )
                    outcomes.append(outcome.get("reason", outcome["mode"]))
                expected = ["mock" if phase == "before" else "unmatched", "ambiguous"]
                assert outcomes == (["isolation"] * 2 if origin == "inherited" else expected)
                decisions[f"{phase}/{origin}"] = outcomes
        assert self.trace() == trace
        return decisions

    def rollback(self, op):
        """Only a previously deployed and approved API can be a rollback target."""
        h = self.h
        assert op["intent"]["incident_id"] == self.iid and op["intent"]["revision_id"] == self.rid
        assert (op["project_id"], op["environment_id"], op["generation"]) == self.host.scope
        with h.database.connect() as db:
            previous = db.execute(
                """SELECT p.revision_id FROM hub_deployment d JOIN hub_deployment p
                   ON p.project_id=d.project_id AND p.environment_id=d.environment_id
                   AND p.revision_id=d.from_version AND p.updated_at<d.updated_at
                   WHERE d.project_id=%s AND d.environment_id=%s AND d.revision_id=%s
                   AND d.status='deployed' AND p.status='deployed'
                   AND d.approval <> 'null'::jsonb AND p.approval <> 'null'::jsonb
                   ORDER BY d.updated_at DESC LIMIT 1""",
                (h.pid, h.eid, self.rid),
            ).fetchone()
            if not previous:
                return {}
            current = _manifest(db, h.pid, self.rid)
            target = _manifest(db, h.pid, previous["revision_id"])
        old, new = current["services"], target["services"]
        if {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)} != {"api"}:
            return {}
        try:
            if self.host.recovery_formats(current, target) != FORMATS:
                return {}
        except RUNTIME_FAILURES:
            return {}
        return dict(action="rollback", revision_id=previous["revision_id"], formats=FORMATS)

    def controller(self, inventory=None):
        h = self.h

        def health(pid):
            assert pid == h.pid
            with h.database.connect() as db:
                return dict(
                    environment_id=h.eid,
                    generation=self.host.scope[2],
                    observed_at=monitor._seconds(db),
                    segment_available=True,
                    available_bytes=12 << 30,
                    reserve_bytes=1 << 30,
                    capture_bound_bytes=4 << 30,
                )

        drivers = {}
        if inventory:
            drivers = dict(
                capture=inventory,
                investigate=inventory,
                recover=Recovery(
                    h.database, None, self.rollback, application_runtime=lambda _: self.host
                ),
            )
        return Controller(
            h.database,
            h.owner,
            h.pid,
            drivers,
            worker_id="local-orders",
            telemetry=SimpleNamespace(
                signals=lambda _: (),
                nodes=lambda _: [inventory.node] if inventory else [],
                overloaded=lambda _: False,
            ),
            health_reader=health,
            impact_reader=self.reader,
        )

    def await_impact(self, controller, ids, *, response=False):
        """Wait for the real controller cadence, including a fresh assessment after cutover."""
        h = self.h
        fingerprint = digest([self.iid, "reconcile_order", ids]) if ids else None

        def ready():
            controller.tick()
            assert controller.wait_idle(timeout=75) and not controller.errors, list(controller.errors)
            with h.database.connect() as db:
                row = db.execute(
                    """SELECT i.* FROM hub_incident i JOIN hub_impact a ON a.incident_id=i.id
                    WHERE i.project_id=%s AND i.id=%s AND a.verified""",
                    (h.pid, self.iid),
                ).fetchone()
                if not row or not impact.current(db, row, closing=not ids, fingerprint=fingerprint):
                    return False
                if not response:
                    return True
                jobs = db.execute(
                    """SELECT id,kind,status,receipt FROM hub_operation WHERE project_id=%s
                    AND intent->>'incident_id'=%s AND kind IN ('capture','recover','investigate')""",
                    (h.pid, self.iid),
                ).fetchall()
                assert len(jobs) <= 3 and all(j["status"] in ("queued", "completed") for j in jobs)
                complete = {j["kind"]: j for j in jobs if j["status"] == "completed"}
                return complete if len(complete) == 3 else False

        return wait(ready, timeout=90)

    def review(self):
        (review,) = [r for r in self.h.get("")["reviews"] if r["kind"] == "compensation"]
        assert review["target_id"] == self.iid
        return review["id"]

    def reproduce(self, access, evidence, case):
        """Run the real release artifact once under a Hub reproduction lease."""
        h = self.h
        with h.database.connect() as db, db.transaction():
            args = access, self.iid, h.sid, evidence, case
            oid = reproduction.queue(db, *args)
            assert reproduction.queue(db, *args) == oid

        def apply(op, guard):
            guard()
            info = op["intent"]
            assert op["id"] == oid and op["service_id"] == h.sid
            assert info["digest"] == case and info["base_version"] == 42
            assert info["incident_id"] == self.iid and info["evidence_digest"] == evidence
            with h.database.connect() as db, db.transaction():
                point = lifecycle.point(db, h.pid, info["point_id"])
                release = _manifest(db, h.pid, self.rid)
            assert point["manifest"]["synthetic_only"] is True
            assert point["manifest"]["production_access"] is False
            assert len({op["environment_id"], point["environment_id"], h.eid}) == 3
            assert self.host.read_route() == self.host.target(release)
            image = release["services"]["api"]["image"]
            assert image == self.host.images["api"]
            if self.journey:
                self.journey.check_reproduction(op, point, self.rid)
            else:
                assert point["id"] == self.fixture_point
            self.repo = sources.Registry(h.database)(op)["source"]["repo"]
            checks = self.replay(guard)
            guard()
            if self.journey:
                self.journey.check_reproduction(op, point, self.rid)
            assert checks["image"] == image and checks["inputs"] == digest(REPLAY)
            assert checks["case"] == case
            assert checks["orders"] == 17 and checks["submissions"] == 34
            assert checks["rejected"] == 16 and checks["shipped"] == 1 and checks["receipts"] == 2
            cid = self.host.inventory()[self.host.read_route()]
            assert checks["container"] != cid
            assert self.host.docker("inspect", "-f", "{{.Image}}", cid) == checks["docker_id"]
            return dict(
                operation_id=oid,
                digest=op["digest"],
                generation=op["generation"],
                external_id=checks["container"],
                point_id=point["id"],
                isolated=True,
                production_access=False,
                ready=True,
                report=dict(
                    source_point=point["id"],
                    digest=case,
                    original_reproduced=True,
                    observed=digest(checks),
                ),
            )

        runner = Runner(h.database)
        lease = runner.claim("local-reproduction", ["reproduce"], oid)
        assert lease
        receipt = runner.execute(lease, SimpleNamespace(apply=apply, project=reproduction.project))
        assert runner.claim("local-reproduction", ["reproduce"], oid) is None
        observed = receipt["report"]["observed"]
        assert observed == digest(self.runs["fault"])
        self.replay_summary = dict(
            reproduction_id=oid,
            observation_digest=observed,
            point=receipt["point_id"],
            base="local feature merge" if self.journey else "controlled fixture",
            evidence=evidence,
            case=case,
            incident=self.iid,
            revision=self.rid,
        )
        if self.journey:
            self.journey.reproduction = self.runs["fault"]
            self.journey.emit("incident.reproduced", **self.replay_summary)
        return dict(reproduction_id=oid, observation_digest=observed)

    def investigate(self, updates, node):
        h = self.h
        # Launch submitted the first express order. Leave one unsubmitted until review.
        for order in ORDERS[1:-1]:
            assert self.host.tls(order)["created"]
        first, failed = self.expect_discovery(updates, self.ids[:-1])
        assert first["added"] == 15
        captured = first["items"]
        self.iid = first["incident"]
        self.path = h.path + "/incidents/" + self.iid
        detail = h.get(self.path)
        assert detail["severity"] == "P1"
        if self.journey:
            self.journey.emit(
                "orders.missed",
                environment=h.eid,
                revision=first["revision"],
                generation=first["generation"],
                objects=captured,
                dead=len(json.loads(self.dead)),
                probe_digest=first["request_digest"],
            )
        cached = json.loads(
            self.host._exec("redis", "redis-cli", "--json", "HMGET", "status", *captured)
        )
        assert cached == ["pending"] * len(captured)
        trace = self.trace()
        attempts = [json.loads(line) for line in trace.splitlines()]
        check_receipts(attempts, [1121])
        assert self.host._sql("SELECT state FROM orders WHERE id=1121") == "shipped"
        assert self.host._exec("redis", "redis-cli", "HGET", "status", "1121") == "shipped"
        states = dict(
            postgres=failed | {"1121": "shipped"},
            redis=dict(zip(captured, cached, strict=True)) | {"1121": "shipped"},
            pending=captured,
            recordings=[
                dict(
                    request=dict(operation="ship", order_id=r["id"], format=1),
                    response=dict(status=r["code"], state="accepted" if r["code"] == 200 else "failed"),
                )
                for r in attempts
            ],
        )
        inventory = Inventory(h, None, node, order_states=states)
        with closing(self.controller(inventory)) as controller:
            jobs = self.await_impact(controller, captured, response=True)
            recovery = jobs["recover"]
            # First launch has no previously approved production revision to roll back to.
            assert recovery["receipt"]["recovery"] == "intervention"
            assert recovery["receipt"]["revision_id"] == self.rid
            assert recovery["receipt"]["external_id"] == "recovery/" + recovery["id"]
            investigation = jobs["investigate"]["receipt"]
            assert investigation["point_id"] == jobs["capture"]["receipt"]["point_id"]
            evidence = investigation["diagnostics"]["evidence_digest"]
            if self.journey:
                self.journey.emit(
                    "incident.detected",
                    incident=self.iid,
                    capture=jobs["capture"]["id"],
                    point=investigation["point_id"],
                    signals=first["added"],
                    status=detail["status"],
                    severity=detail["severity"],
                )
            assert h.get(self.path)["compensation_count"] == 15
            self.earlier = self.review()
            assert self.host.tls(ORDERS[-1])["created"]
            updated, _ = self.expect_discovery(updates, self.ids)
            assert updated["incident"] == self.iid and updated["added"] == 1
            assert updated["request_digest"] != first["request_digest"]
            action(h, self.path, "approve_compensation", 409, review_id=self.earlier)
            self.await_impact(controller, updated["items"])
            # The investigation still sees the captured 15 records, even after scope expansion.
            self.decisions = self.check_tools(controller, evidence, trace)
        self.pending = self.review()
        assert self.pending != self.earlier and h.get(self.path)["compensation_count"] == 16
        if self.journey:
            self.journey.emit(
                "incident.investigated",
                incident=self.iid,
                evidence=evidence,
                point=investigation["point_id"],
                pg=failed["1105"],
                redis=cached[0],
                captured_disagreements=len(captured),
                disagreements=len(updated["items"]),
                added=updated["added"],
                probe_digest=updated["request_digest"],
                compensation_review=self.pending,
                earlier_review_rejected=self.earlier,
                recovery_operation=recovery["id"],
                recovery=recovery["receipt"]["recovery"],
                capture_mode="controlled inventory with observed Docker order state",
            )
        return evidence

    def start(self):
        h = self.h
        if not self.journey:
            self.fixture_point = prepare(h)
        with h.database.connect() as db, db.transaction():
            access = grant(db, h.owner, h.pid, "owner")
            now = monitor._seconds(db)
            # Controlled placement and capture inventory only. The data services run in Docker.
            db.execute(
                "UPDATE hub_environment SET observed=observed || %s WHERE id=%s",
                (Jsonb({"host": "prod"}), h.eid),
            )
        node = dict(
            id="n1",
            pool="development",
            isolated=True,
            healthy=True,
            production=False,
            host="dev",
            valid_until=now + 600,
            free=1,
        )
        with self.watching() as updates:
            evidence = self.investigate(updates, node)
        case = regression_case(REPLAY)
        replay = self.reproduce(access, evidence, case)
        self.case = dict(incident_id=self.iid, case_digest=case)
        proof = dict(
            incident_id=self.iid,
            service_id=h.sid,
            version=self.rid,
            budget=2,
            already_fixed=False,
            reproduced=True,
            authorized_repo=self.repo,
            sanitized_case=case,
            plan_digest=digest(PLAN),
            evidence_digest=evidence,
            **replay,
        )
        with h.database.connect() as db, db.transaction():
            self.task = repair.authorize(db, access, self.iid, proof)
            assert self.task and repair.authorize(db, access, self.iid, proof) == self.task
        path = h.path + "/tasks/" + self.task
        if self.journey:
            self.journey.emit(
                "repair.authorized", incident=self.iid, task=self.task, case=case, **replay
            )
            self.journey.fork(path, PLAN, "candidate")
            return path

        class Fork(Driver):
            def apply(self, op, guard):
                return super().apply(op, guard) | {"plan": PLAN}

        fork = Worker(h.database, "lab-fork", {"fork": Fork(h)})
        assert fork.tick(h.get(path)["run_id"])["status"] == "completed"
        return path

    def finish(self, review, release):
        h, host = self.h, self.host
        assert all(self.runs[label]["rejected"] == 16 for label in ("fault", "main"))
        assert self.runs["candidate"]["shipped"] == 17
        assert self.runs["merged"]["shipped"] == 17
        assert review["binding"]["merge"]["task_id"] == self.task
        assert self.review() == self.pending
        assert "approve_compensation" not in h.get(self.path)["actions"]
        with closing(self.controller()) as controller:
            self.await_impact(controller, self.ids)
        assert self.review() == self.pending
        action(h, self.path, "approve_compensation", 409, review_id=self.earlier)
        action(h, self.path, "close", 409)
        assert host._sql("SELECT to_regclass('public.compensation_ledger') IS NULL") == "t"
        order = OrderCompensation(host, self.iid)
        calls = []

        class LostReply:
            hidden = True

            def execute(self, action, item, key):
                assert item not in calls
                calls.append(item)
                receipt = order.execute(action, item, key)
                if len(calls) == 4:
                    raise TimeoutError("Lost after commit")
                return receipt

            def lookup(self, key):
                return None if self.hidden else order.lookup(key)

        adapter = LostReply()

        def for_incident(scope, incident_id):
            assert scope == host.scope and incident_id == self.iid
            return adapter

        worker = Worker(
            h.database,
            "order-recovery",
            {"compensate": operations.Compensation(h.database, adapter_for=for_incident)},
        )
        assert worker.tick() is None and not calls
        action(h, self.path, "approve_compensation", review_id=self.pending)
        if self.journey:
            self.journey.emit(
                "compensation.approved",
                incident=self.iid,
                review=self.pending,
                affected=len(self.ids),
                prior_attempts=len(calls),
            )
        held = worker.tick()
        assert held["status"] == "held" and len(calls) == 4
        assert h.get(self.path)["compensation_status"] == "unknown"
        assert worker.reconcile(h.pid, held["id"]) is None and len(calls) == 4
        assert worker.tick() is None
        adapter.hidden = False
        assert worker.reconcile(h.pid, held["id"])["reconciled"] and len(calls) == 4
        if self.journey:
            self.journey.emit(
                "compensation.reconciled",
                incident=self.iid,
                operation=held["id"],
                interrupted_after=len(calls),
                fault="injected lost reply",
            )
        remaining = worker.tick()
        assert remaining["status"] == "completed" and calls == self.ids and worker.tick() is None
        assert (
            host._sql(
                "SELECT count(*), count(DISTINCT order_id), count(DISTINCT key) FROM public.compensation_ledger"
            )
            == "16|16|16"
        )
        checks = dict(
            incident_id=self.iid,
            production_version=release["revision"],
            original_case=True,
            new_orders=True,
            backlog=True,
        )
        with pytest.raises(Problem), h.database.connect() as db, db.transaction():
            operations.resolve(db, h.pid, self.iid, checks)
        expected = [*map(int, self.ids), 1121, 1122]
        wait(lambda: host.tls()["orders"] == [[n, "shipped"] for n in expected], timeout=60)
        wait(lambda: host._exec("redis", "redis-cli", "LLEN", "dispatch") == "0")
        assert host._exec("redis", "redis-cli", "--json", "LRANGE", "dead", "0", "-1") == self.dead
        rows = [
            json.loads(line)
            for line in host._exec("observer", "cat", "/tmp/receipts.jsonl").splitlines()
        ]
        check_receipts(rows, expected)
        with closing(self.controller()) as controller:
            self.await_impact(controller, [])
        with h.database.connect() as db, db.transaction():
            operations.resolve(db, h.pid, self.iid, checks)
        action(h, self.path, "close")
        final = h.get(self.path)
        assert final["status"] == "closed" and final["compensation_status"] == "completed"
        assert not h.get("")["reviews"]
        if self.journey:
            response = host.tls()
            assert response["shipped_count"] == len(expected)
            self.journey.emit(
                "incident.closed",
                incident=self.iid,
                status=final["status"],
                compensation=final["compensation_status"],
                requeued=len(calls),
                shipped_count=response["shipped_count"],
                orders=response["orders"],
                dead_retained=len(json.loads(self.dead)),
                carrier_attempts=len(rows),
            )
        return dict(
            incident=self.iid,
            reproduction=self.replay_summary,
            diagnostic_calls=self.decisions,
            task=self.task,
            case=self.case,
            release=review["id"],
            prior_review=self.earlier,
            approval=self.pending,
            held=held["id"],
            continuation=remaining["id"],
            attempted=len(calls),
            lost_after=4,
            requeued=16,
            shipped=len(expected),
            dead_retained=16,
            carrier_attempts=len(rows),
            closed=True,
            vm="controlled inventory",
            approval_identity="local test owner",
        )
