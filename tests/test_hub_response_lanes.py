"""Real Hub scheduling and PostgreSQL leases with controlled provider effects."""

import time
from threading import Event
from types import SimpleNamespace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial
from test_hub_pressure import GOOD
from test_hub_recovery import fixture

from scripts.hub_recovery import FORMATS, LabDestinations
from server.hub import monitor, operations
from server.hub.identity import Problem
from server.hub.orchestrator import Controller
from server.hub.response import Recovery
from server.hub_incidents import rolling


@pytest.mark.parametrize(
    ("level", "kind", "expected"),
    [
        ("P0", "host_down", {"recover", "page", "capture"}),
        ("P1", "process_exit", {"recover", "notify", "capture"}),
        ("P2", "5xx", {"capture"}),
        ("P3", "resource", {"capture"}),
    ],
)
def test_no_development_pool_and_stalled_capture(hub, tmp_path, level, kind, expected):
    h = hub
    access, _, _, rid, probe, worker = trial(h)
    with h.database.connect() as db, db.transaction():
        db.execute("""UPDATE hub_environment SET observed='{"host":"a"}' WHERE id=%s""", (h.eid,))
        db.execute(
            """INSERT INTO hub_deployment
            (project_id,environment_id,service_id,id,name,revision_id,status,approval)
            VALUES (%s,%s,%s,%s,'active',%s,'deployed','{"review":"fixture"}')""",
            (h.pid, h.eid, h.sid, rid, rid),
        )

    signals = []
    telemetry = SimpleNamespace(
        signals=lambda _: list(signals),
        nodes=lambda _: [],
        overloaded=lambda _: False,
        snapshot_health=lambda _: dict(GOOD, environment_id=h.eid, observed_at=int(time.time())),
    )
    uploading, resume, started = Event(), Event(), Event()
    backend = LabDestinations(tmp_path, (h.pid, h.eid), rid)
    backend.current_host = lambda: backend.read()["host"]
    backend.evidence = fixture

    def policy(op):
        started.set()
        assert uploading.wait(5)
        return dict(
            action="takeover" if level == "P0" else "restart",
            revision_id=rid,
            target_host="b",
            formats=FORMATS,
        )

    def upload(op, guard):
        guard()
        uploading.set()
        assert resume.wait(10)
        probe.now = time.time()
        return probe.apply(op, guard)

    drivers = dict(
        capture=SimpleNamespace(apply=upload, project=monitor.project),
        notify=probe,
        page=probe,
        recover=Recovery(h.database, lambda _: backend, policy),
    )
    control = Controller(h.database, h.owner, h.pid, drivers, worker_id="lanes", telemetry=telemetry)

    def jobs():
        with h.database.connect() as db:
            rows = db.execute(
                """SELECT kind,status FROM hub_operation WHERE project_id=%s AND environment_id=%s""",
                (h.pid, h.eid),
            ).fetchall()
        assert len(rows) == len({r["kind"] for r in rows})
        return {r["kind"]: r["status"] for r in rows}

    def signal(name):
        return dict(
            id=name,
            at=int(time.time()),
            project_id=h.pid,
            environment_id=h.eid,
            service_id=h.sid,
            deployment_id=rid,
            kind=name,
        )

    try:
        control.tick()
        assert control.wait_idle(5) and not control.errors
        assert jobs() == {}
        signals.append(dict(signal(kind), generation=1))
        control.tick()
        assert uploading.wait(5), control.errors
        while_uploading = dict.fromkeys(expected, "completed") | {"capture": "running"}
        deadline = time.monotonic() + 5
        while jobs() != while_uploading and time.monotonic() < deadline:
            time.sleep(0.03)
        assert jobs() == while_uploading, control.errors
        assert started.is_set() == ("recover" in expected)
        assert backend.writer() == ((2, "b") if level == "P0" else (1, "a"))
        with h.database.connect() as db:
            inc = db.execute("SELECT * FROM hub_incident WHERE project_id=%s", (h.pid,)).fetchone()
        assert inc["severity"] == level
        assert inc["recovery"] == ("succeeded" if "recover" in expected else "pending")
        assert not inc["resolved"]
    finally:
        resume.set()
        control.close()
    assert not control.errors
    if level != "P0":
        assert jobs() == dict.fromkeys(expected, "completed")
        return

    # A late callback cannot publish a Point on behalf of a different writer.
    assert jobs()["capture"] == "held"
    with h.database.connect() as db, db.transaction():
        assert operations.observe(db, h.pid, signals[0]) == inc["id"]
        with pytest.raises(Problem, match="another writer"):
            operations.observe(db, h.pid, dict(signals[0], id="late"))
        with pytest.raises(Problem, match="another writer"):
            operations.observe(db, h.pid, dict(signal(kind), id="legacy-late"))
        other = operations.observe(db, h.pid, dict(signal(kind), generation=2, id="repeat"))
        assert other != inc["id"]
        plan = monitor.captures(db, access)
        assert plan["capture"] == {"kind": "incident", "incident_id": other}
        assert len(plan["pending"]) == 1
        assert not db.execute("SELECT 1 FROM hub_point_pin WHERE owner_id=%s", (inc["id"],)).fetchone()
    probe.now = time.time()
    assert worker.tick(plan["operation_id"])["status"] == "completed"
    with h.database.connect() as db:
        pins = db.execute(
            """SELECT r.owner_id, p.generation FROM hub_point_pin r JOIN hub_point p ON p.id=r.point_id
            WHERE r.owner_id IN (%s,%s)""",
            (inc["id"], other),
        ).fetchall()
    assert pins == [dict(owner_id=other, generation=2)]


@pytest.mark.parametrize("pending_generation", [None, -1, 0, 1, 2, 3, True])
def test_only_proven_older_writers_free_the_new_slot(pending_generation):
    incident = dict(id="old", first_at=100, production_generation=1)
    current = dict(id="new", first_at=110, production_generation=2)
    pending = dict(
        id="lost",
        kind="incident",
        incident_id="old",
        at=100,
        pending=True,
        generation=pending_generation,
    )
    plan = rolling([pending], 110, since=100, incidents=[incident, current], writer_generation=2)
    assert plan["pending"] == ["lost"]
    if pending_generation is not True and pending_generation == 1:
        assert plan["capture"] == dict(kind="incident", incident_id="new")
    else:
        assert plan["capture"] is None


def test_explicit_successor_point_is_only_additional_evidence_for_original_incident():
    old = dict(id="old", first_at=100, production_generation=1)
    shared = dict(at=100, ready=True, verified=True, generation=2)
    points = [
        dict(shared, id="replacement", kind="incident", incident_id="old"),
        dict(shared, id="after", kind="manual"),
        dict(shared, id="origin", kind="manual", at=99, generation=1),
    ]
    plan = rolling(points, 101, since=100, incidents=[old], writer_generation=2)
    assert plan["pins"]["old"] == dict(before="origin", additional=["replacement"])
    assert plan["capture"] == dict(kind="scheduled", slot=100)


@pytest.mark.parametrize("legacy", [False, True])
def test_superseded_recovery_cannot_target_the_new_writer(hub, legacy):
    h = hub
    access, now, _, rid, _, _ = trial(h)
    signal = dict(
        id="original",
        at=now,
        kind="host_down",
        generation=1,
        project_id=h.pid,
        environment_id=h.eid,
        service_id=h.sid,
        deployment_id=rid,
    )
    with h.database.connect() as db, db.transaction():
        first = operations.observe(db, h.pid, signal)
        if legacy:
            db.execute(
                "UPDATE hub_incident SET internal=internal-'production_generation' WHERE id=%s",
                (first,),
            )
        db.execute("UPDATE hub_environment SET generation=2 WHERE id=%s", (h.eid,))
        assert "recover" not in monitor.respond(db, access, first, now=now)
        assert (
            db.execute(
                "SELECT status FROM hub_outbox WHERE incident_id=%s AND action='recover'", (first,)
            ).fetchone()["status"]
            == "superseded"
        )
        second = operations.observe(db, h.pid, dict(signal, id="replacement", generation=2))
        assert second != first
        assert "recover" in monitor.respond(db, access, second, now=now)


@pytest.mark.parametrize("original_available", [True, False])
def test_investigation_prefers_original_writer_and_can_fall_back_to_additional(hub, original_available):
    h = hub
    access, now, node, rid, probe, worker = trial(h, scheduled=original_available)
    if original_available:
        with h.database.connect() as db, db.transaction():
            op = monitor.captures(db, access, now=now)["operation_id"]
        original = worker.tick(op)["receipt"]["point_id"]
    with h.database.connect() as db, db.transaction():
        iid = operations.observe(
            db,
            h.pid,
            dict(
                id="interruption",
                at=now + 1,
                kind="host_down",
                generation=1,
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=rid,
            ),
        )
        db.execute(
            """UPDATE hub_environment SET generation=2, observed='{"host":"replacement"}' WHERE id=%s""",
            (h.eid,),
        )
        request = monitor.captures(db, access, now=now + 2)
    probe.now = now + 3
    additional = worker.tick(request["operation_id"])["receipt"]["point_id"]
    with h.database.connect() as db, db.transaction():
        operation = monitor.respond(db, access, iid, now=now + 4, nodes=[node])["investigate"]
    selected = worker.tick(operation)["receipt"]["point_id"]
    assert selected == (original if original_available else additional)
