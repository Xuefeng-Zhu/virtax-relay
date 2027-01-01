from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import hub_virtax_rolling as rolling
from scripts.hub_rolling_guard import RollingGuard


def rows(ms=20):
    return [
        dict(
            id=f"r{i}",
            route="GET /orders",
            attempt=1,
            dataset_ok=True,
            timeout=False,
            scheduled_ms=i * 200,
            sent_ms=i * 200,
            reply_ms=i * 200 + ms,
        )
        for i in range(300)
    ]


def test_prefix_is_immutable_and_rejection_is_latched():
    baseline = rows()
    g = RollingGuard(baseline)
    baseline[0]["reply_ms"] = 1000
    assert g.check(0, []) is None
    assert g.check(1, rows(21)[:48]) is None
    assert g.check(2, rows(22)) == "latency_regression"
    assert g.decisions[-1]["metrics"]["current_p99_ms"] == 22
    assert g.check(3, rows()) == "latency_regression"
    assert g.decisions[-1]["metrics"] is None


@pytest.mark.parametrize(
    "edit",
    [dict(id="r1"), dict(timeout=True), dict(reply_ms=-10), dict(dataset_ok=False), dict(attempt=2)],
)
def test_malformed_observations_block_calls(edit):
    bad = rows()
    bad[0].update(edit)
    with pytest.raises(ValueError):
        RollingGuard(bad)
    assert RollingGuard(rows()).check(1, bad) == "invalid_observation"


def test_incomplete_data_never_starts_another_capture():
    assert RollingGuard(rows()).check(1, rows()[:47]) == "invalid_observation"
    delayed = rows()
    delayed[0].update(reply_ms=None, timeout=True)
    assert RollingGuard(rows()).check(1, delayed) == "timeout_regression"


def test_online_latency_veto_preserves_all_scheduled_slots(tmp_path, monkeypatch):
    t = SimpleNamespace(client=None, layout={"subjects": ["observer", "source", "other"]})
    pool = dict(used=2, hosts={"worker-1": {"used": 2, "limit": 10 << 30}})
    monkeypatch.setattr(rolling, "wait_until", lambda *_: None)
    monkeypatch.setattr(rolling, "pool", lambda _: pool)

    def cut(t, a, start, receipt):
        receipt.update(point_id="first", status="ready", start_ms=50, ready_ms=18_500)

    capture = Mock(side_effect=cut)
    monkeypatch.setattr(rolling, "sample_point", capture)
    start = rolling.time.monotonic_ns()
    sample = rolling.plan(t, "test", "rolling", 60, 5, start, pool, source_worker="worker-1")
    sample["requests"] = rows(853)
    points = rolling.schedule(
        t,
        None,
        start,
        sample,
        tmp_path / "slots.json",
        source_worker="worker-1",
        guard=RollingGuard(rows(25)),
    )
    assert points == ["first"] and capture.call_count == 1
    assert [x["status"] for x in sample["snapshots"]] == ["ready"] + ["skipped"] * 5
    assert {x["reason"] for x in sample["snapshots"][1:]} == {"latency_regression"}
