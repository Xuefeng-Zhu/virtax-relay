"""No snapshot, investigation gate or incident is needed for routine evidence."""

import json
import time
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import release

from server.hub import telemetry
from server.hub.identity import Problem, grant


@pytest.fixture
def records(hub):
    h = hub
    pg = h.post(h.path + "/services", {"name": "pg", "kind": "postgres", "source": {"type": "managed"}})[
        "id"
    ]
    with h.database.connect() as db, db.transaction():
        rid = release(db, h, 42)
        db.execute("UPDATE hub_environment SET revision_id=%s,status='ready' WHERE id=%s", (rid, h.eid))
    common = dict(
        project_id=h.pid,
        environment_id=h.eid,
        generation=1,
        revision_id=rid,
        observed_at=int(time.time()),
    )
    trace = dict(trace_id="c" * 32, span_id="a" * 16)
    wal = {"000000010000000000000001": "1" * 64, "000000010000000000000002": "2" * 64}
    return [
        dict(common, **trace, id=uuid4().hex, service_id=h.sid, kind="log", code="request_failed"),
        dict(
            common,
            **trace,
            id=uuid4().hex,
            service_id=h.sid,
            kind="span",
            operation="http",
            status="error",
            duration_ms=605,
        ),
        dict(
            common,
            trace_id=trace["trace_id"],
            span_id="b" * 16,
            parent_span_id=trace["span_id"],
            id=uuid4().hex,
            service_id=pg,
            kind="span",
            operation="postgres",
            status="timeout",
            duration_ms=589,
        ),
        dict(
            common,
            id=uuid4().hex,
            service_id=pg,
            kind="recovery",
            backup_sha256="e" * 64,
            system_id="1324",
            timeline=1,
            target="0/2FFFFFF",
            segment_bytes=1 << 24,
            expected=wal,
            observed=wal.copy(),
            manifest={
                "System-Identifier": 1324,
                "WAL-Ranges": [{"Timeline": 1, "Start-LSN": "0/1100000", "End-LSN": "0/2100000"}],
            },
        ),
    ]


def ingest(h, records):
    with h.database.connect() as db, db.transaction():
        telemetry.ingest(db, grant(db, h.owner, h.pid), records)


def read(h, **scope):
    with h.database.connect() as db, db.transaction():
        return telemetry.summary(db, grant(db, h.user, h.pid), **scope)


def test_controller_and_operator_share_one_current_service_projection(hub, records):
    from server.hub import operator
    from server.hub.orchestrator import Controller

    h = hub
    provider = SimpleNamespace(
        evidence=lambda pid: records,
        overloaded=lambda pid: False,
        signals=lambda pid: [],
        nodes=lambda pid: [],
    )
    worker = Controller(h.database, h.owner, h.pid, {}, worker_id="no-snapshots", telemetry=provider)
    try:
        worker.tick()
        assert worker.wait_idle(5) and not worker.errors
    finally:
        worker.close()
    args = operator._parser().parse_args(
        ["--actor", h.owner, "--project", h.pid, "ingest-telemetry", "--batch", "retry.json"]
    )
    with h.database.connect() as db, db.transaction():
        assert operator._execute(db, args, records) == {"processed": 4}
        assert not db.execute("SELECT 1 FROM hub_capture WHERE environment_id=%s", (h.eid,)).fetchone()
    stats = {s["id"]: s["telemetry"] for s in h.get(h.path + "/services")["items"]}
    assert stats[h.sid] == dict(
        latest_at=records[0]["observed_at"],
        recovery_at=None,
        logs=1,
        spans=1,
        traces=1,
        recovery_indexes=0,
        status="current",
        recovery_status="missing",
    )
    pg = records[-1]["service_id"]
    assert stats[pg] == dict(
        latest_at=records[-1]["observed_at"],
        recovery_at=records[-1]["observed_at"],
        logs=0,
        spans=1,
        traces=1,
        recovery_indexes=1,
        status="current",
        recovery_status="current",
    )
    api = h.get(h.path + "/services/" + h.sid + "/telemetry")
    assert len(api["samples"]) == 2 and api["traces"] == 1
    assert all(item["service_id"] == h.sid for item in api["samples"])
    detail = h.get(h.path + "/services/" + pg + "/telemetry")
    assert "backup_sha256" not in json.dumps(detail) and detail["recovery_status"] == "current"


def test_logs_traces_and_recovery_are_independent_of_capture(hub, records):
    h = hub
    assert read(h)["status"] == "missing"
    ingest(h, records)
    ingest(h, records)
    row = read(h)
    assert (row["logs"], row["spans"], row["traces"], row["recovery_indexes"]) == (1, 2, 1, 1)
    assert row["status"] == row["recovery_status"] == "current"
    recovery, child, parent, log = row["samples"]
    assert recovery["detail"]["segments"] == 2
    assert child["detail"]["parent_span_id"] == parent["detail"]["span_id"] == log["detail"]["span_id"]
    assert not any(
        k in json.dumps(row) for k in ("backup_sha256", "system_id", "archive_sha256", "WAL-Ranges")
    )
    app = read(h, sid=h.sid)
    assert app["spans"] == 1 and app["recovery_indexes"] == 0 and app["recovery_status"] == "missing"
    path = h.path + "/services/" + h.sid + "/logs?environment_id=" + h.eid
    assert [r["message"] for r in h.get(path, h.dev)["items"]] == ["Request failed"]
    with h.database.connect() as db:
        assert not db.execute("SELECT 1 FROM hub_operation WHERE project_id=%s", (h.pid,)).fetchone()
        assert not db.execute("SELECT 1 FROM hub_feature WHERE project_id=%s", (h.pid,)).fetchone()
        db.execute(
            "UPDATE hub_telemetry SET observed_at=observed_at-90 WHERE project_id=%s AND kind='recovery'",
            (h.pid,),
        )
    assert read(h)["recovery_status"] == "stale" and read(h)["status"] == "current"
    with h.database.connect() as db:
        db.execute("UPDATE hub_environment SET generation=generation+1 WHERE id=%s", (h.eid,))
    assert read(h)["samples"] == h.get(path, h.dev)["items"] == []
    with pytest.raises(Problem):
        ingest(h, records)


def test_unsafe_or_unrelated_observations_never_appear(hub, records):
    log, span, child, backup = records
    for bad in (
        log | dict(project_id="foreign"),
        log | dict(environment_id="foreign"),
        log | dict(service_id="foreign"),
        log | dict(revision_id="stale"),
        log | dict(generation=True),
        log | dict(observed_at=int(time.time()) - 62),
        log | dict(observed_at=int(time.time()) + 300),
        log | dict(code="password=unsafe"),
        log | dict(headers={"authorization": "unsafe"}),
        span | dict(query="unsafe"),
        span | dict(trace_id="0" * 32),
        span | dict(duration_ms=True),
        child | dict(parent_span_id=child["span_id"]),
        backup | dict(service_id=hub.sid),
        backup | dict(observed={}),
        backup | dict(system_id="1234"),
        backup | dict(timeline=2),
        backup | dict(observed=dict.fromkeys(backup["observed"], "6" * 64)),
        backup | dict(target="0/3300000"),
        backup | dict(manifest=backup["manifest"] | {"password": "unsafe"}),
    ):
        with pytest.raises(Problem):
            ingest(hub, [bad])
    with pytest.raises(Problem):
        ingest(hub, [log] * 101)
    assert read(hub)["samples"] == []
    ingest(hub, [log])
    with pytest.raises(Problem):
        ingest(hub, [log | dict(code="request_ok")])
    assert read(hub)["logs"] == 1


def test_retention_is_per_stream_and_preserves_readiness(hub, records, monkeypatch):
    h = hub
    monkeypatch.setitem(telemetry.LIMITS, "log", 2)
    with h.database.connect() as db:
        db.execute(
            """INSERT INTO hub_log(project_id,environment_id,service_id,generation,version,message)
            VALUES (%s,%s,%s,1,'v1','Readiness confirmed')""",
            (h.pid, h.eid, h.sid),
        )
    ingest(h, records + [records[0] | dict(id=uuid4().hex, code="request_ok") for _ in range(3)])
    result = read(h)
    assert (result["logs"], result["spans"], result["recovery_indexes"]) == (2, 2, 1)
    assert [row["message"] for row in h.get(h.path + "/services/" + h.sid + "/logs")["items"]] == [
        "Readiness confirmed",
        "Request completed",
        "Request completed",
    ]


def test_single_flight_and_authorization_drift(hub, records):
    h = hub
    start, finish = Event(), Event()
    calls, errors = [], []

    def reader(pid):
        calls.append(pid)
        start.set()
        assert finish.wait(10)
        return records

    worker = telemetry.Evidence(
        h.database, h.owner, h.pid, SimpleNamespace(evidence=reader), errors.append
    )
    try:
        pending = worker.tick()
        assert start.wait(5)
        assert worker.tick() is pending and not pending.done()
        with h.database.connect() as db:
            db.execute(
                "UPDATE hub_member SET version=version+1 WHERE actor_id=%s AND project_id=%s",
                (h.owner, h.pid),
            )
    finally:
        finish.set()
        worker.close()
    assert calls == [h.pid] and errors == ["evidence:Problem"] and read(h)["samples"] == []
    assert worker.tick() is None


def test_provider_throttle_and_redaction(hub, records, monkeypatch):
    h = hub
    errors = []
    clock = [5]
    monkeypatch.setattr(telemetry, "monotonic", lambda: clock[0])

    def reader(pid):
        if not errors:
            raise ValueError("secret material")
        return records

    worker = telemetry.Evidence(
        h.database, h.owner, h.pid, SimpleNamespace(evidence=reader), errors.append
    )
    try:
        first = worker.tick()
        first.result(timeout=5)
        assert errors == ["evidence:ValueError"] and read(h)["status"] == "missing"
        assert worker.tick() is first
        clock[0] += 1
        worker.tick().result(timeout=5)
        assert read(h)["status"] == "current"
    finally:
        worker.close()
    assert telemetry.Evidence(h.database, h.owner, h.pid, None).tick() is None
