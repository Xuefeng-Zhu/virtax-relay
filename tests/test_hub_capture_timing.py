"""Raw controller clocks only, no running guests or infrastructure."""

import json
import sys

import pytest

from scripts import hub_capture_timing as timing
from scripts.hub_performance import fingerprint

DISKS = ["boot", "postgres", "redis"]


def request(index, elapsed=20, lag=0):
    scheduled = index * 200
    sent = scheduled + lag
    return dict(
        id=f"r{index}",
        attempt=1,
        route="GET /orders",
        scheduled_ms=scheduled,
        sent_ms=sent,
        lag_ms=lag,
        reply_ms=sent + elapsed,
        elapsed_us=elapsed * 1000,
        timeout=elapsed >= 3000,
        dataset_ok=True,
    )


def slot(index):
    target = index * 10_000
    return dict(
        kind="scheduled",
        status="ready",
        slot=index,
        scheduled_ms=target,
        checked_ms=target + 10,
        pool_ms=target + 40,
        used_bytes=100,
        free_bytes=1 << 32,
        start_ms=target + 50,
        capture_from_ms=target + 200,
        capture_to_ms=target + 600,
        ready_ms=target + 1000,
        source="writer",
        point_id=f"p{index}",
        disks=DISKS,
        storage_ok=True,
    )


@pytest.fixture
def pair(tmp_path):
    spec = dict(
        hardware="cluster",
        dataset="orders",
        mix="5/s GET /orders",
        sync_policy="synchronous",
        critical_routes=["GET /orders"],
        normal_requests=300,
        disks=DISKS,
        timeout_ms=3000,
        point_deadline_ms=30_000,
    )
    for mode in ("baseline", "rolling"):
        folder = tmp_path / mode
        folder.mkdir()
        data = dict(
            mode=mode,
            load="normal",
            source="writer",
            observer="reader",
            duration_ms=60_000,
            cadence_ms=10_000,
            rate=5,
            alarms=[],
            forks=[],
            planned_requests=300,
            requests=[request(i) for i in range(300)],
            snapshots=[slot(i) for i in range(6)] if mode == "rolling" else [],
            spec=spec,
            spec_digest=fingerprint(spec),
        )
        (folder / "run.json").write_text(json.dumps(data))
    return data


def save(root, data):
    (root / "rolling" / "run.json").write_text(json.dumps(data))


def test_diagnostic_is_independent_of_overall_result(tmp_path, pair):
    result = timing.analyze(tmp_path)
    diagnostic = result["after_first_ready"]

    assert diagnostic["slot"] == 0
    assert diagnostic["skipped_before"] == 0
    assert diagnostic["excluded"] == 6
    assert diagnostic["rolling"]["first"] == 294
    assert diagnostic["baseline"]["first"] == 294
    assert result["rolling"]["first"] == 300
    assert result["baseline"]["first"] == 300
    assert result["Q02"] == "unverified"


def test_diagnostic_excludes_request_at_ready_ms(tmp_path, pair):
    pair["snapshots"][0]["ready_ms"] = 1200
    save(tmp_path, pair)

    diagnostic = timing.analyze(tmp_path)["after_first_ready"]

    assert diagnostic["excluded"] == 7
    assert diagnostic["rolling"]["first"] == 293
    assert diagnostic["baseline"]["first"] == 293


def test_helper_counts_only_skips_before_first_ready():
    rows = [{"id": str(t), "sent_ms": t} for t in (20999, 21000, 21001)]
    skipped = [
        {"slot": 0, "status": "skipped"},
        {"slot": 1, "status": "skipped"},
    ]
    snapshots = skipped + [
        {"slot": 2, "status": "ready", "ready_ms": 21000},
        {"slot": 3, "status": "skipped"},
        {"slot": 4, "status": "ready", "ready_ms": 41000},
    ]

    def paired(selected):
        return {"ids": [row["id"] for row in selected]}

    assert timing.after_first_ready(rows, snapshots, paired) == {
        "slot": 2,
        "ready_ms": 21000,
        "skipped_before": 2,
        "excluded": 2,
        "ids": ["21001"],
    }
    assert timing.after_first_ready(rows, skipped, paired) is None
    assert timing.after_first_ready(rows, [], paired) is None


def test_pairs_first_attempts_and_partitions_actual_sends(tmp_path, pair):
    rows = pair["requests"]
    rows[0] = request(0, 700)  # Outside, still outstanding on both boundaries
    rows[1] = request(1, 500)  # First instant of capture
    rows[2] = request(2, 200, lag=200)  # Sent at first instant of wait
    rows[3] = request(3, 100)
    rows.append(dict(request(1, 5000), attempt=2))
    save(tmp_path, pair)
    result = timing.analyze(tmp_path)
    assert result["Q02"] == "unverified"
    assert result["baseline"]["p99_ms"] == 20
    assert result["rolling"]["p99_ms"] == 100
    assert result["rolling"]["p99_delta_pct"] == 400
    assert result["rolling"]["timeouts"] == 0
    assert result["rolling"]["max_send_lag_ms"] == 200
    assert {phase: stats["rolling"]["first"] for phase, stats in result["phases"].items()} == {
        "capture": 11,
        "wait_ready": 13,
        "outside": 276,
    }
    first = result["slots"][0]
    assert first["pool_query_ms"] == 30
    assert (first["capture_ms"], first["wait_ready_ms"]) == (400, 400)
    assert first["capture_in_flight_at_start"] == 1
    assert first["wait_ready_in_flight_at_start"] == 2
    assert first["arrivals"]["wait_ready"]["p99_ms"] == 200
    assert first["arrivals"]["outside"]["p99_ms"] == 700


def test_censor_missing_replies_and_count_late_replies(tmp_path, pair):
    rows = pair["requests"]
    for i in (1, 2, 51, 52):
        rows[i] = dict(request(i, 3000), reply_ms=None, error="TimeoutError")
    rows[3] = request(3, 3001)
    save(tmp_path, pair)
    result = timing.analyze(tmp_path)
    stats = result["rolling"]
    assert (stats["no_reply"], stats["timeouts"]) == (4, 5)
    assert stats["p99_ms"] is None and stats["p99_upper_ms"] is None
    assert stats["p99_lower_ms"] == 3000 and "p99_delta_pct" not in stats
    assert result["phases"]["capture"]["rolling"]["timeouts"] == 4
    assert result["phases"]["wait_ready"]["rolling"]["p99_ms"] == 3001


def test_slow_shared_readiness_overruns_two_slots(tmp_path, pair):
    slots = pair["snapshots"]
    slots[0].update(ready_ms=31_000, reason="late_ready", retired_ms=31_020)
    for i in (1, 2):
        slots[i] = dict(
            kind="scheduled",
            slot=i,
            scheduled_ms=i * 10_000,
            checked_ms=31_020,
            status="skipped",
            reason="backlog",
        )
    slots[3].update(
        checked_ms=31_025,
        pool_ms=31_030,
        start_ms=31_050,
        capture_from_ms=31_100,
        capture_to_ms=31_200,
        ready_ms=31_300,
    )
    save(tmp_path, pair)
    result = timing.analyze(tmp_path)
    assert result["points"]["missing_slots"] == [0, 1, 2]
    assert result["slots"][0]["overrun_ms"] == 21_000
    assert result["slots"][0]["retire_ms"] == 20
    assert result["slots"][0]["arrivals"]["wait_ready"]["first"] == 152
    assert result["slots"][1]["arrivals"] == {}
    assert sum(x["rolling"]["first"] for x in result["phases"].values()) == 300


def test_no_capture_is_explicit(tmp_path, pair):
    pair["snapshots"] = [
        dict(
            kind="scheduled",
            slot=i,
            scheduled_ms=i * 10_000,
            checked_ms=i * 10_000,
            pool_ms=i * 10_000 + 20,
            free_bytes=0,
            used_bytes=100,
            status="skipped",
            reason="capacity",
        )
        for i in range(6)
    ]
    save(tmp_path, pair)
    result = timing.analyze(tmp_path)
    assert result["observed_captures"] == 0
    assert result["after_first_ready"] is None
    assert result["phases"]["outside"]["rolling"]["first"] == 300
    assert result["points"]["missing_slots"] == list(range(6))
    assert "No capture observed" in result["diagnostic"]


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda r: r["requests"].pop(),
        lambda r: r["requests"][3].update(id="r4"),
        lambda r: r["requests"][3].update(timeout=True),
        lambda r: r["requests"][3].update(dataset_ok=False),
        lambda r: r["snapshots"].pop(),
        lambda r: r["snapshots"][0].update(ready_ms=199),
        lambda r: r["snapshots"][0].update(ready_ms=11_000),
        lambda r: r["snapshots"][0].update(source="other"),
        lambda r: r["snapshots"][0].update(storage_ok=False),
        lambda r: r["snapshots"][1].update(slot=0),
        lambda r: r.update(source="other"),
        lambda r: r.update(mode="diagnostic-rolling"),
        lambda r: r["spec"].update(timeout_ms=1),
    ],
)
def test_reject_invalid_or_unmatched_raw_attempts(tmp_path, pair, corrupt):
    corrupt(pair)
    save(tmp_path, pair)
    with pytest.raises(ValueError):
        timing.analyze(tmp_path)


@pytest.mark.parametrize("data", [None, "{", '{"mode":"rolling","mode":"rolling"}', "null"])
def test_cli_fails_closed(tmp_path, pair, monkeypatch, capsys, data):
    path = tmp_path / "rolling" / "run.json"
    if data is None:
        path.unlink()
    else:
        path.write_text(data)
    monkeypatch.setattr(sys, "argv", ["hub_capture_timing", str(tmp_path)])
    assert timing.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result["Q02"] == "unverified" and "error" in result
