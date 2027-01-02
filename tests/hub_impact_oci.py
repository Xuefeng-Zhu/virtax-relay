"""Optional local O03 continuation of the merge experiment. VM receipts are test doubles."""

import json
import time
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb
from test_hub_monitor import Probe
from test_hub_workflow import Driver, action, prepare

from scripts.hub_host_docker import wait
from scripts.hub_order_impact import OrderCompensation, OrderImpact
from scripts.hub_orders import ORDERS
from scripts.hub_repair_lab import check_receipts
from server.hub import impact, lifecycle, monitor, operations, repair, reproduction, sources
from server.hub.identity import Problem, digest, grant
from server.hub.jobs import Runner
from server.hub.orchestrator import Controller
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


class Incident:
    def __init__(self, h, host, rid, runs, replay, *, journey=None):
        self.h = h
        self.replay = replay
        self.journey = journey
        self.host = host
        self.rid = rid
        self.runs = runs
        self.reader = OrderImpact(host)
        for order in ORDERS[1:]:
            assert host.tls(order)["created"]
        self.ids = [str(o["id"]) for o in ORDERS]
        try:
            wait(lambda: host._exec("redis", "redis-cli", "LLEN", "dead") == str(len(self.ids)))
        except Unhealthy as exc:
            states = host._sql("SELECT state,count(*) FROM orders GROUP BY state ORDER BY state")
            counts = {k: host._exec("redis", "redis-cli", "LLEN", k) for k in ("dispatch", "dead")}
            services = host.docker(
                "ps", "-a", "--filter", "label=" + host.label, "--format", "{{.Names}} {{.Status}}"
            )
            raise AssertionError(f"Orders failed to settle: {states}, {counts}, {services}") from exc
        self.dead = host._exec("redis", "redis-cli", "--json", "LRANGE", "dead", "0", "-1")
        self.failed = {str(i): state for i, state in host.tls()["orders"] if state == "incompatible"}
        assert sorted(self.failed) == self.ids
        if journey:
            self.missing = self.reader(
                dict(
                    project_id=h.pid,
                    environment_id=h.eid,
                    generation=1,
                    kind="missing_order",
                    objects=self.ids,
                )
            )
            assert self.missing["complete"] and self.missing["items"] == self.ids
            journey.emit(
                "orders.missed",
                environment=h.eid,
                revision=self.rid,
                objects=self.missing["items"],
                dead=len(json.loads(self.dead)),
                probe_digest=self.missing["request_digest"],
            )

    def trace(self):
        return self.host._exec("observer", "cat", "/tmp/receipts.jsonl")

    def check_tools(self, fingerprint, trace):
        h = self.h
        controller = Controller(h.database, h.owner, h.pid, {}, worker_id="case", telemetry=None)
        try:
            read = controller.investigation(self.iid, fingerprint)
            assert read("queue") == {"pending": 16, "disagreements": 16}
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
        finally:
            controller.close()

    def signal(self, db, item, now):
        h = self.h
        return operations.observe(
            db,
            h.pid,
            dict(
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=self.rid,
                id="missed-" + item,
                at=now,
                kind="order_probe",
                expected=True,
                observed=item not in self.missing["items"] if self.journey else False,
                due_at=now - 1,
                object_id=item,
            ),
        )

    def refresh(self):
        return impact.refresh(self.h.database, self.h.owner, self.h.pid, self.iid, self.reader)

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
            incidents = {self.signal(db, i, now) for i in self.ids[:-1]}
            (self.iid,) = incidents
            self.path = h.path + "/incidents/" + self.iid
            capture = monitor.captures(db, access, now=now)["operation_id"]
        if self.journey:
            detail = h.get(self.path)
            self.journey.emit(
                "incident.detected",
                incident=self.iid,
                capture=capture,
                signals=len(self.ids) - 1,
                status=detail["status"],
                severity=detail["severity"],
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
        cached = json.loads(
            self.host._exec("redis", "redis-cli", "--json", "HMGET", "status", *self.ids)
        )
        assert cached == ["pending"] * len(self.ids)
        trace = self.trace()
        attempts = [json.loads(line) for line in trace.splitlines()]
        check_receipts(attempts, [1121])
        assert self.host._sql("SELECT state FROM orders WHERE id=1121") == "shipped"
        assert self.host._exec("redis", "redis-cli", "HGET", "status", "1121") == "shipped"
        states = dict(
            postgres=self.failed | {"1121": "shipped"},
            redis=dict(zip(self.ids, cached, strict=True)) | {"1121": "shipped"},
            pending=self.ids,
            recordings=[
                dict(
                    request=dict(operation="ship", order_id=r["id"], format=1),
                    response=dict(status=r["code"], state="accepted" if r["code"] == 200 else "failed"),
                )
                for r in attempts
            ],
        )
        probe = Probe(h, time.time(), node, order_states=states)
        worker = Worker(
            h.database, "lab-inventory", {k: probe for k in ("capture", "recover", "investigate")}
        )
        assert worker.tick(capture)["status"] == "completed"
        with h.database.connect() as db, db.transaction():
            jobs = monitor.respond(db, access, self.iid, nodes=[node], now=now + 1)
        recovery = worker.tick(jobs["recover"])
        assert recovery["status"] == "completed"
        investigation = worker.tick(jobs["investigate"])["receipt"]
        self.decisions = self.check_tools(investigation["diagnostics"]["evidence_digest"], trace)
        self.refresh()
        assert h.get(self.path)["compensation_count"] == 15
        self.earlier = self.review()
        with h.database.connect() as db, db.transaction():
            assert self.signal(db, self.ids[-1], now + 2) == self.iid
        action(h, self.path, "approve_compensation", 409, review_id=self.earlier)
        self.refresh()
        self.pending = self.review()
        assert self.pending != self.earlier and h.get(self.path)["compensation_count"] == 16
        if self.journey:
            self.journey.emit(
                "incident.investigated",
                incident=self.iid,
                evidence=investigation["diagnostics"]["evidence_digest"],
                pg=self.failed["1105"],
                redis=cached[0],
                disagreements=len(self.ids),
                compensation_review=self.pending,
                earlier_review_rejected=self.earlier,
                recovery_operation=recovery["id"],
                recovery=recovery["receipt"]["recovery"],
                capture_mode="controlled inventory with observed Docker order state",
            )
        case = regression_case(REPLAY)
        replay = self.reproduce(access, investigation["diagnostics"]["evidence_digest"], case)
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
            evidence_digest=investigation["diagnostics"]["evidence_digest"],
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
        self.refresh()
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
        self.refresh()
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
