import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier

from psycopg.types.json import Jsonb
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import prepare

from server.db import uid
from server.hub import capacity, monitor, operations
from server.hub.identity import grant
from server.hub.lifecycle import enable, retain
from server.hub.worker import Worker


class Probe:
    project = staticmethod(monitor.project)

    def __init__(self, h, now, node, *, order_states=None):
        self.order_states = order_states
        self.h, self.now, self.node = h, now, node

    def apply(self, op, guard):
        guard()
        info = op["intent"]
        common = dict(
            operation_id=op["id"],
            digest=op["digest"],
            generation=op["generation"],
            external_id=uid("sample"),
        )
        if op["kind"] == "capture":
            snap = uid("point")
            manifest = dict(
                environment_id=self.h.eid,
                generation=op["generation"],
                revision_id=info["revision_id"],
                memory="ram",
                disks=dict(boot="boot", postgres="pg", redis="cache"),
                ready=True,
            )
            with self.h.database.connect() as db, db.transaction():
                retain(
                    db,
                    self.h.pid,
                    self.h.eid,
                    snap,
                    manifest,
                    datetime.fromtimestamp(self.now, timezone.utc),
                )
            return dict(common, point_id=snap)
        if op["kind"] == "recover":
            return dict(common, recovery="intervention")
        if op["kind"] == "investigate":
            src = dict(
                point_id=info["point_id"],
                protected=True,
                verified=True,
                ready=True,
                memory="ram",
                disks=dict(boot="boot", postgres="pg", redis="cache"),
                revision="v42",
                postgres={"1105": "shipped"},
                redis={"1105": "pending"},
                pending=["1105"],
                connections=[],
                clock_ms=1000,
                ttl_ms={"a": 25},
            )
            if self.order_states:
                src.update(self.order_states)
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
        return dict(common, incident_id=info["incident_id"], delivered=True)


def trial(h, *, scheduled=False):
    prepare(h)
    now = (int(time.time()) // 60 + 1) * 60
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
    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid, "owner")
        if scheduled:
            enable(db, access, "rolling_snapshots", True, "isolated scheduled capture test")
        rid = db.execute(
            "UPDATE hub_environment SET observed=%s WHERE id=%s RETURNING revision_id",
            (Jsonb(dict(host="prod")), h.eid),
        ).fetchone()["revision_id"]
    probe = Probe(h, now, node)
    worker = Worker(
        h.database,
        "monitor",
        {k: probe for k in ("page", "notify", "capture", "recover", "investigate")},
    )
    return access, now, node, rid, probe, worker


def test_incident_scheduling_pins_under_load_and_rechecks_capacity(hub):
    h = hub
    access, now, node, rid, probe, worker = trial(h, scheduled=True)
    with h.database.connect() as db, db.transaction():
        start = monitor.captures(db, access, now=now)
        assert start["capture"] == dict(kind="scheduled", slot=now)
        assert monitor.captures(db, access, now=now)["capture"] is None
    before = worker.tick(start["operation_id"])["receipt"]["point_id"]
    with h.database.connect() as db, db.transaction():
        burden = monitor.captures(db, access, now=now + 20, overloaded=True)
        assert burden["capture"] is None and burden["interval"] == 60 and burden["gaps"] == [now + 10]
        signal = dict(
            project_id=h.pid,
            environment_id=h.eid,
            service_id=h.sid,
            deployment_id=rid,
            at=now + 25,
            id="exit",
            kind="process",
            running=False,
        )
        iid = operations.observe(db, h.pid, signal)
        jobs = monitor.respond(db, access, iid, now=now + 25)
        assert set(jobs) == {"notify", "recover"}
        extra = monitor.captures(db, access, now=now + 25, overloaded=True)
        assert extra["pins"][iid]["before"] == before and extra["capture"]["incident_id"] == iid
        assert monitor.respond(db, access, iid, now=now + 30) == {}
    assert worker.tick(jobs["notify"])["status"] == "completed"
    assert worker.tick(jobs["recover"])["status"] == "completed"
    with h.database.connect() as db, db.transaction():
        jobs = monitor.respond(db, access, iid, now=now + 35, nodes=[dict(node, host="prod")])
        assert set(jobs) == {"page"}
    assert worker.tick(jobs["page"])["status"] == "completed"
    probe.now = now + 39
    additional = worker.tick(extra["operation_id"])["receipt"]["point_id"]
    with h.database.connect() as db, db.transaction():
        jobs = monitor.respond(db, access, iid, now=now + 45, nodes=[node])
        assert set(jobs) == {"investigate"}
        assert monitor.respond(db, access, iid, now=now + 46, nodes=[node]) == {}
        assert monitor.captures(db, access, now=now + 47)["pins"][iid] == {
            "before": before,
            "additional": [additional],
        }
        assert (
            db.execute("SELECT count(*) AS n FROM hub_point_pin WHERE owner_id=%s", (iid,)).fetchone()[
                "n"
            ]
            == 2
        )
    fork = worker.tick(jobs["investigate"])["receipt"]
    assert fork["point_id"] == additional and fork["diagnostics"]["ttl"] == "changed"
    assert fork["diagnostics"]["orders"]["1105"] == {"postgres": "shipped", "redis": "pending"}
    incident = h.get(h.path + "/incidents/" + iid)
    assert incident["status"] == "investigating" and "1105" not in str(incident)


def test_p0_has_no_capture_or_development_capacity_dependency(hub):
    h = hub
    access, now, node, rid, probe, worker = trial(h)
    with h.database.connect() as db, db.transaction():
        enable(db, access, "investigation", False, "maintenance")
        iid = operations.observe(
            db,
            h.pid,
            dict(
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=rid,
                at=now,
                id="down",
                kind="host_down",
            ),
        )
        assert monitor.captures(db, access, now=now) is None
        jobs = monitor.respond(db, access, iid, now=now)
        assert set(jobs) == {"page", "recover"}
        assert monitor.respond(db, access, iid, now=now + 600, nodes=[node]) == {}
    assert worker.tick(jobs["page"])["status"] == "completed"
    assert worker.tick(jobs["recover"])["status"] == "completed"


def test_one_free_physical_slot_for_two_host_aliases(hub):
    h = hub
    _, now, node, *_ = trial(h)
    nodes = [dict(node, tasks=[]), dict(node, tasks=[], id="alias", host="DEV.")]
    ids = [uid("env") for _ in nodes]
    with h.database.connect() as db, db.transaction():
        for eid in ids:
            db.execute(
                """INSERT INTO hub_environment(id,project_id,name,kind,status)
                VALUES (%s,%s,'Investigation','investigation','queued')""",
                (eid, h.pid),
            )
    start = Barrier(2)

    def claim(i):
        with h.database.connect() as db, db.transaction():
            start.wait(timeout=5)
            return capacity.reserve(db, nodes, ["prod"], now, nodes[i]["id"], ids[i])

    with ThreadPoolExecutor(max_workers=2) as pool:
        wins = list(pool.map(claim, [0, 1]))
    assert sorted(wins) == [False, True]
    with h.database.connect() as db, db.transaction():
        assert all(n["free"] == 0 for n in capacity.available(db, nodes, ["prod"], now))
        assert capacity.release(db, ids[wins.index(True)])
        assert all(n["free"] == 1 for n in capacity.available(db, nodes, ["prod"], now))


def test_production_pressure_preserves_gaps_and_recovery(hub):
    access, now, _, rid, _, _ = trial(hub, scheduled=True)
    h = hub
    health = dict(
        environment_id=h.eid,
        generation=1,
        segment_available=True,
        reserve_bytes=100,
        capture_bound_bytes=100,
        available_bytes=300,
        observed_at=now,
        baseline_p99_ms=27,
        current_p99_ms=520,
        timeout_delta_pp=0.0,
    )
    with h.database.connect() as db, db.transaction():
        iid = operations.observe(
            db,
            h.pid,
            dict(
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=rid,
                at=now,
                id="pressure",
                kind="host_down",
            ),
        )
        result = monitor.captures(db, access, now=now, health=health)
        assert result["pause_reason"] == "latency_regression" and not result["capture"]
        assert set(monitor.respond(db, access, iid, now=now)) == {"page", "recover"}
        stale = monitor.captures(db, access, now=now + 20, health=health)
        assert stale["capture_mode"] == "pause" and len(stale["gaps"]) == 2
        resumed = monitor.captures(
            db, access, now=now + 21, health=dict(health, observed_at=now + 21, current_p99_ms=27)
        )
        assert resumed["capture"] == dict(kind="incident", incident_id=iid)
        assert resumed["gaps"] == stale["gaps"]


def test_same_project_safe_preemption_waits_for_slot_and_can_resume(hub):
    from test_hub_workflow import action, advance, new

    h = hub
    owner, now, node, rid, _, worker = trial(h)
    path = new(h)
    action(h, path, "plan")
    task = advance(h, path, "fork")
    victim = dict(
        id=task["id"],
        environment_id=task["environment_id"],
        project_id=h.pid,
        generation=1,
        safe_step=True,
        interruptible=True,
    )
    busy = dict(node, free=0, tasks=[victim])
    with h.database.connect() as db, db.transaction():
        iid = operations.observe(
            db,
            h.pid,
            dict(
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=rid,
                at=now,
                id="down",
                kind="host_down",
            ),
        )
        capture = monitor.captures(db, owner, now=now)["operation_id"]
        stale = dict(busy, tasks=[dict(victim, generation=2)])
        assert set(monitor.respond(db, owner, iid, nodes=[stale], now=now)) == {"page", "recover"}
        assert set(monitor.respond(db, owner, iid, nodes=[busy], now=now)) == {"hibernate"}
    assert worker.tick(capture)["status"] == "completed"
    assert h.get(path)["status"] == "suspending"
    assert advance(h, path, "suspend")["status"] == "suspended"
    with h.database.connect() as db, db.transaction():
        assert not monitor.respond(db, owner, iid, nodes=[busy], now=now)
        jobs = monitor.respond(db, owner, iid, nodes=[node], now=now + 1)
        assert set(jobs) == {"investigate"}
        assert (
            db.execute(
                "SELECT status FROM hub_outbox WHERE action='hibernate' AND incident_id=%s", (iid,)
            ).fetchone()["status"]
            == "confirmed"
        )
    assert worker.tick(jobs["investigate"])["status"] == "completed"
    action(h, path, "resume")
    assert advance(h, path, "resume")["environment_id"] == task["environment_id"]
