import json
import socket
from copy import deepcopy

import pytest

from server.hub_incidents import (
    IncidentError,
    diagnose,
    ingest,
    inspect_fork,
    local_call,
    record,
    replay,
    rolling,
    schedule,
)


def point(t, **details):
    return {"id": f"p{t}", "at": t, "kind": "scheduled", "ready": True, "verified": True, **details}


def test_rolling_keeps_planned_denominator_and_defers_when_busy():
    data = [point(t) for t in range(0, 3420, 10)]
    data.extend(point(t, kind="incident", incident_id="x") for t in range(3420, 3600, 10))
    res = rolling(data, 3600, since=0, overloaded=True)
    assert (res["covered"], res["planned"], len(res["gaps"])) == (342, 360, 18)
    assert res["capture"] == {"kind": "scheduled", "slot": 3600}
    assert rolling(data, 3610, since=0, overloaded=True)["capture"] is None
    pending = point(3599, pending=True, ready=False)
    res = rolling([pending], 3600, since=3580, incidents=[{"id": "x", "first_at": 3595}])
    assert res["capture"] is None and res["pending"] == ["p3599"]
    delayed = rolling([point(3591, slot=3580)], 3600, since=3580)
    assert delayed["covered"] == 0


def test_retention_and_pre_post_protection():
    now = 90000
    data = [point(t) for t in range(0, now, 10)]
    data.extend(
        [point(152, kind="incident", incident_id="x"), point(201, kind="manual", references=["task"])]
    )
    event = {"id": "x", "first_at": 151}
    out = rolling(data, now, since=0, incidents=[event])
    assert out["pins"]["x"] == {"before": "p150", "additional": ["p152"]}
    assert set(out["keep"]) >= {"p150", "p152", "p201", "p89980", "p89990"}
    assert "p50" in out["release"]
    assert sum(f"p{t}" in out["keep"] for t in range(89100, 89160, 10)) == 1
    assert sum(f"p{t}" in out["keep"] for t in range(81000, 81900, 10)) == 1
    released = rolling(data, now, since=0, incidents=[event | {"released": True}])
    assert {"p150", "p152"} <= set(released["release"]) and "p201" in released["keep"]
    retry = rolling([point(150)], 160, since=150, incidents=[event])
    assert retry["capture"] == {"kind": "incident", "incident_id": "x"}


def signal(**data):
    return (
        dict(
            project_id="p",
            environment_id="prod",
            service_id="api",
            deployment_id="d42",
            kind="order_probe",
            id="event1",
            at=100,
            object_id=1105,
            due_at=90,
            status=200,
            expected=True,
            observed=False,
        )
        | data
    )


@pytest.mark.parametrize(
    ("probe", "level"),
    [
        ({"kind": "pressure", "value": 90, "threshold": 85}, "P3"),
        ({"kind": "process", "running": False}, "P1"),
        ({"kind": "http", "status": 503}, "P2"),
        ({"kind": "host_down"}, "P0"),
        ({"kind": "sdk"}, "P2"),
        ({}, "P2"),
    ],
)
def test_signal_paths(probe, level):
    assert ingest(None, signal(**probe))["severity"] == level
    assert ingest(None, signal(kind="http")) is None
    assert ingest(None, signal(observed=True)) is None
    assert ingest(None, signal(at=80)) is None


def test_order_scope_repeats_and_continuous_impact():
    original = ingest(None, signal())
    assert original == ingest(original, signal(duration=700))
    repeated = ingest(original, signal(id="repeat", at=800))
    assert repeated["severity"] == "P2" and repeated["affected"] == 1
    sustained = ingest(repeated, signal(id="ongoing", at=810, duration=120))
    assert sustained["severity"] == "P1" and sustained["escalation_at"] == 810
    assert sustained["first_at"] == 100 and sustained["deployment_id"] == "d42"
    assert ingest(sustained, signal(id="broad", affected=30))["severity"] == "P0"
    for order in (1106, 1107):
        repeated = ingest(repeated, signal(id=f"e{order}", object_id=order))
    assert repeated["severity"] == "P1"
    with pytest.raises(IncidentError):
        ingest(original, signal(deployment_id="other"))


NODE = dict(
    id="dev1",
    pool="development",
    healthy=True,
    production=False,
    isolated=True,
    host="host2",
    free=1,
    valid_until=1000,
)


def test_queue_preemption_and_deduplication():
    inc = ingest(None, signal()) | {"production_host": "host1"}
    assert schedule(inc, [NODE], now=150)["investigation"] == "evidence_only"
    assert schedule(inc, [NODE], now=150, manual=True)["investigation"] == "ready"
    inc = ingest(inc, signal(id="wide", affected=3, at=160))
    denied = [
        NODE | patch
        for patch in (
            {"host": "host1"},
            {"pool": "production"},
            {"production": True},
            {"healthy": False},
            {"isolated": False},
            {"valid_until": 100},
        )
    ]
    victim = {"id": "t1", "interruptible": True, "safe_step": False}
    busy = NODE | {"free": 0, "tasks": [victim]}
    out = schedule(inc, [*denied, busy], now=180)
    assert out["investigation"] == "queued" and not out["urgent"]
    assert [a["action"] for a in out["actions"]] == ["notify", "recover"]
    inc["issued"] = [a["key"] for a in out["actions"]]
    victim["safe_step"] = True
    out = schedule(inc, [busy], now=181)
    assert out["investigation"] == "queued" and out["actions"][0]["action"] == "hibernate"
    out = schedule(inc, [NODE], now=182)
    assert [a["action"] for a in out["actions"]] == ["investigate"]
    inc["issued"].append(out["actions"][0]["key"])
    assert not schedule(inc, [NODE], now=183)["actions"]
    assert schedule(inc, [], now=280)["urgent"]
    for state in ("failed", "intervention"):
        assert schedule(inc, [], now=190, recovery=state)["urgent"]
    assert not schedule(inc, [], now=900, recovery="succeeded")["urgent"]
    p0 = ingest(None, signal(kind="host_down"))
    assert schedule(p0, [], now=100)["actions"][0]["action"] == "page"


def fork():
    original = dict(
        point_id="pt",
        verified=True,
        ready=True,
        protected=True,
        memory="RAM-token",
        revision={"web": "v41", "api": "v42", "worker": "v17"},
        disks={"boot": "b", "postgres": "p", "redis": "r"},
        postgres={"1105": "shipped"},
        redis={"1105": "pending", "session": "private"},
        pending=[1105],
        connections=["conn"],
        clock_ms=1000,
        ttl_ms={"a": 20},
        sync_receiver_required=True,
        gaps=[40],
    )
    replica = deepcopy(original) | dict(
        isolated=True,
        egress_denied=True,
        diagnostics=True,
        source_readonly=True,
        production_credentials_blocked=True,
        blocked_connections=["conn"],
        sync_receiver_required=False,
        clock_ms=1500,
        ttl_ms={},
    )
    return original, replica


def test_inspection_preserves_mismatch_without_secret_disclosure():
    original, replica = fork()
    before = deepcopy(original)
    evidence = inspect_fork(original, replica)
    assert original == before and "private" not in json.dumps(evidence)
    assert diagnose(evidence, "order", order_id=1105) == {"postgres": "shipped", "redis": "pending"}
    assert diagnose(evidence, "queue") == {"pending": 1, "disagreements": 1}
    status = diagnose(evidence, "summary")
    assert (
        status["clock_delta_ms"] == 500 and status["ttl"] == "changed" and status["capture_gaps"] == [40]
    )
    assert status["differences"] == ["production_sync_disabled_in_copy"]
    for tool in ("shell", "DROP TABLE orders", "write"):
        with pytest.raises(IncidentError):
            diagnose(evidence, tool)


@pytest.mark.parametrize(
    "field",
    [
        "memory",
        "disks",
        "diagnostics",
        "source_readonly",
        "revision",
        "blocked_connections",
        "production_credentials_blocked",
        "clock_ms",
        "egress_denied",
        "pending",
        "postgres",
    ],
)
def test_missing_or_mismatched_state_fails_closed(field):
    original, replica = fork()
    del replica[field]
    evidence = inspect_fork(original, replica)
    assert not evidence["investigable"] and not evidence["orders"]
    with pytest.raises(IncidentError):
        diagnose(evidence, "summary")


@pytest.mark.parametrize("phase", ["before", "waiting", "after"])
@pytest.mark.parametrize("origin", ["new", "inherited", "retry", "cron"])
def test_replay_without_external_effects(monkeypatch, phase, origin):
    outbound = []
    monkeypatch.setattr(socket.socket, "connect", lambda *args: outbound.append("connect"))
    monkeypatch.setattr(socket.socket, "sendall", lambda *args: outbound.append("write"))
    request = dict(operation="ship", order_id=1105, format=1, headers={"token": "private"}, attempt=2)
    response = dict(state="accepted", status=200, details="private")
    item = record(request, response)
    assert "private" not in json.dumps(item)
    evidence = inspect_fork(*fork())
    for n in range(3):
        result = local_call(evidence, request | {"attempt": n}, [item], origin=origin, phase=phase)
        assert result["mode"] == ("blocked" if origin == "inherited" else "replay")
    assert replay(request, [item, item], allow_mock=True)["reason"] == "ambiguous"
    assert replay(request, [])["reason"] == "unmatched"
    assert replay(request, [], allow_mock=True)["mode"] == "mock"
    assert replay(request | {"amount": 1}, [item])["reason"] == "policy"
    assert not outbound
