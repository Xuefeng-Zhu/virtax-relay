"""The live latency veto and the Q02 report must use the same first-attempt precision."""

import pytest
from test_hub_performance import checked, trial

from scripts.hub_capture_health import request_pressure
from server.hub.pressure import latency_mode


def sample(current_us=26_292):
    data = trial()
    for run in data["runs"]:
        elapsed = 25_040 if run["mode"] == "baseline" else current_us
        for row in run["requests"]:
            row.update(reply_ms=row["sent_ms"] + elapsed // 1000, elapsed_us=elapsed)
    reference, current = data["runs"][:2]
    return data, dict(
        baseline=reference["requests"],
        current=current["requests"],
        planned_first=100,
        duration_ms=reference["duration_ms"],
        timeout_ms=data["spec"]["timeout_ms"],
    )


@pytest.mark.parametrize("extra", [0, 1])
def test_microsecond_threshold_in_report_and_live_veto(extra):
    # Multiplying binary floats 26.292 * 100 and 25.04 * 105 can reject exact equality.
    data, window = sample(26_292 + extra)
    metrics = request_pressure(window)
    assert metrics["baseline_p99_ms"] == 25.04
    assert metrics["current_p99_ms"] == (26_292 + extra) / 1000
    assert latency_mode(metrics) == (("pause", "latency_regression") if extra else ("normal", None))
    report = checked(data)
    assert report["gates"]["p99"] == report["verdict"] == ("failed" if extra else "passed")
    rolling = report["runs"][1]
    assert rolling["routes"]["orders"]["p99_ms"] == metrics["current_p99_ms"]
    assert rolling["requests"]["p99_delta_pct"] == pytest.approx(5 + 100 * extra / 25_040)


def test_missing_replies_remain_censored_and_retries_never_supply_precision():
    data, window = sample()
    rows = window["current"]
    rows[0].update(reply_ms=None, elapsed_us=100)
    rows.append(dict(id="0", attempt=2, route="health", sent_ms=500, reply_ms=501))
    assert request_pressure(window)["current_p99_ms"] == 26.292
    del rows[1]["elapsed_us"]
    rows[1]["reply_ms"] = None
    metrics = request_pressure(window)
    assert metrics["current_p99_ms"] is None and metrics["timeout_delta_pp"] == 2
    assert checked(data)["gates"]["timeouts"] == "failed"


@pytest.mark.parametrize("invalid", [None, True, -1, 26_292.0, 27_000])
def test_invalid_or_inconsistent_elapsed_is_not_silently_rounded(invalid):
    data, window = sample()
    window["current"][0]["elapsed_us"] = invalid
    with pytest.raises(ValueError):
        request_pressure(window)
    assert checked(data)["verdict"] == "unverified"


@pytest.mark.parametrize("count", [1, 100])
def test_mixed_first_reply_precision_within_or_across_runs(count):
    data, window = sample()
    for row in window["current"][:count]:
        del row["elapsed_us"]
    with pytest.raises(ValueError):
        request_pressure(window)
    assert checked(data)["verdict"] == "unverified"


def test_legacy_millisecond_windows():
    data, window = sample()
    for run in data["runs"]:
        for row in run["requests"]:
            del row["elapsed_us"]
    assert checked(data)["verdict"] == "passed"
    metrics = request_pressure(window)
    assert metrics["baseline_p99_ms"] == 25 and metrics["current_p99_ms"] == 26
    assert latency_mode(metrics) == ("normal", None)
