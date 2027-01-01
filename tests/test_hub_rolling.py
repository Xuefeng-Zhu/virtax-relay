"""Synthetic clock, HTTP and allocation events. No cloud calls."""

import json
from types import SimpleNamespace

import pytest

from scripts import hub_performance as q02
from scripts import hub_virtax_rolling as rolling
from server.provider import ReviewRequired


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(ns=0)
    monkeypatch.setattr(
        rolling,
        "time",
        SimpleNamespace(monotonic_ns=lambda: clock.ns, time_ns=lambda: 100_000_000_000 + clock.ns),
    )

    def wait(start, target):
        clock.ns = max(start + target * 1_000_000, clock.ns)

    monkeypatch.setattr(rolling, "wait_until", wait)
    return clock


TRIAL = SimpleNamespace(
    layout={"subjects": ["observer", "source", "dev"]}, client=None, intent=lambda name: name
)


def test_real_first_attempts_no_rounding_timeout_or_exception_payload(clock, monkeypatch):
    values = iter([2_999_999_999, 3_000_000_000, None])

    def web(t):
        delta = next(values)
        if delta is None:
            raise OSError("private detail")
        clock.ns += delta
        return {"orders": rolling.INCIDENT, "ticks": 2}

    monkeypatch.setattr(rolling, "web", web)
    clock.ns = 1_900_000
    rows = [rolling.request(TRIAL, 0, i, 200 * i, rolling.INCIDENT) for i in range(3)]
    assert rows[0]["elapsed_us"] == 2_999_999
    assert rows[0]["lag_ms"] == 1
    assert [row["timeout"] for row in rows] == [False, True, True]
    assert rows[2]["error"] == "OSError" and "private" not in json.dumps(rows)
    first, _ = q02.requests(rows, 10_000, rolling.TIMEOUT)
    stats = q02.latency(first, rolling.TIMEOUT)
    assert (stats["first"], stats["timeouts"], stats["no_reply"]) == (3, 2, 1)


def test_schedule_diagnostics_and_full_grid(clock, monkeypatch, tmp_path):
    checks = iter([(0, 12_500_000_001), (10_000, 10), (0, 10), (0, 10)])

    def pool(c):
        duration, used = next(checks)
        clock.ns += duration * 1_000_000
        return {"hosts": {"worker-0": {"used": used, "limit": 20 << 30}}}

    def capture(t, a, start, row):
        ms = clock.ns // 1_000_000
        row.update(
            status="ready",
            point_id=str(row["slot"]),
            start_ms=ms,
            capture_from_ms=ms,
            capture_to_ms=ms,
            ready_ms=ms + 1,
            storage_ok=True,
            source="source",
            disks=rolling.SPEC["disks"],
        )
        clock.ns += 30_000_000_000

    retired = []
    monkeypatch.setattr(rolling, "pool", pool)
    monkeypatch.setattr(rolling, "sample_point", capture)
    adapter = SimpleNamespace(retire=lambda op, point: retired.append(point))
    run = rolling.plan(TRIAL, "incident", "rolling", 60, 5, 0, {"used": 0}, degraded=True)
    slots = tmp_path / "slots.json"
    assert rolling.schedule(TRIAL, adapter, 0, run, slots) == ["2"]
    assert retired == ["5"]
    assert run["load"] == "degraded" and run["Q02"] == "unverified"
    rows = json.loads(slots.read_text())
    assert [r.get("reason") for r in rows] == [
        "capacity",
        "pool_delay",
        None,
        "backlog",
        "backlog",
        None,
    ]
    assert rows[0]["used_bytes"] > rows[0]["max_used_bytes"]
    coverage, _ = q02.captures(run, rolling.SPEC, [])
    assert coverage["planned"] == 6 and coverage["missing_slots"] == [0, 1, 3, 4]


def test_ambiguous_capture_preserves_all_slots_without_retry(clock, monkeypatch, tmp_path):
    def lost(t, a, start, row):
        row["capture_from_ms"] = 1
        raise TimeoutError("private detail")

    monkeypatch.setattr(
        rolling, "pool", lambda c: {"hosts": {"worker-0": {"used": 1, "limit": 20 << 30}}}
    )
    monkeypatch.setattr(rolling, "sample_point", lost)
    run = rolling.plan(TRIAL, "rolling", "rolling", 30, 1, 0, {"used": 0})
    path = tmp_path / "slots.json"
    with pytest.raises(TimeoutError):
        rolling.schedule(TRIAL, None, 0, run, path)
    rows = json.loads(path.read_text())
    assert [r["reason"] for r in rows] == ["capture_error", "aborted", "aborted"]
    assert rows[0]["status"] == "failed" and rows[0]["capture_from_ms"] == 1
    assert "private" not in path.read_text()


def test_partial_run_consumed_by_q02_without_synthetic_witness(clock):
    run = rolling.plan(TRIAL, "base", "baseline", 10, 1, 0, {"used": 1})
    assert not run["snapshots"] and not run["observation"]
    run["storage_end_bytes"] = 1
    run["requests"] = [
        dict(id=str(i), route=rolling.ROUTE, attempt=1, sent_ms=i * 1000, reply_ms=i * 1000 + 1)
        for i in range(10)
    ]
    rolling.validate_reads(run)
    report = q02.analyze(dict(trial_id="local", revision="a" * 40, spec=run["spec"], runs=[run]))
    assert report["verdict"] == "unverified"
    assert report["runs"][0]["requests"]["first"] == 10
    assert report["runs"][0]["points"]["planned"] == 0
    run["requests"][0].update(dataset_ok=False)
    with pytest.raises(ReviewRequired, match="Dataset changed"):
        rolling.validate_reads(run)
    run["requests"].pop()
    with pytest.raises(ReviewRequired, match="Incomplete request plan"):
        rolling.validate_reads(run)


def test_incident_files_include_skips_and_real_request_rows(clock, monkeypatch, tmp_path):
    # Freeze every read at trial start. The schedule alone drives no real time.
    monkeypatch.setattr(rolling, "wait_until", lambda start, target: setattr(clock, "ns", start))
    monkeypatch.setattr(rolling, "web", lambda t: dict(ticks=42, orders=rolling.INCIDENT))
    monkeypatch.setattr(
        rolling,
        "pool",
        lambda c: {"used": 1, "hosts": {"worker-0": {"used": 13_000_000_000, "limit": 20 << 30}}},
    )
    runs = rolling.incident(TRIAL, tmp_path)
    for mode, sample in runs.items():
        assert sample == json.loads((tmp_path / f"{mode}.json").read_text())
        raw = (tmp_path / f"{mode}-http.jsonl").read_text().splitlines()
        assert [json.loads(line) for line in raw] == sample["requests"]
        assert sample["stats"]["first"] == sample["planned_requests"] == len(raw) == 300
    assert runs["baseline"]["metrics"]["planned"] == 0
    assert runs["rolling"]["metrics"]["missing_slots"] == list(range(6))
    assert [s["reason"] for s in runs["rolling"]["snapshots"]] == ["capacity"] * 6
