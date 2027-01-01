# server/hub/pressure.py
"""Fail-closed capture pressure decision."""

from fractions import Fraction
from math import isfinite


def _number(value):
    """Return the exact decimal value of a finite int or float, else None."""
    if type(value) is int:
        return Fraction(value)
    if type(value) is float and isfinite(value):
        return Fraction(repr(value))
    return None


def decide(sample, *, env_id, generation, now):
    """Return (mode, reason); reason is None only for normal."""
    if not isinstance(sample, dict):
        return "pause", "invalid_sample"
    environment, sample_generation = sample.get("environment_id"), sample.get("generation")
    if (
        type(environment) is not str
        or environment != env_id
        or type(sample_generation) is not int
        or sample_generation <= 0
        or type(generation) is not int
        or sample_generation != generation
    ):
        return "pause", "identity_mismatch"
    observed, clock = sample.get("observed_at"), _number(now)
    if type(observed) is not int or clock is None or not 0 <= clock - observed <= 10:
        return "pause", "stale_sample"
    if sample.get("segment_available") is not True:
        return "pause", "no_segment"
    disk = [sample.get(k) for k in ("available_bytes", "reserve_bytes", "capture_bound_bytes")]
    if any(type(value) is not int or value <= 0 for value in disk):
        return "pause", "invalid_capacity"
    available, reserve, bound = disk
    if available - reserve < bound:
        return "pause", "low_disk"
    baseline = _number(sample.get("baseline_p99_ms"))
    current = _number(sample.get("current_p99_ms"))
    delta = _number(sample.get("timeout_delta_pp"))
    p99_ok = baseline is not None and current is not None and baseline > 0 and current > 0
    if p99_ok and current > baseline * Fraction(105, 100):
        return "pause", "latency_regression"
    if delta is not None and delta > Fraction(1, 100):
        return "pause", "timeout_regression"
    if not p99_ok or delta is None:
        return "slow", "latency_unknown"
    if available - reserve < 2 * bound:
        return "slow", "limited_headroom"
    return "normal", None
