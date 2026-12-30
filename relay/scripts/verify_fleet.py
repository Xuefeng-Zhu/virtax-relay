"""Check the local fixture benchmark from its API snapshots and event histories."""

import argparse
import json
import math
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from server import workload  # noqa: E402

DEFAULT = ROOT / "results/fleet/trial.json"
NAMES = ("main", "candidate-a", "candidate-b")
STRATEGIES = {
    "duration": ("baseline", "quick", "robust"),
    "fee": ("fee:0", "fee:125 * ((minutes + 14) // 30)", "fee:min(1000, 125 * ((minutes + 14) // 30))"),
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def equal(actual, expected, message):
    check(workload.same_state(actual, expected), message)


def instant(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(stamp.utcoffset() is not None, "Missing timestamp offset")
    return stamp


def ms(value):
    check(type(value) in (int, float) and math.isfinite(value) and value >= 0, "Invalid elapsed time")
    return value


def verify_polling(batch, ids, slots):
    capacity = dict(
        slots=slots,
        used=0,
        tenant_slots=2,
        tenant_used=0,
        per_run=1,
        queued=0,
        active=0,
        queue_limit=8,
        global_limit=24,
    )
    for key in ("initial_capacity", "final_capacity"):
        equal(batch[key], capacity, "Expected empty fleet")
    previous = 0
    for req in batch["requests"]:
        check(previous <= ms(req["sent_ms"]) <= ms(req["ack_ms"]), "Out-of-order submission")
        previous = req["ack_ms"]
    done = False
    seen_review = set()
    for sample in batch["samples"]:
        check(not done and ms(sample["ms"]) > previous, "Unexpected poll time or poll after review")
        previous = sample["ms"]
        jobs = sample["jobs"]
        check(set(jobs) == set(ids), "Missing or unexpected job in poll")
        occupied = []
        waiting = []
        for rid, job in jobs.items():
            status, slot, position = job["status"], job["slot"], job["queue_position"]
            check(status in ("queued", "running", "review"), "Unexpected job state")
            if status == "review":
                seen_review.add(rid)
            else:
                check(rid not in seen_review, "Job left review before cancellation")
            if slot is not None:
                check(
                    status == "running" and type(slot) is int and 1 <= slot <= slots,
                    "Invalid occupied slot",
                )
                occupied.append(slot)
            elif status != "review":
                waiting.append(position)
                continue
            check(position is None, "Invalid queue position")
        used = len(set(occupied))
        check(used == len(occupied), "Double-booked slot")
        equal(sorted(waiting), list(range(1, len(waiting) + 1)), "Invalid waiting queue")
        equal(
            sample["capacity"],
            dict(capacity, used=used, tenant_used=used, queued=len(waiting), active=4),
            "Inconsistent capacity",
        )
        done = not waiting and not occupied
    check(
        done and ms(batch["review_ms"]) == previous < ms(batch["cancelled_ms"]), "Invalid finish times"
    )


def turns(events, outcomes, slots):
    """Pair each dispatched turn with the corresponding release and result."""
    check(len(events) == 3 * len(outcomes), "Incomplete operation history")
    for i, expected in enumerate(outcomes):
        start, end, result = events[3 * i : 3 * i + 3]
        check(
            [e["kind"] for e in (start, end, result)] == ["dispatch", "release", "operation"],
            "Unexpected event order",
        )
        slot = next((n for n in range(1, slots + 1) if end["detail"] == f"Slot {n}"), None)
        kind = expected.split(" · ")[0]
        check(
            slot and start["detail"] == f"Slot {slot} · {kind}" and result["detail"] == expected,
            "Unmatched dispatch, release or result",
        )
        yield instant(start["at"]), instant(end["at"]), slot


def peak(intervals):
    """Count simultaneous slot leases using only the database event clock."""
    ends = {}
    highest = 0
    for start, end, slot in sorted(intervals):
        check(
            start < end and (slot not in ends or ends[slot] <= start),
            "Overlapping or invalid slot leases",
        )
        ends[slot] = end
        highest = max(highest, sum(t > start for t in ends.values()))
    return highest


def verify_job(record, request, slots, unique):
    rid = unique(request["id"])
    job = record["job"]
    manifest = job["manifest"]
    task = request["input"]["task"]
    equal({k: manifest[k] for k in request["input"]}, request["input"], "Manifest differs from request")
    check(
        record["task"] == task
        and record["provider"] == "emulator"
        and manifest["artifact"] == task + ".py",
        "Unexpected run or artifact",
    )
    created = instant(job["created_at"])
    deadline = instant(job["deadline_at"])
    check(deadline - created == timedelta(seconds=300), "Wrong deadline")
    final = record["cleanup"]
    for observation, status in ((record, "review"), (final, "cancelled")):
        info = observation["job"]
        check(
            info["id"] == observation["id"] == rid
            and info["status"] == status
            and info["slot"] is None
            and info["manifest"] == manifest,
            "Job identity or status changed",
        )
        equal(observation["budget"], dict(limit=2, spent=0, held=0), "Unexpected charge")
        check(
            observation["receipts"] == [] and observation["reservations"] == [], "Unexpected publication"
        )

    main, a, b = record["branches"]
    first, a_point, b_point = record["checkpoints"]
    marker = unique(main["state"]["marker"])
    check(re.fullmatch("[0-9a-f]{32}", marker), "Invalid guest marker")
    expected = []
    for i, (name, branch, cp, strategy) in enumerate(
        zip(NAMES, record["branches"], record["checkpoints"], STRATEGIES[task], strict=True)
    ):
        unique(branch["id"])
        unique(cp["id"])
        check(
            branch["name"] == name
            and branch["generation"] == cp["generation"] == 1
            and cp["branch_id"] == branch["id"]
            and cp["simulated"] is True
            and branch["checkpoint_id"] == (first["id"] if i else None),
            "Incorrect fork or checkpoint",
        )
        state = workload.execute(strategy)
        state.update(marker=marker, progress=2 if i else 1)
        expected.append(state)
        check(cp["sha256"] == expected[0]["sha256"], "Wrong checkpoint hash")
        keys = state if i == 2 else ("marker", "progress", "sha256", "passed", "total")
        equal(branch["state"], {k: state[k] for k in keys}, "Fixture tests, source or hash differ")
    check(expected[2]["passed"] == expected[2]["total"], "Candidate B failed")

    def target(branch):
        return dict(branch_id=branch["id"], generation=1)

    initial = dict(provider="emulator")
    if task == "fee":
        initial["task"] = task
    plan = [("start", initial, 0), ("checkpoint", target(main), None)]
    for branch in (a, b):
        plan.append(("fork", dict(**target(main), name=branch["name"], checkpoint_id=first["id"]), 0))
    for i, branch in enumerate((a, b), 1):
        strategy = expected[i]["strategy"]
        proposal = dict(expression=strategy[4:]) if task == "fee" else dict(strategy=strategy)
        plan.extend(
            [("checkpoint", target(branch), None), ("mutate", dict(**target(branch), **proposal), i)]
        )

    results = []
    for op, (kind, params, index) in zip(record["operations"], plan, strict=True):
        unique(op["id"])
        equal(
            op,
            dict(id=op["id"], run_id=rid, kind=kind, status="succeeded", attempts=1, params=params),
            "Operation identity, attempt or branch binding differs",
        )
        detail = kind + " · succeeded"
        if index is not None:
            state = expected[index]
            detail += f" · {state['passed']}/{state['total']} tests · {state['sha256'][:12]}"
        results.append(detail)

    resources = record["resources"]
    allocations = [op for op in record["operations"] if op["kind"] != "mutate"]
    objects = [
        main["machine_id"],
        first["point_id"],
        a["machine_id"],
        b["machine_id"],
        a_point["point_id"],
        b_point["point_id"],
    ]
    bindings = {
        unique(obj): (op["id"], "point" if op["kind"] == "checkpoint" else "machine")
        for obj, op in zip(objects, allocations, strict=True)
    }
    check(
        len(resources) == len(bindings) and {r["id"] for r in resources} == bindings.keys(),
        "Missing resource",
    )
    for r in resources:
        check(
            (r["operation_id"], r["kind"]) == bindings[r["id"]]
            and r["run_id"] == rid
            and r["destroyed"] is False
            and r["removing"] is False,
            "Invalid resource owner or state",
        )
    equal(final["resources"], [dict(r, destroyed=True) for r in resources], "Cleanup incomplete")

    history, cleanup = record["events"], final["events"]
    times = [instant(e["at"]) for e in history + cleanup]
    check(created <= times[0] and times == sorted(times) and times[-1] < deadline, "Invalid event time")
    check(
        history[0]["kind"] == "queued"
        and history[-1]["kind"] == "review"
        and [e["kind"] for e in cleanup[:2]] == ["policy", "cleaning"]
        and cleanup[-1]["kind"] == "cancelled",
        "Missing queue, review or cancellation event",
    )
    return (
        list(turns(history[1:-1], results, slots)),
        list(turns(cleanup[2:-1], ["destroy · succeeded"] * 6, slots)),
        expected[2]["passed"],
    )


def verify(report):
    seen = set()

    def unique(value):
        check(isinstance(value, str) and value and value not in seen, "Missing or reused identity")
        seen.add(value)
        return value

    try:
        equal(
            [report[k] for k in ("version", "provider", "model", "poll_ms")],
            [1, "emulator", "fixture", 25],
            "Wrong trial configuration",
        )
        summaries = []
        manifests = []
        for slots, batch in zip((1, 2), report["batches"], strict=True):
            equal(batch["slots"], slots, "Wrong slot count")
            instant(batch["started"])
            reqs = batch["requests"]
            inputs = [
                dict(title=f"{name} {n}", task=task, model="fixture", budget=2, deadline_seconds=300)
                for n in (1, 2)
                for name, task in (("Duration parser", "duration"), ("Parking fee", "fee"))
            ]
            equal([r["input"] for r in reqs], inputs, "Unmatched workload")
            verify_polling(batch, [r["id"] for r in reqs], slots)
            active, cleanup = [], []
            tests = 0
            for record, request in zip(batch["jobs"], reqs, strict=True):
                before, after, passed = verify_job(record, request, slots, unique)
                active.extend(before)
                cleanup.extend(after)
                tests += passed
            manifests.append([record["job"]["manifest"] for record in batch["jobs"]])
            check(
                max(instant(j["events"][-1]["at"]) for j in batch["jobs"])
                <= min(instant(j["cleanup"]["events"][0]["at"]) for j in batch["jobs"]),
                "Premature cancellation",
            )
            peak(cleanup)
            equal(
                [
                    batch["temporary_stores_removed"],
                    batch["receiver_acceptances"],
                    batch["remaining_emulator_objects"],
                ],
                [True, 0, 0],
                "Unclean trial",
            )
            summaries.append(
                dict(
                    slots=slots,
                    jobs=len(reqs),
                    review_ms=batch["review_ms"],
                    peak_busy_slots=peak(active),
                    fixture_checks=tests,
                    resources_released=len(cleanup),
                )
            )
        equal(manifests[0], manifests[1], "Server-resolved manifests changed between batches")
        return dict(
            provider="emulator",
            model="fixture",
            batches=summaries,
            two_minus_one_ms=round(summaries[1]["review_ms"] - summaries[0]["review_ms"], 3),
        )
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as error:
        raise ValueError("Malformed fleet trial") from error


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT)
    try:
        print(json.dumps(verify(json.loads(parser.parse_args().path.read_text())), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
