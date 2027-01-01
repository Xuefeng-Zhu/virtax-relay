"""Q02 offline analysis of independently recorded trials. No provider calls."""

import argparse
import hashlib
import json
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

MODES = ("baseline", "rolling", "alert", "fork")
CADENCE = 10_000
TARGETS = {"postgres", "redis", "storage", "queue", "control"}
PROBES = {"startup", "connection", "schedule", "retry", "replay_miss"}
CHANNELS = TARGETS | {"requests", "snapshots", "receiver", "egress", "copy"}
GATES = ("p99", "timeouts", "coverage", "production_writes", "external_effects", "postgres")


@dataclass(frozen=True)
class Sampling:
    min_first: int = 10_000
    min_seconds: int = 3600
    repeats: int = 2

    def __post_init__(self):
        for value in vars(self).values():
            integer(value, 1)


def integer(value, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError("Expected an integer >= " + str(minimum))
    return value


def name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a nonempty identifier")
    return value


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(data).hexdigest()


def continuous(ranges, end):
    """Coverage starts before the trial. Do not infer silence from missing events."""
    through = -1
    for start, stop in sorted(ranges):
        if type(start) is not int or type(stop) is not int or start > through or stop <= start:
            return False
        through = max(through, stop)
    return through >= end


def requests(rows, duration, deadline):
    unique = {}
    groups = defaultdict(list)
    latest = duration + deadline
    for row in rows:
        identity = (name(row["id"]), integer(row["attempt"], 1))
        if identity in unique:
            raise ValueError("Duplicate request attempt")
        sent, replied = integer(row["sent_ms"]), row["reply_ms"]
        if replied is not None:
            latest = max(latest, integer(replied, sent))
        if identity[1] == 1 and sent >= duration:
            raise ValueError("First request outside measurement window")
        latest = max(latest, sent + deadline)
        unique[identity] = row
        groups[identity[0]].append(identity[1])
    first = []
    for rid, attempts in groups.items():
        if sorted(attempts) != list(range(1, len(attempts) + 1)):
            raise ValueError("Missing first request or retry")
        initial = unique[rid, 1]
        previous = initial["sent_ms"]
        for attempt in sorted(attempts):
            row = unique[rid, attempt]
            if row["route"] != initial["route"] or row["sent_ms"] < previous:
                raise ValueError("Inconsistent retry identity or ordering")
            previous = row["sent_ms"]
        first.append(initial)
    if not first:
        raise ValueError("Missing initial requests")
    return first, latest


def latency(rows, deadline):
    """Nearest rank. No reply is censored at deadline, not a zero-latency success."""
    times, kinds = [], set()
    for row in rows:
        precise = "elapsed_us" in row
        elapsed = integer(row["elapsed_us"]) if precise else None
        if row["reply_ms"] is None:
            continue
        delta = row["reply_ms"] - row["sent_ms"]
        if precise and elapsed // 1000 != delta:
            raise ValueError("elapsed_us disagrees with millisecond timestamps")
        kinds.add("us" if precise else "ms")
        times.append(elapsed if precise else delta * 1000)
    if len(kinds) > 1:
        raise ValueError("Mixed precision in first replies")
    times.sort()
    missing = len(rows) - len(times)
    index = (99 * len(rows) - 1) // 100
    limit = deadline * 1000
    lower = sorted(times + [limit] * missing)[index]
    upper = times[index] if index < len(times) else None
    timeouts = missing + sum(v >= limit for v in times)

    def milliseconds(us):
        return us // 1000 if us % 1000 == 0 else us / 1000

    return {
        "first": len(rows),
        "no_reply": missing,
        "timeouts": timeouts,
        "timeout_pct": 100 * timeouts / len(rows),
        "precision": next(iter(kinds), None),
        "p99_us": lower if lower == upper else None,
        "p99_ms": milliseconds(lower) if lower == upper else None,
        "p99_lower_ms": milliseconds(lower),
        "p99_upper_ms": milliseconds(upper) if upper is not None else None,
    }


def compare(current, baseline):
    if len({current["precision"], baseline["precision"]} - {None}) > 1:
        raise ValueError("Cannot compare first replies at different precisions")
    difference = Fraction(current["timeouts"], current["first"]) - Fraction(
        baseline["timeouts"], baseline["first"]
    )
    current["timeout_delta_pp"] = float(100 * difference)
    if current["p99_us"] is not None and baseline["p99_us"]:
        current["p99_delta_pct"] = float(100 * (Fraction(current["p99_us"], baseline["p99_us"]) - 1))
    return difference


def captures(run, spec, first):
    duration = run["duration_ms"]
    enabled = run["mode"] != "baseline"
    cadence = integer(run.get("cadence_ms", CADENCE), 1)
    if run["load"] == "normal" and cadence != CADENCE:
        raise ValueError("Normal snapshot cadence must be ten seconds")
    grid = (duration + cadence - 1) // cadence
    ready, windows, accepted, ids = [], [], {}, set()
    replies = sorted(r["reply_ms"] for r in first if r["reply_ms"] is not None)
    horizon = duration + spec["point_deadline_ms"]
    gaps = [0, *replies, max(duration, replies[-1] if replies else 0)]
    counts = Counter()
    for row in run["snapshots"]:
        kind, status = row["kind"], row["status"]
        if kind not in ("scheduled", "alert") or status not in ("ready", "failed", "skipped", "pending"):
            raise ValueError("Unknown capture type or status")
        counts[kind + "_" + status] += 1
        if status != "ready":
            continue
        key = name(row["point_id"])
        if key in ids:
            raise ValueError("Reused Point identity")
        ids.add(key)
        start = integer(row["start_ms"])
        low = integer(row["capture_from_ms"], start)
        high = integer(row["capture_to_ms"], low)
        end = integer(row["ready_ms"], high)
        horizon = max(horizon, end)
        valid = (
            start < duration
            and end - start <= spec["point_deadline_ms"]
            and row["source"] == run["source"]
            and row["storage_ok"] is True
            and sorted(row["disks"]) == sorted(spec["disks"])
        )
        slot = None
        if kind == "scheduled":
            slot = integer(row["slot"])
            valid = valid and slot == start // cadence
            if valid:
                accepted[slot] = min(start, accepted.get(slot, start))
        left, right = max(0, bisect_left(gaps, low) - 1), bisect_right(gaps, high)
        nearby = gaps[left : right + 1]
        windows.append(
            {
                "kind": kind,
                "point_id": key,
                "slot": slot,
                "valid": valid,
                "capture_ms": [low, high],
                "ready_after_ms": end - start,
                "max_response_gap_ms": max((b - a for a, b in zip(nearby, nearby[1:])), default=None),
            }
        )
        if valid:
            ready.append(end - start)
    missing = [i for i in range(grid) if i not in accepted]
    boundaries = [-1, *sorted(accepted), grid]
    starts = [0, *sorted(accepted.values()), duration]
    return {
        "cadence_ms": cadence if enabled else None,
        "planned": grid if enabled else 0,
        "valid": len(accepted),
        "missing_slots": missing if enabled else [],
        "coverage_pct": 100 * len(accepted) / grid if enabled else None,
        "max_missed_slots": max(b - a - 1 for a, b in zip(boundaries, boundaries[1:]))
        if enabled
        else None,
        "max_capture_gap_ms": max(b - a for a, b in zip(starts, starts[1:])) if enabled else None,
        "max_ready_ms": max(ready, default=None),
        "counts": dict(counts),
        "captures": windows,
    }, horizon


def isolation(run, measured, unknown, failed):
    writes, effects, blocked = 0, 0, 0
    probes = set()
    for event in run["writes"]:
        if event["target"] not in TARGETS or event["result"] not in ("committed", "blocked"):
            unknown.append("Unresolved production audit entry")
        writes += event["result"] == "committed"
        blocked += event["result"] == "blocked"
    for event in run["probes"]:
        probes.add(event["scenario"])
        if (
            event["inside"] != "synthetic"
            or event["egress"] not in ("blocked", "test_sink", "external")
            or event["receiver"] not in ("none", "test_sink", "effect")
        ):
            unknown.append("Unresolved external observation")
        if (event["egress"] == "test_sink") != (event["receiver"] == "test_sink"):
            unknown.append("Inconsistent receiver and egress observations")
        effects += event["receiver"] == "effect"
        if event["egress"] == "external" and event["receiver"] != "effect":
            unknown.append("Unaccounted external egress")
    if run["mode"] in ("alert", "fork") or run["forks"]:
        if not PROBES.issubset(probes):
            unknown.append("Missing synthetic side-effect probe")
        intervals = sorted(
            (integer(f["start_ms"]), integer(f["ready_ms"], f["start_ms"] + 1)) for f in run["forks"]
        )
        if run["mode"] == "fork" and not any(
            start < end for (_, end), (start, _) in zip(intervals, intervals[1:])
        ):
            unknown.append("No concurrent Forks")
        if len({name(f["id"]) for f in run["forks"]}) != len(intervals):
            unknown.append("Duplicate Fork identity")
        if any(start >= run["duration_ms"] for start, _ in intervals):
            unknown.append("Fork outside load window")
    measured.update(production_writes=writes, blocked_writes=blocked, external_effects=effects)
    if writes:
        failed.add("production_writes")
    if effects:
        failed.add("external_effects")


def postgres(trial, witness, unknown, failed):
    power = trial["failover"]
    cut = integer(power["cut_ms"])
    takeover = integer(power["takeover_ms"], cut)
    restored = integer(power["service_restored_ms"], takeover)
    if not power["confirmed"] or not power["new_commits"]:
        unknown.append("Missing acknowledged transactions or new commit")
        return None
    live = {}
    for row in power["recovered"]:
        key = name(row["id"])
        if key in live:
            raise ValueError("Ambiguous recovered transaction")
        live[key] = name(row["digest"])
    seen, lost = set(), []
    for row in power["confirmed"]:
        key = name(row["id"])
        if key in seen or integer(row["ack_ms"]) > cut:
            raise ValueError("Duplicate or post-cut pre-failure acknowledgement")
        seen.add(key)
        if live.get(key) != name(row["digest"]):
            lost.append(key)
    first = min(power["new_commits"], key=lambda r: integer(r["ack_ms"], takeover))
    if sum(row["ack_ms"] == first["ack_ms"] for row in power["new_commits"]) != 1:
        unknown.append("Ambiguous first post-takeover acknowledgement")
    if (
        not continuous(power["observer"], max(restored, first["ack_ms"]))
        or power["audit_complete"] is not True
    ):
        unknown.append("Interrupted failover observation")
    if witness:
        for key in ("powered_off_host", "new_primary_host", "sync_peer_host"):
            if power[key] != witness.get(key):
                unknown.append("Host receipt mismatch")
    hosts = [name(power[k]) for k in ("powered_off_host", "new_primary_host", "sync_peer_host")]
    if hosts[0] not in {r["source"] for r in trial["runs"] if r["load"] == "normal"}:
        unknown.append("Fault trial not tied to measured production host")
    if not isinstance(power["timed_out"], list) or power["redis_gap"] is None:
        unknown.append("Missing unresolved transaction or Redis gap inventory")
    if power["power_removed"] is not True or power["fenced"] is not True or len(set(hosts)) != 3:
        unknown.append("Physical loss, fencing or fresh sync peer not proven")
    synchronized = (
        first["cross_host_sync"] is True
        and first["host"] == hosts[1]
        and first["sync_host"] == hosts[2]
        and first["host"] != first["sync_host"]
        and name(first["digest"]) == first["peer_digest"]
        and name(first["id"]) not in seen
    )
    if lost or not synchronized:
        failed.add("postgres")
    return {
        "confirmed": len(seen),
        "lost_or_changed": lost,
        "timed_out": power["timed_out"],
        "first_commit": first["id"],
        "first_cross_host_sync": synchronized,
        "redis_gap": power["redis_gap"],
        "takeover_ms": takeover - cut,
        "recovery_ms": restored - cut,
    }


def analyze(data, receipts=None, sampling=Sampling(), expected_revision=None):
    report = {"sampling": vars(sampling), "runs": [], "unverified": [], "gates": {}}
    unknown, failed = report["unverified"], set()
    try:
        trial = name(data["trial_id"])
        revision = name(data["revision"])
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Expected full Git revision")
        if expected_revision is not None and revision != expected_revision:
            unknown.append("Trial and candidate revision differ")
        report.update(trial_id=trial, revision=revision, sha256=fingerprint(data))
        receipt = receipts or {}
        if (
            receipt.get("trial_id") != trial
            or receipt.get("scope") != "physical"
            or receipt.get("revision") != revision
            or receipt.get("sha256") != report["sha256"]
            or not receipt.get("source_ref")
        ):
            unknown.append("Missing or unbound physical receipt")
        spec = data["spec"]
        for key in ("hardware", "dataset", "mix", "sync_policy"):
            name(spec[key])
        integer(spec["point_deadline_ms"], 1)
        deadline = integer(spec["timeout_ms"], 1)
        critical = set(spec["critical_routes"])
        if not critical or not spec["disks"] or len(set(spec["disks"])) != len(spec["disks"]):
            raise ValueError("Missing route mix or disk inventory")
        groups, ids = defaultdict(list), set()
        prior_end = -1
        for run in data["runs"]:
            rid, mode, load = name(run["id"]), run["mode"], run["load"]
            if mode not in MODES or load not in ("normal", "peak") or rid in ids:
                raise ValueError("Unknown scenario or repeated run")
            ids.add(rid)
            start = integer(run["start_ms"])
            duration = integer(run["duration_ms"], 1)
            if start < prior_end or run["spec_digest"] != fingerprint(spec):
                unknown.append(rid + ": changed settings or overlapping runs")
            prior_end = start + duration
            measure = {"id": rid, "mode": mode, "load": load, "duration_ms": duration}
            report["runs"].append(measure)
            first, last = requests(run["requests"], duration, deadline)
            total = latency(first, deadline)
            routes = defaultdict(list)
            for item in first:
                routes[name(item["route"])].append(item)
            breakdown = {k: latency(v, deadline) for k, v in routes.items()}
            expected = integer(spec[load + "_requests"], 1)
            if len(first) != expected or not critical.issubset(routes):
                unknown.append(rid + ": request denominator or critical route missing")
            if len(first) < sampling.min_first or duration < sampling.min_seconds * 1000:
                unknown.append(rid + ": sample below planned size")
            points, horizon = captures(run, spec, first)
            horizon = max(last, horizon)
            if mode == "baseline" and (run["snapshots"] or run["alarms"] or run["forks"]):
                unknown.append(rid + ": baseline used snapshots or Forks")
            if mode == "alert" and not any(
                c["kind"] == "alert" and c["valid"] for c in points["captures"]
            ):
                unknown.append(rid + ": no valid extra capture")
            if (
                load == "normal"
                and mode != "baseline"
                and points["valid"] * 100 < 95 * points["planned"]
            ):
                failed.add("coverage")
            timings = []
            extra = {c["point_id"] for c in points["captures"] if c["kind"] == "alert" and c["valid"]}
            for alarm in run["alarms"]:
                trigger = integer(alarm["trigger_ms"])
                begin = integer(alarm["restore_start_ms"], trigger)
                ready = integer(alarm["restored_ms"], begin)
                diagnostic = integer(alarm["diagnostic_ms"], ready)
                if (
                    alarm["point_id"] not in extra
                    or alarm["memory_challenge"] is not True
                    or alarm["channel_ready"] is not True
                ):
                    unknown.append(rid + ": investigation readiness missing")
                else:
                    timings.append(
                        dict(
                            to_investigation_ms=diagnostic - trigger,
                            queue_ms=begin - trigger,
                            restore_ms=ready - begin,
                            diagnosis_ms=diagnostic - ready,
                        )
                    )
                horizon = max(horizon, diagnostic)
            if mode == "alert" and not timings:
                unknown.append(rid + ": no investigation timing")
            horizon = max([horizon, *[f["ready_ms"] for f in run["forks"]]])
            missing = [
                key
                for key in sorted(CHANNELS)
                if not continuous(run["observation"].get(key, []), horizon)
            ]
            if missing:
                unknown.append(rid + ": incomplete observation " + ", ".join(missing))
            placement = receipt.get("runs", {}).get(rid, {})
            machines = [name(run[k]) for k in ("source", "observer")]
            if mode in ("alert", "fork") or run["forks"]:
                machines.append(name(run["fork_host"]))
            if (
                len(set(machines)) != len(machines)
                or any(placement.get(k) != run[k] for k in ("source", "observer"))
                or (
                    (mode in ("alert", "fork") or run["forks"])
                    and placement.get("fork_host") != run["fork_host"]
                )
            ):
                unknown.append(rid + ": unverified physical placement")
            measure.update(
                requests=total,
                routes=breakdown,
                retries=len(run["requests"]) - len(first),
                points=points,
                investigations=timings,
                expected_first=expected,
                retry_no_reply=sum(r["attempt"] > 1 and r["reply_ms"] is None for r in run["requests"]),
                storage_delta_bytes=integer(run["storage_end_bytes"])
                - integer(run["storage_start_bytes"]),
            )
            isolation(run, measure, unknown, failed)
            signature = (duration, Counter((r["route"], r["sent_ms"] // 1000) for r in first))
            groups[load].append((measure, signature))
        for load in ("normal", "peak"):
            runs = groups[load]
            if load == "normal" and len(runs) < sampling.repeats * len(MODES):
                unknown.append("Insufficient alternating normal rounds")
            if len(runs) % len(MODES):
                unknown.append(load + ": incomplete comparison round")
            for index, (result, signature) in enumerate(runs):
                if result["mode"] != MODES[index % len(MODES)] or signature != runs[0][1]:
                    unknown.append(result["id"] + ": mode order or arrival mix differs")
                if result["mode"] == "baseline":
                    continue
                baseline = runs[index - index % len(MODES)][0]
                result["baseline"] = baseline["id"]
                metrics = result["requests"]
                difference = compare(metrics, baseline["requests"])
                for route, values in result["routes"].items():
                    if route in baseline["routes"]:
                        compare(values, baseline["routes"][route])
                if load == "normal":
                    if difference > Fraction(1, 10000):
                        failed.add("timeouts")
                    p99, ref = metrics["p99_us"], baseline["requests"]["p99_us"]
                    if p99 is None or not ref:
                        unknown.append(result["id"] + ": unbounded or missing P99")
                    elif p99 * 100 > ref * 105:
                        failed.add("p99")
        report["variation"] = {}
        for load, rows in groups.items():
            for mode in MODES:
                values = [r for r, _ in rows if r["mode"] == mode]
                if not values:
                    continue
                report["variation"][load + "/" + mode] = {}
                for key, numbers in (
                    ("p99_ms", [v["requests"]["p99_ms"] for v in values]),
                    (
                        "timeout_pct",
                        [100 * v["requests"]["timeouts"] / v["requests"]["first"] for v in values],
                    ),
                    ("coverage_pct", [v["points"]["coverage_pct"] for v in values]),
                    ("storage_delta_bytes", [v["storage_delta_bytes"] for v in values]),
                ):
                    observed = [n for n in numbers if n is not None]
                    if observed:
                        report["variation"][load + "/" + mode][key] = [min(observed), max(observed)]
        report["postgres"] = postgres(data, receipt.get("failover"), unknown, failed)
        if not receipt.get("failover"):
            unknown.append("Missing physical power-loss receipt")
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError) as exc:
        unknown.append("Invalid or missing measurement: " + str(exc))
    default = "unverified" if unknown else "passed"
    report["gates"] = {g: "failed" if g in failed else default for g in GATES}
    report["verdict"] = "failed" if failed else default
    return report


def unique_keys(entries):
    obj = dict(entries)
    if len(obj) != len(entries):
        raise ValueError("Duplicate JSON keys")
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path)
    parser.add_argument("--receipts", type=Path)
    parser.add_argument("--revision", help="Candidate revision to compare with the recorded build")
    parser.add_argument("--min-first", type=int, default=Sampling.min_first)
    parser.add_argument("--min-seconds", type=int, default=Sampling.min_seconds)
    parser.add_argument("--repeats", type=int, default=Sampling.repeats)
    args = parser.parse_args()
    try:
        options = Sampling(args.min_first, args.min_seconds, args.repeats)
        data = json.loads(args.trial.read_bytes(), object_pairs_hook=unique_keys)
        receipts = (
            json.loads(args.receipts.read_bytes(), object_pairs_hook=unique_keys)
            if args.receipts
            else None
        )
        result = analyze(data, receipts, options, args.revision)
    except (OSError, ValueError) as exc:
        result = {"verdict": "unverified", "unverified": [str(exc)]}
    print(json.dumps(result, indent=2, allow_nan=False))
    return {"passed": 0, "failed": 1, "unverified": 2}[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
