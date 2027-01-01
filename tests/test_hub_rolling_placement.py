"""Offline source placement and private observer checks for the rolling sampler."""

import json
from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import hub_virtax_rolling as rolling
from server.provider import ReviewRequired


@pytest.fixture
def trial(monkeypatch):
    monkeypatch.setattr(rolling, "observe", Mock())
    monkeypatch.setattr(rolling, "wait_until", lambda *_: None)
    return SimpleNamespace(
        layout={"subjects": ["control", "first", "second"]}, client=None, intent=lambda name: name
    )


@pytest.mark.parametrize("used", [1, rolling.MAX_USED + 1])
def test_second_worker_plan_and_pressure(trial, monkeypatch, tmp_path, used):
    # The first worker always has the opposite capacity decision.
    before = {
        "used": used,
        "hosts": {
            "worker-0": {"used": rolling.MAX_USED + 2 - used, "limit": 20 << 30},
            "worker-1": {"used": used, "limit": 20 << 30},
        },
    }
    monkeypatch.setattr(rolling, "pool", lambda _: before)

    def capture(t, a, start, row):
        assert used <= rolling.MAX_USED
        row.update(point_id="second-point", start_ms=0, ready_ms=1, status="ready")

    monkeypatch.setattr(rolling, "sample_point", capture)
    with rolling.measurement(
        trial, tmp_path, "trial", "rolling", 10, 1, before, peer_http=False, source_worker="worker-1"
    ) as (start, run):
        assert run["source"] == "second" and run["observer"] == "control"
        assert json.loads((tmp_path / "planned.json").read_text()) == run
        points = rolling.schedule(
            trial, None, start, run, tmp_path / "slots.json", source_worker="worker-1"
        )
    (row,) = run["snapshots"]
    assert row["used_bytes"] == used
    if used > rolling.MAX_USED:
        assert points == [] and row["reason"] == "capacity"
    else:
        assert points == ["second-point"] and row["source"] == "second"


def test_invalid_worker_and_changed_plan_fail_before_capture(trial, monkeypatch, tmp_path):
    pool = Mock()
    monkeypatch.setattr(rolling, "pool", pool)
    args = (trial, "trial", "rolling", 10, 1, 0, {"used": 0})
    with pytest.raises(ReviewRequired, match="Unknown source worker"):
        rolling.plan(*args, source_worker="worker-2")
    run = rolling.plan(*args, source_worker="worker-1")
    for worker, source in [("worker-2", "second"), ("worker-0", "second"), ("worker-1", "first")]:
        with pytest.raises(ReviewRequired):
            rolling.schedule(trial, None, 0, dict(run, source=source), tmp_path, source_worker=worker)
    pool.assert_not_called()


def test_placement_drift_after_pressure_check_blocks_capture(trial, monkeypatch, tmp_path):
    adapter = Mock()
    adapter._admit.return_value = SimpleNamespace(source_host="first")
    run = rolling.plan(trial, "trial", "rolling", 10, 1, 0, {"used": 0}, source_worker="worker-1")
    room = {"hosts": {"worker-1": {"used": 0, "limit": 20 << 30}}}
    monkeypatch.setattr(rolling, "pool", lambda _: room)
    with pytest.raises(ReviewRequired, match="Source placement changed"):
        rolling.schedule(
            trial,
            adapter,
            rolling.time.monotonic_ns(),
            run,
            tmp_path / "slots.json",
            source_worker="worker-1",
        )
    adapter._allocate.assert_not_called()


@pytest.fixture
def adapter(trial, monkeypatch):
    trial.inventory = lambda: {"machine": ["source"]}
    trial.source_id = "source"
    adapter = Mock()
    adapter._admit.return_value = SimpleNamespace(source_host="second", source_worker="worker-1")
    adapter._observe_guest.return_value = {"sync": True}
    monkeypatch.setattr(rolling, "web", lambda _: {"orders": rolling.HEALTHY})
    monkeypatch.setattr(rolling, "console", lambda *_: {"sync": True})
    room = {"used": 1, "hosts": {"worker-1": {"used": 1, "limit": 20 << 30}}}
    monkeypatch.setattr(rolling, "pool", lambda _: room)

    def observe(t, start, rows, path, count, rate, expected):
        rows.extend(
            dict(id=f"r{i}", attempt=1, route=rolling.ROUTE, sent_ms=i * 1000, reply_ms=i * 1000 + 2)
            for i in range(count)
        )

    def capture(t, a, start, row):
        assert a is adapter
        row.update(
            point_id="p1",
            start_ms=0,
            capture_from_ms=1,
            capture_to_ms=2,
            ready_ms=3,
            status="ready",
            storage_ok=True,
            disks=rolling.SPEC["disks"],
        )

    monkeypatch.setattr(rolling, "observe", observe)
    monkeypatch.setattr(rolling, "sample_point", capture)
    return adapter


def test_run_reuses_journal_and_writes_mode_directories(trial, adapter, tmp_path, monkeypatch):
    monkeypatch.setattr(rolling, "locked", lambda _: pytest.fail("nested journal"))
    for mode in ("baseline", "rolling"):
        result = rolling.run(trial, tmp_path, mode, 10, 1, source_worker="worker-1", adapter=adapter)
        assert result["id"] == mode and result["raw_run"] == f"{mode}/run.json"
        run = json.loads((tmp_path / result["raw_run"]).read_text())
        assert run["source"] == "second" and run["source_worker"] == "worker-1"
        assert (
            run["guest_stable"]
            and run["replication_before"]["sync"]
            and run["replication_after"]["sync"]
        )
        assert result["points"]["valid"] == int(mode == "rolling")
        assert result["requests"]["first"] == 10
    adapter.retire.assert_called_once_with("rolling-expiry", "p1")


def test_run_keeps_default_round_journal(trial, adapter, tmp_path, monkeypatch):
    adapter._admit.return_value = SimpleNamespace(source_host="first", source_worker="worker-0")
    create = Mock(return_value=adapter)
    monkeypatch.setattr(rolling, "HubVirtax", create)
    result = rolling.run(trial, tmp_path, "baseline", 10, 1, 0)
    assert result["raw_run"] == "0-baseline/run.json"
    assert (tmp_path / "0-baseline" / "lock").is_file()
    assert callable(create.call_args.kwargs["journal"])


@pytest.mark.parametrize("field", ["source_worker", "source_host"])
def test_run_checks_external_placement_before_measurement(trial, adapter, tmp_path, field):
    setattr(adapter._admit.return_value, field, "wrong")
    with pytest.raises(ReviewRequired, match="Source placement changed"):
        rolling.run(trial, tmp_path, "baseline", 10, 1, source_worker="worker-1", adapter=adapter)
    adapter._observe_guest.assert_not_called()


@pytest.mark.parametrize("change", [None, "peer_id", "source", "peer"])
def test_private_observer_rechecked_without_legacy_files(change, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rolling, "read", lambda _: pytest.fail("legacy peer read"))
    monkeypatch.setattr(rolling, "_clock", lambda *_: {"rtt_ns": 1})
    execute = Mock(return_value=nullcontext(Mock()))
    trial = Mock(source_id="new-source")
    trial.client.inside.exec = execute
    trial.observer = SimpleNamespace(peer_id="new-peer", source="10.116.4.2", peer="10.116.4.3")

    def inspect(intent, action):
        assert action == "inspect"
        if change:
            setattr(trial.observer, change, "rebound")
        return SimpleNamespace(source_id="new-source", valid_until=rolling.time.time() + 60)

    trial.side_effect = inspect
    with ExitStack() as stack:
        if change:
            with pytest.raises(ReviewRequired, match="Observer binding changed"):
                rolling._peer(trial, stack, 10, 1, "normal")
            execute.assert_not_called()
        else:
            rolling._peer(trial, stack, 10, 1, "normal")
            peer, argv = execute.call_args.args
            assert peer == "new-peer" and argv[-5:-3] == ["10.116.4.2", "10.116.4.3"]
