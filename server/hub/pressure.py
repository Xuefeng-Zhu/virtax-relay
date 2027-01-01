# server/hub/pressure.py
"""Fail-closed capture pressure decision."""

from fractions import Fraction
from math import isfinite

from .identity import audit, require


class Skipped(Exception):
    """Admission was refused before the platform received a capture request."""


def before_cut(database, op):
    """Check again after queueing and after any slow VM and disk inspections."""
    intent = op["intent"]
    if not intent.get("watch_pressure"):
        return
    with database.connect() as db:
        row = db.execute(
            """SELECT m.*, floor(extract(epoch FROM clock_timestamp()))::bigint AS now,
                e.status,e.revision_id,e.generation AS writer_generation
            FROM hub_monitor m JOIN hub_environment e ON e.id=m.environment_id
            WHERE m.environment_id=%s AND e.project_id=%s AND e.kind='production'""",
            (op["environment_id"], op["project_id"]),
        ).fetchone()
    if (
        not row
        or row["status"] != "ready"
        or row["revision_id"] != intent["revision_id"]
        or row["writer_generation"] != op["generation"]
        or row["generation"] != op["generation"]
    ):
        raise Skipped("writer_changed")
    now = row["now"]
    if intent["kind"] == "scheduled":
        slot = intent["slot"]
        if not 0 <= now - slot < 10:
            raise Skipped("expired_slot")
        if row["capture_mode"] == "slow" and slot % 60:
            raise Skipped("reduced_cadence")
    if row["capture_mode"] not in ("normal", "slow"):
        raise Skipped("paused")
    if row["sampled_at"] is None or not 0 <= now - row["sampled_at"] <= 10:
        raise Skipped("stale_sample")


def record_skip(db, op, reason):
    """Only a confirmed pre-dispatch refusal allows a new incident attempt."""
    oid, pid = op["id"], op["project_id"]
    require(op["kind"] == "capture" and op["status"] == "running" and op["intent"]["watch_pressure"])
    iid = op["intent"].get("incident_id")
    require(
        db.execute(
            """UPDATE hub_capture SET incident_id=NULL WHERE operation_id=%s AND environment_id=%s
        AND incident_id IS NOT DISTINCT FROM %s AND point_id IS NULL RETURNING slot""",
            (oid, op["environment_id"], iid),
        ).fetchone()
    )
    if iid:
        require(
            db.execute(
                """UPDATE hub_outbox SET status='queued' WHERE project_id=%s AND incident_id=%s
            AND action='capture' AND operation_id=%s AND status='dispatched' RETURNING request_key""",
                (pid, iid, oid),
            ).fetchone()
        )
    db.execute("UPDATE hub_operation SET status='denied' WHERE id=%s", (oid,))
    audit(db, op["actor_id"], pid, "capture.skipped", oid, reason=reason)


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
    if not sample:
        return "pause", "missing_sample"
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
    mode, reason = latency_mode(sample)
    if mode != "normal":
        return mode, reason
    if available - reserve < 2 * bound:
        return "slow", "limited_headroom"
    return "normal", None


def latency_mode(sample):
    """Latency veto only. Dispatch still requires placement, capacity and freshness checks."""
    baseline = _number(sample.get("baseline_p99_ms"))
    current = _number(sample.get("current_p99_ms"))
    delta = _number(sample.get("timeout_delta_pp"))
    p99_ok = baseline is not None and current is not None and baseline > 0 and current > 0
    if p99_ok and current > baseline * Fraction(105, 100):
        return "pause", "latency_regression"
    if delta is not None and delta > Fraction(1, 100):
        return "pause", "timeout_regression"
    if sample.get("mix_matched", True) is not True:
        return "pause", "request_mix_changed"
    if not p99_ok or delta is None:
        return "slow", "latency_unknown"
    return "normal", None
