"""Offline 60 s, 5 GET/s timing diagnostic. Run python -m scripts.hub_capture_timing ROOT.

ROOT/{baseline,rolling}/run.json must be raw, matched measurements. Capture and
shared-ready wait are controller intervals, not measured guest pauses or disk IO.
The paired short runs never establish Q02.
"""

import argparse
import json
from pathlib import Path

from scripts import hub_performance as perf

DURATION = 60_000
RATE = 5
COUNT = DURATION * RATE // 1000
SLOTS = DURATION // perf.CADENCE
PHASES = ("capture", "wait_ready", "outside")


def _read(root, mode):
    run = json.loads((root / mode / "run.json").read_bytes(), object_pairs_hook=perf.unique_keys)
    spec = run["spec"]
    deadline = perf.integer(spec["timeout_ms"], 1)
    perf.integer(spec["point_deadline_ms"], 1)
    for key in ("hardware", "dataset", "mix", "sync_policy"):
        perf.name(spec[key])
    if (
        run["mode"] != mode
        or run["load"] not in ("normal", "degraded")
        or perf.integer(run["duration_ms"]) != DURATION
        or perf.integer(run["rate"]) != RATE
        or perf.integer(run["planned_requests"]) != COUNT
        or perf.integer(run["cadence_ms"]) != perf.CADENCE
        or perf.integer(spec[run["load"] + "_requests"]) != COUNT
        or run["alarms"]
        or run["forks"]
        or spec["mix"] != f"{RATE}/s GET /orders"
        or spec["critical_routes"] != ["GET /orders"]
        or sorted(spec["disks"]) != ["boot", "postgres", "redis"]
        or perf.fingerprint(spec) != run["spec_digest"]
        or perf.name(run["source"]) == perf.name(run["observer"])
        or not isinstance(run["snapshots"], list)
        or len(run["snapshots"]) != (0 if mode == "baseline" else SLOTS)
    ):
        raise ValueError(f"Invalid {mode} measurement plan")

    first, _ = perf.requests(run["requests"], DURATION, deadline)
    by_id = {r["id"]: r for r in first}
    if len(first) != COUNT:
        raise ValueError(f"Incomplete {mode} first attempts")
    for i in range(COUNT):
        row = by_id[f"r{i}"]
        sent, reply = row["sent_ms"], row["reply_ms"]
        elapsed = perf.integer(row["elapsed_us"]) // 1000
        if (
            row["route"] != "GET /orders"
            or perf.integer(row["scheduled_ms"]) != i * 1000 // RATE
            or perf.integer(row["lag_ms"]) != sent - row["scheduled_ms"]
            or row["timeout"] is not (reply is None or elapsed >= deadline)
            or (reply is not None and (reply != sent + elapsed or row["dataset_ok"] is not True))
        ):
            raise ValueError(f"Inconsistent {mode} first attempt r{i}")
    return run, by_id


def _slots(run, first):
    coverage, _ = perf.captures(run, run["spec"], first)
    windows = []
    details = []
    previous = 0
    for i, row in enumerate(run["snapshots"]):
        target = i * perf.CADENCE
        checked = perf.integer(row["checked_ms"], max(previous, target))
        if (
            row["kind"] != "scheduled"
            or perf.integer(row["slot"]) != i
            or perf.integer(row["scheduled_ms"]) != target
        ):
            raise ValueError("Invalid rolling slot grid")
        info = dict(
            slot=i, status=row["status"], reason=row.get("reason"), checked_lag_ms=checked - target
        )
        details.append(info)
        previous = checked
        if "pool_ms" in row:
            previous = perf.integer(row["pool_ms"], checked)
            info.update(
                pool_query_ms=previous - checked,
                used_bytes=perf.integer(row["used_bytes"]),
                free_bytes=row["free_bytes"],
            )
            if type(row["free_bytes"]) is not int:
                raise ValueError("Invalid pool measurement")
        if row["status"] == "skipped":
            reason = (
                "backlog"
                if checked >= target + perf.CADENCE
                else ("pool_delay" if previous >= target + perf.CADENCE else "capacity")
            )
            if (
                row["reason"] != reason
                or ("pool_ms" in row) != (reason != "backlog")
                or any(k in row for k in ("start_ms", "capture_from_ms", "capture_to_ms", "ready_ms"))
            ):
                raise ValueError("Invalid skipped slot")
            continue
        if (
            row["status"] != "ready"
            or "pool_ms" not in row
            or row["source"] != run["source"]
            or sorted(row["disks"]) != sorted(run["spec"]["disks"])
            or row["storage_ok"] is not True
        ):
            raise ValueError("Incomplete capture timings")
        start = perf.integer(row["start_ms"], previous)
        low, high, ready = row["capture_from_ms"], row["capture_to_ms"], row["ready_ms"]
        previous = perf.integer(row.get("retired_ms", ready), ready)
        info.update(
            start_lag_ms=start - target,
            capture_from_ms=low,
            capture_ms=high - low,
            wait_ready_ms=ready - high,
            ready_lag_ms=ready - target,
            overrun_ms=max(0, ready - target - perf.CADENCE),
        )
        if "retired_ms" in row:
            info["retire_ms"] = previous - ready
        windows.extend(((low, high, i, "capture"), (high, ready, i, "wait_ready")))

    # Count a send once, even if the request spans several phases or a Point
    # overruns later slots. Track outstanding calls separately at each boundary.
    phases = {key: [] for key in PHASES}
    slots = [{key: [] for key in PHASES} for _ in details]
    for row in first:
        sent = row["sent_ms"]
        i, phase = next(
            ((i, phase) for low, high, i, phase in windows if low <= sent < high),
            (sent // perf.CADENCE, "outside"),
        )
        slots[i][phase].append(row)
        phases[phase].append(row)
    deadline = run["spec"]["timeout_ms"]
    for info, groups in zip(details, slots):
        info["arrivals"] = {}
        for key, rows in groups.items():
            if rows:
                stats = perf.latency(rows, deadline)
                info["arrivals"][key] = {
                    k: stats[k] for k in ("first", "p99_ms", "p99_lower_ms", "timeouts")
                }
    for low, high, i, phase in windows:
        if high > low:
            details[i][phase + "_in_flight_at_start"] = sum(
                r["sent_ms"] < low and (low - r["sent_ms"]) * 1000 < r["elapsed_us"] for r in first
            )
    return coverage, phases, details


def after_first_ready(first, snapshots, paired):
    """Secondary matched sample only, after the first validated ready timestamp."""
    skipped = 0
    for snapshot in snapshots:
        if snapshot["status"] == "skipped":
            skipped += 1
            continue
        # Integer milliseconds: a tie cannot be ordered, so exclude it.
        rows = [row for row in first if row["sent_ms"] > snapshot["ready_ms"]]
        return {
            "slot": snapshot["slot"],
            "ready_ms": snapshot["ready_ms"],
            "skipped_before": skipped,
            "excluded": len(first) - len(rows),
            **paired(rows),
        }
    return None


def analyze(root):
    baseline, reference = _read(root, "baseline")
    rolling, current = _read(root, "rolling")
    if any(
        baseline.get(key) != rolling.get(key)
        for key in ("load", "source", "source_worker", "observer", "spec_digest")
    ):
        raise ValueError("Mismatched measurement pair")
    deadline = rolling["spec"]["timeout_ms"]

    def paired(rows):
        if not rows:
            return {"baseline": {"first": 0}, "rolling": {"first": 0}}
        base = perf.latency([reference[r["id"]] for r in rows], deadline)
        measured = perf.latency(rows, deadline)
        perf.compare(measured, base)
        measured["max_send_lag_ms"] = max(r["lag_ms"] for r in rows)
        return {"baseline": base, "rolling": measured}

    first = list(current.values())
    coverage, phases, details = _slots(rolling, first)
    return {
        "Q02": "unverified",
        "load": rolling["load"],
        "spec_digest": rolling["spec_digest"],
        "observed_captures": len(coverage["captures"]),
        "diagnostic": "Matched sends only. Controller timings do not establish physical causation."
        if coverage["captures"]
        else "No capture observed. This pair cannot show capture overhead.",
        "timeout_ms": deadline,
        **paired(first),
        "after_first_ready": after_first_ready(first, rolling["snapshots"], paired),
        "phases": {key: paired(rows) for key, rows in phases.items()},
        "points": coverage,
        "slots": details,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    try:
        result = analyze(args.root)
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        print(json.dumps({"Q02": "unverified", "error": f"Invalid or missing evidence: {exc}"}))
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
