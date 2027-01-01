"""Production allocation to pressure decision with a real ledger and controlled SDK inventory."""

from contextlib import closing
from types import SimpleNamespace

import pytest
import virtax
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_launch import invoke as invoke
from test_hub_production_inventory import setup

from scripts.hub_capture_health import SnapshotHealth, request_pressure
from server.hub import monitor, pressure
from server.hub.identity import Problem, grant
from server.hub.lifecycle import enable
from server.hub.orchestrator import Controller
from server.hub.virtax import Virtax


def window():
    rows = [
        dict(id=str(i), attempt=1, route="GET /orders", sent_ms=i * 1000, reply_ms=i * 1000 + 27)
        for i in range(10)
    ]
    return dict(
        duration_ms=10_000,
        timeout_ms=3000,
        planned_first=len(rows),
        baseline=rows,
        current=[r.copy() for r in rows],
    )


def test_retries_never_hide_first_attempts_or_an_arrival_shift():
    raw = window()
    raw["current"][0]["reply_ms"] = None
    raw["current"].append(dict(raw["baseline"][0], attempt=2, sent_ms=3001, reply_ms=3002))
    result = request_pressure(raw)
    assert result["timeout_delta_pp"] == 10 and result["current_p99_ms"] is None
    raw["current"].pop(0)
    with pytest.raises(ValueError):
        request_pressure(raw)
    raw = window()
    raw["current"][0].update(sent_ms=1001, reply_ms=1028)
    assert not request_pressure(raw)["mix_matched"]
    raw["current"].pop()
    with pytest.raises(ValueError):
        request_pressure(raw)


def activate(h, invoke):
    lab, _, _, oid, worker = setup(h, invoke)
    allocation = worker.tick(oid)["receipt"]["allocation"]
    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid, "owner")
        enable(db, owner, "investigation", True, "health trial")
        env = monitor.environment(db, h.pid)
        scope = dict(
            project_id=h.pid,
            environment_id=h.eid,
            generation=env["generation"],
            revision_id=env["revision_id"],
            **{k: allocation[k] for k in ("host", "worker", "vm")},
        )
        sample = dict(window(), scope=scope, observed_at=monitor._seconds(db), segment_available=True)
    share = virtax.PoolHandedTo(node=scope["worker"], handed=1000, used=700)
    volume = virtax.PoolVolumeSeen(volume="pool", size=3000, used=900, handed=2000, by=(share,))
    lab.client.cluster = SimpleNamespace(pool=lambda: virtax.PoolAnswer(volumes=(volume,), reserve=0))
    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    reader = SnapshotHealth(
        h.database, h.owner, platform, lambda _: sample, reserve_bytes=100, capture_bound_bytes=100
    )
    return owner, lab, sample, reader


def test_controller_uses_measured_writer_capacity_and_latency(hub, invoke):
    h = hub
    owner, _, sample, reader = activate(h, invoke)
    health = reader(h.pid)
    assert health["available_bytes"] == 300 and health["current_p99_ms"] == 27
    assert pressure.decide(health, env_id=h.eid, generation=1, now=sample["observed_at"]) == (
        "normal",
        None,
    )
    sample["current"][0]["reply_ms"] = 520
    telemetry = SimpleNamespace(signals=lambda _: (), overloaded=lambda _: False)
    with closing(
        Controller(
            h.database, h.owner, h.pid, {}, worker_id="w", telemetry=telemetry, health_reader=reader
        )
    ) as ctl:
        for _ in range(2):
            ctl.tick()
            assert ctl.wait_idle(5) and not ctl.errors
    with h.database.connect() as db, db.transaction():
        row = db.execute("SELECT * FROM hub_monitor WHERE environment_id=%s", (h.eid,)).fetchone()
        assert row["capture_mode"] == "pause" and row["pause_reason"] == "latency_regression"
        assert not db.execute("SELECT 1 FROM hub_capture WHERE environment_id=%s", (h.eid,)).fetchone()
        enable(db, owner, "investigation", False, "paused")
        enable(db, owner, "investigation", True, "new gate")
        assert monitor.captures(db, owner, health=health)["pause_reason"] == "identity_mismatch"


def test_storage_probe_and_scope_are_independent_of_free_bytes(hub, invoke):
    h = hub
    owner, lab, sample, reader = activate(h, invoke)
    del sample["segment_available"]
    health = reader(h.pid)
    assert pressure.decide(health, env_id=h.eid, generation=1, now=sample["observed_at"]) == (
        "pause",
        "no_segment",
    )
    sample["scope"]["worker"] = "wrong"
    with pytest.raises(Problem):
        reader(h.pid)
    with h.database.connect() as db, db.transaction():
        enable(db, owner, "investigation", False, "paused")
    lab.client.cluster.pool = lambda: pytest.fail("disabled sampler contacted SDK")
    assert reader(h.pid) == {}


def test_gate_change_during_observation_invalidates_the_entire_sample(hub, invoke):
    h = hub
    owner, _, sample, reader = activate(h, invoke)

    def raced(pid):
        with h.database.connect() as db, db.transaction():
            db.execute("SET LOCAL lock_timeout='1s'")
            enable(db, owner, "investigation", False, "disabled")
            enable(db, owner, "investigation", True, "reenabled")
        return sample

    reader.read_window = raced
    with pytest.raises(Problem, match="no longer current"):
        reader(h.pid)
