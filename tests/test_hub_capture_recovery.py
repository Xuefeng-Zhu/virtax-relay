import pytest

from server.hub.pressure import recovery, scheduled_allowed


def test_second_check_fences_minute_slot_even_if_current_health_is_good():
    assert not scheduled_allowed(990, None, 1080, 1080)
    assert not scheduled_allowed(990, 1021, 1082, 1080)
    assert not scheduled_allowed(990, 1000, 1079, 1080)
    assert scheduled_allowed(990, 1020, 1080, 1080)


def row(**changes):
    return {
        "generation": 1,
        "latency_veto_at": 990,
        "healthy_since": 1000,
        "sampled_at": 1085,
        **changes,
    }


def point(**changes):
    return {
        "kind": "scheduled",
        "ready": True,
        "verified": True,
        "generation": 1,
        "slot": 1080,
        "at": 1085,
        **changes,
    }


def run(last, sampled=1090, mode="normal", reason=None, points=(), generation=1):
    return recovery(last, generation, sampled, mode, reason, list(points))


@pytest.mark.parametrize("last", [None, {}, {"generation": 1}])
def test_no_veto(last):
    assert run(last) == (None, None, None)


@pytest.mark.parametrize("reason", ["latency_regression", "timeout_regression"])
def test_regression_latches(reason):
    assert run(None, mode="pause", reason=reason) == (1090, None, "quiet")
    assert run(row(), mode="pause", reason=reason) == (1090, None, "quiet")


def test_old_regression_does_not_move_veto_back():
    result = run(row(), 900, "pause", "latency_regression")
    assert result == (990, None, "quiet")


def test_other_pause_does_not_latch():
    assert run(None, mode="pause", reason="other") == (None, None, None)


def test_generation_change():
    assert run(row(), generation=2) == (None, None, None)
    result = run(row(), mode="pause", reason="timeout_regression", generation=2)
    assert result == (1090, None, "quiet")


@pytest.mark.parametrize(
    "sampled,mode",
    [(None, "normal"), (1090, "slow"), (1090, "pause"), (1080, "normal")],
)
def test_broken_streak_keeps_veto(sampled, mode):
    assert run(row(), sampled, mode, points=[point()]) == (990, None, "quiet")


def test_first_healthy_must_follow_veto():
    last = row(healthy_since=None, sampled_at=None)
    assert run(last, 990) == (990, None, "quiet")
    assert run(last, 991) == (990, 991, "quiet")


def test_gap_restarts_streak():
    assert run(row(), 1096, points=[point()]) == (990, 1096, "quiet")


def test_missing_previous_sample_restarts_streak():
    assert run(row(sampled_at=None)) == (990, 1090, "quiet")


def test_repeated_sample_does_not_advance():
    last = row(sampled_at=1050)
    assert run(last, 1050) == (990, 1000, "quiet")
    assert run(row(healthy_since=None), 1085) == (990, None, "quiet")


def test_continuous_minute_enters_probe():
    assert run(row(sampled_at=1049), 1059) == (990, 1000, "quiet")
    assert run(row(sampled_at=1050), 1060) == (990, 1000, "probe")


def test_full_streak_from_latch():
    state = row(latency_veto_at=999, healthy_since=None, sampled_at=999)
    for t in range(1000, 1061, 10):
        veto, healthy, phase = run(state, t)
        state = row(latency_veto_at=veto, healthy_since=healthy, sampled_at=t)
    assert (veto, healthy, phase) == (999, 1000, "probe")


def test_verified_scheduled_point_clears():
    assert run(row(), 1094, points=[point()]) == (990, 1000, "probe")
    assert run(row(), 1095, points=[point()]) == (None, None, None)


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "incident"},
        {"kind": "manual"},
        {"current_schedule": False},
        {"current_schedule": None},
        {"ready": False},
        {"verified": False},
        {"generation": 2},
        {"slot": None},
        {"at": None},
        {"slot": 1081},
        {"slot": 1020, "at": 1021},
        {"at": 1079},
        {"at": 1090},
    ],
)
def test_invalid_point_stays_in_probe(changes):
    result = run(row(), points=[point(**changes)])
    assert result == (990, 1000, "probe")


def test_current_sample_must_be_10s_after_cut():
    last = row(sampled_at=1085)
    early = point(slot=1080, at=1080)
    assert run(last, 1089, points=[early]) == (990, 1000, "probe")
    assert run(last, 1090, points=[early]) == (None, None, None)
