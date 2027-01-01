"""Recompute the three local Intermission traces offline. No model, service or VM calls."""

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from server import workload  # noqa: E402

DEFAULT = ROOT / "results/intermission/trial.json"
MODES = ("fifo", "kill_restart", "hibernate_resume")
BALANCE = dict(limit=1, spent=0, held=0)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def equal(value, expected, message):
    check(workload.same_state(value, expected), message)


def pick(row, *keys):
    return {key: row[key] for key in keys}


def stamp(value):
    t = datetime.fromisoformat(value)
    check(t.utcoffset() is not None, "Missing UTC offset")
    return t


def gap(a, b):
    ms = round((stamp(b["at"]) - stamp(a["at"])).total_seconds() * 1000, 3)
    check(ms >= 0, "Clock regression")
    return ms


@cache
def chain(completed):
    """Compute expected hashes directly from the duration grammar, without the scheduler."""
    last = ""
    for index in range(completed):
        h = hashlib.sha256(last.encode())
        for n in range(index * 256, (index + 1) * 256):
            expected = n * 60000 + n % 60 * 1000 + n % 1000
            actual = workload._robust(f"{n}m{n % 60}s{n % 1000}ms")
            check(actual == expected, "Duration parser failed the synthetic sweep")
            h.update(f"{n}:{expected}\n".encode())
        last = h.hexdigest()
    return last


def authority(row, allowed=False):
    equal([row["budget"], row["receipts"], row["reservations"]], [BALANCE, [], []], "Ledger changed")
    check(row["policy"]["run_id"] == row["id"], "Mismatched policy")
    equal(
        pick(row["policy"], "allowed", "version"),
        dict(allowed=allowed, version=1 if allowed else 2),
        "Policy changed",
    )


def progress(item, role, completed, phase):
    state = item["intermission"]
    equal(
        pick(state, "phase", "cpu", "mib", "completed", "total", "digest"),
        dict(
            phase=phase,
            cpu=2,
            mib=1024,
            completed=completed,
            total=2 if role == "urgent" else 16,
            digest=chain(completed),
        ),
        "Unexpected reservation or sweep digest",
    )


def verify_run(detail, rid, role, manifest, cancelled, resumed, unique):
    run, job = detail["run"], detail["job"]
    equal(
        [run["provider"], run["task"], run["id"], job["id"], job["status"], job["slot"]],
        ["emulator", "duration", rid, rid, "cancelled" if cancelled else "completed", None],
        "Wrong run or terminal state",
    )
    equal(
        job["manifest"],
        dict(
            **manifest,
            workspace="synthetic/timers",
            artifact="duration.py",
            oracle="Duration grammar · milliseconds",
            max_branches=1,
            max_points=0,
            max_recoveries=0,
        ),
        "Different workload",
    )
    check(
        run["tenant"] == "local"
        and run["budget_limit"] == 1
        and stamp(run["deadline_at"]) - stamp(run["created_at"]) == timedelta(seconds=300),
        "Wrong scope, budget or deadline",
    )
    authority(run)
    equal(
        [(p["version"], p["allowed"]) for p in run["policies"]],
        [(1, True), (2, False)],
        "Policy history",
    )
    equal([run["checkpoints"], run["selected"]], [[], None], "Unexpected checkpoint or selection")
    count = 3 if cancelled else 2 if role == "urgent" else 16
    progress(job, role, count, "released")
    equal(job["intermission"]["interruptions"], int(resumed), "Unexpected interruption count")
    (branch,) = run["branches"]
    (resource,) = run["resources"]
    bid = unique(branch["id"], "br_")
    machine = unique(branch["machine_id"], "sim_vm_")
    marker = unique(branch["state"]["marker"], "")
    equal([branch["run_id"], branch["name"], branch["generation"]], [rid, "main", 1], "Wrong branch")
    target = dict(branch_id=bid, generation=1)
    base = dict(workload.execute("baseline"), marker=marker)
    patched = workload.execute("robust", base)
    equal(branch["state"], patched, "Duration fixture, progress or marker mismatch")
    ops = run["operations"]
    equal(
        pick(resource, "id", "run_id", "operation_id", "kind", "destroyed", "removing"),
        dict(
            id=machine,
            run_id=rid,
            operation_id=ops[0]["id"],
            kind="machine",
            destroyed=True,
            removing=False,
        ),
        "Emulator object not released",
    )
    plan = ["start", "mutate"] + ["inspect"] * count
    if resumed:
        plan[5:5] = ["hibernate", "wake"]
    plan.append("destroy")
    equal([op["kind"] for op in ops if op["kind"] != "policy"], plan, "Wrong operation order")
    (policy,) = [op for op in ops if op["kind"] == "policy"]
    equal(policy["result"], dict(version=2, allowed=False), "Unexpected grant")
    check(policy["seq"] < ops[-1]["seq"] and policy["seq"] > ops[0]["seq"], "Late or missing revoke")
    previous = 0
    for op in ops:
        unique(op["id"], "op_")
        kind = op["kind"]
        check(
            op["seq"] > previous and stamp(op["created_at"]) <= stamp(op["finished_at"]),
            "Operation order",
        )
        previous = op["seq"]
        equal(
            [op["run_id"], op["status"], op["attempts"]],
            [rid, "succeeded", int(kind != "policy")],
            "Operation failure or retry",
        )
        params = {
            "start": dict(provider="emulator"),
            "mutate": dict(**target, strategy="robust"),
            "policy": dict(allowed=False),
            "destroy": dict(resource_id=machine),
        }.get(kind, target)
        equal(op["params"], params, "Operation identity")
        result = op["result"]
        if kind in ("policy", "destroy"):
            continue
        check(result["branch_id"] == bid, "Unexpected branch result")
        if kind in ("start", "hibernate", "wake"):
            check(result["machine_id"] == machine, "Different machine")
        if kind in ("hibernate", "wake"):
            sleeping = kind == "hibernate"
            equal(
                pick(
                    result, "worker_id", "phase", "policy_version", "allowed", "budget", "receipt_count"
                ),
                dict(
                    worker_id=None if sleeping else "local-01",
                    phase="hibernated" if sleeping else "running",
                    policy_version=2,
                    allowed=False,
                    budget=BALANCE,
                    receipt_count=0,
                ),
                "Incorrect placement or stale authority at interruption",
            )
        if kind != "hibernate":
            expected = base if kind == "start" else patched
            if kind == "inspect":
                expected = pick(patched, "marker", "progress", "sha256", "passed", "total")
            equal(result["state"], expected, "Different file or witness")
    return branch


def schedule(case, ids, mode):
    """Check the global ownership transfer separately from short dispatch turns."""
    events = case["events"]
    roles = {rid: role for role, rid in ids.items()}
    check(
        all(e["run_id"] in roles and e["seq"] == n for n, e in enumerate(events, 1)),
        "Missing or mixed events",
    )
    for a, b in zip(events, events[1:]):
        gap(a, b)
    check(stamp(case["started"]) <= stamp(events[0]["at"]), "Events precede experiment")

    def one(role, kind):
        (event,) = [e for e in events if e["run_id"] == ids[role] and e["kind"] == kind]
        return event

    def checks(role, count):
        return [(role, "check")] * count

    batch = "batch"
    urgent = "urgent"
    plan = [(batch, "reserved"), *checks(batch, 3)]
    if mode == "hibernate_resume":
        plan.extend([(batch, "preempt"), (urgent, "wait"), (batch, "suspended")])
    else:
        if mode == "fifo":
            plan += checks(batch, 13)
        plan.append((batch, "release"))
    plan.extend([(urgent, "reserved"), *checks(urgent, 2), (urgent, "release")])
    if mode == "hibernate_resume":
        plan.extend([(batch, "wake"), (batch, "resumed"), *checks(batch, 13), (batch, "release")])
    elif mode == "kill_restart":
        plan.extend(
            [("replacement", "reserved"), *checks("replacement", 16), ("replacement", "release")]
        )
    equal(
        [
            (roles[e["run_id"]], e["kind"].removeprefix("intermission_"))
            for e in events
            if e["kind"].startswith("intermission_")
        ],
        plan,
        "Capacity release or admission order",
    )

    # Dispatch, release and measured operation finish must agree, including
    # provider-confirmed hibernation/destruction before the next reservation.
    queue = one(urgent, "queued")
    reserve = one(urgent, "intermission_reserved")
    for role, rid in ids.items():
        job = case["jobs"][role]
        peer = ids[urgent if role == batch else batch] if mode == "hibernate_resume" else None
        check(job["job"]["intermission"]["peer_id"] == peer, "Unexpected handoff peer")
        history = [e for e in events if e["run_id"] == rid]
        check(
            history[0]["kind"] == "queued" and history[-1]["kind"] == job["job"]["status"],
            "Missing queue or cleanup event",
        )
        starts = [e for e in history if e["kind"] == "dispatch"]
        ends = [e for e in history if e["kind"] == "release"]
        results = [e for e in history if e["kind"] == "operation"]
        tests = [e for e in history if e["kind"] == "intermission_check"]
        ops = [o for o in job["run"]["operations"] if o["kind"] != "policy"]
        for start, end, result, op in zip(starts, ends, results, ops, strict=True):
            check(
                start["seq"] < end["seq"] < result["seq"]
                and start["detail"] == "Slot 1 · " + op["kind"]
                and end["detail"] == "Slot 1"
                and result["detail"].startswith(op["kind"] + " · succeeded")
                and stamp(start["at"]) <= stamp(op["finished_at"]) <= stamp(end["at"]),
                "Operation outside dispatch turn",
            )
        check(
            one(role, "intermission_reserved")["seq"] < starts[0]["seq"]
            and ends[-1]["seq"] < one(role, "intermission_release")["seq"],
            "Unconfirmed capacity change",
        )
        for n, (e, op) in enumerate(
            zip(tests, [o for o in ops if o["kind"] == "inspect"], strict=True), 1
        ):
            check(
                stamp(op["finished_at"]) <= stamp(e["at"]) and e["detail"].endswith(chain(n)[:12]),
                "Check event differs from computed sweep",
            )
        (policy,) = [o for o in job["run"]["operations"] if o["kind"] == "policy"]
        check(
            stamp(policy["finished_at"]) <= stamp(one(role, "policy")["at"]),
            "Policy event before revocation",
        )
        if role == batch:
            check(
                tests[2]["seq"] < one(role, "policy")["seq"] < queue["seq"] < ends[-1]["seq"],
                "Missing contention or revocation",
            )
            if mode == "fifo":
                check(queue["seq"] < tests[3]["seq"], "FIFO trigger differed")
            if mode == "hibernate_resume":
                check(
                    queue["seq"] < one(role, "intermission_preempt")["seq"]
                    and ends[5]["seq"] < one(role, "intermission_suspended")["seq"]
                    and one(role, "intermission_wake")["seq"] < starts[6]["seq"]
                    and ends[6]["seq"] < one(role, "intermission_resumed")["seq"] < starts[7]["seq"],
                    "Suspension or wake not confirmed",
                )
        if role == urgent:
            urgent_start = starts[0]
            if mode == "kill_restart":
                check(
                    starts[0]["seq"] < one("replacement", "queued")["seq"] < tests[-1]["seq"],
                    "Restart submitted outside urgent work",
                )
    return dict(
        mode=mode,
        queue_to_reservation_ms=gap(queue, reserve),
        queue_to_first_dispatch_ms=gap(queue, urgent_start),
        queue_to_urgent_complete_ms=gap(queue, one("urgent", "completed")),
        all_jobs_ms=gap(one("batch", "queued"), events[-1]),
        repeated_batches=case["jobs"][batch]["job"]["intermission"]["completed"]
        if "replacement" in ids
        else 0,
        completed_checks=256 * sum(1 for e in events if e["kind"] == "intermission_check"),
    )


def verify_case(case, mode, unique):
    restart = mode == "kill_restart"
    resume = mode == "hibernate_resume"
    equal(
        [
            case["mode"],
            case["preemption"],
            case["receiver_acceptances"],
            case["receiver_stopped"],
            case["temporary_stores_removed"],
            case["remaining_objects"],
        ],
        [mode, resume, 0, True, True, 0],
        "Wrong policy or incomplete cleanup",
    )
    requests, shots = case["requests"], case["snapshots"]
    plan = [("batch", None), ("batch", "revoke"), ("urgent", None)]
    if restart:
        plan.extend([("batch", "cancel"), ("replacement", None), ("replacement", "revoke")])
    ids, branches = {}, {}
    last = 0
    for req, (role, action) in zip(requests, plan, strict=True):
        unique(req["key"], "")
        check(last <= req["sent_ms"] <= req["ack_ms"] < 80000, "HTTP chronology")
        last = req["ack_ms"]
        body = (
            dict(action=action)
            if action
            else dict(
                title="Verify duration parser",
                task="duration",
                model="fixture",
                budget=1,
                deadline_seconds=300,
                priority="urgent" if role == "urgent" else "batch",
            )
        )
        if not action:
            rid = ids[role] = unique(req["id"], "run_")
            branches[role] = verify_run(
                case["jobs"][role],
                rid,
                role,
                body,
                restart and role == "batch",
                resume and role == "batch",
                unique,
            )
        equal(
            [req["role"], req["id"], req["http"], req["body"]],
            [role, ids[role], 202, body],
            "Unexpected HTTP request",
        )
    check(set(ids) == set(case["jobs"]), "Unexpected job")
    batch = ids["batch"]
    equal(
        pick(case["initial_capacity"], "slots", "tenant_slots", "used", "active"),
        dict(slots=1, tenant_slots=1, used=0, active=0),
        "Unexpected dispatch configuration",
    )
    expected_labels = {"full", "urgent_running", "finished"}
    if restart:
        expected_labels.add("admitted")
    if resume:
        expected_labels.add("continued")
    check(set(shots) == expected_labels, "Missing observation")
    full = shots["full"]
    busy = shots["urgent_running"]
    check(
        requests[0]["ack_ms"] <= full["ms"] <= requests[1]["sent_ms"]
        and last <= busy["ms"] <= shots["finished"]["ms"] < 80000,
        "Invalid observations",
    )
    progress(full["jobs"]["batch"], "batch", 3, "allocated")
    progress(busy["jobs"]["urgent"], "urgent", 1, "allocated")
    progress(
        busy["jobs"]["batch"],
        "batch",
        3 if resume or restart else 16,
        "suspended" if resume else "released",
    )
    if resume:
        check(busy["ms"] < shots["continued"]["ms"] < shots["finished"]["ms"], "Missing continuation")
        progress(shots["continued"]["jobs"]["batch"], "batch", 4, "allocated")
    if restart:
        check(
            requests[3]["ack_ms"] <= shots["admitted"]["ms"] <= requests[4]["sent_ms"], "Early restart"
        )
        check(
            shots["admitted"]["jobs"]["urgent"]["status"] == "running"
            and shots["admitted"]["jobs"]["urgent"]["intermission"]["phase"] == "allocated",
            "Replacement submitted before urgent admission",
        )
    for label, shot in shots.items():
        expected_roles = (
            {"batch"} if label == "full" else {"batch", "urgent"} if label == "admitted" else set(ids)
        )
        check(set(shot["jobs"]) == expected_roles, "Missing job snapshot")
        check(shot["capacity"]["slots"] == shot["capacity"]["tenant_slots"] == 1, "Slot count changed")
        if label == "finished":
            equal(
                pick(shot["capacity"], "active", "used", "queued"),
                dict(active=0, used=0, queued=0),
                "Unreleased capacity",
            )
            for role in ids:
                equal(
                    shot["jobs"][role],
                    pick(case["jobs"][role]["job"], "id", "status", "intermission"),
                    "Final job changed",
                )
        else:
            owners = [
                role
                for role, item in shot["jobs"].items()
                if item["intermission"]["phase"] in ("allocated", "resuming", "suspending", "blocked")
            ]
            equal(
                owners, ["batch" if label in ("full", "continued") else "urgent"], "Allocation overlap"
            )
        if label in ("full", "urgent_running", "continued"):
            check("batch" in shot, "Missing provider snapshot")
        for role, item in shot["jobs"].items():
            check(item["id"] == ids[role], "Wrong observed job")
            info = item["intermission"]
            if label != "full":
                check(
                    info["peer_id"] == case["jobs"][role]["job"]["intermission"]["peer_id"],
                    "Changed handoff peer",
                )
            else:
                check(info["peer_id"] is None, "Unexpected handoff before contention")
        if "batch" not in shot:
            continue
        current = shot["batch"]
        check(current["id"] == batch, "Batch run changed")
        authority(current, label == "full")
        branch = current["branch"]
        equal(
            pick(branch, "id", "generation", "machine_id", "state"),
            pick(branches["batch"], "id", "generation", "machine_id", "state"),
            "Batch identity changed",
        )
        inactive = label == "urgent_running"
        if inactive and not resume:
            equal(current["provider_objects"], [], "Did not remove old machine")
        else:
            worker = None if inactive else "local-01"
            equal(
                [branch["phase"], branch["worker_id"]],
                ["hibernated" if inactive else "running", worker],
                "Unexpected placement",
            )
            equal(
                current["provider_objects"],
                [
                    dict(
                        run_id=batch,
                        machine_id=branch["machine_id"],
                        state=branch["state"],
                        worker_id=worker,
                    )
                ],
                "Provider differs from controller",
            )
    return schedule(case, ids, mode)


def verify(report):
    used = set()

    def unique(value, prefix):
        check(
            re.fullmatch(prefix + "[0-9a-f]{32}", value) and value not in used,
            "Invalid or repeated identity",
        )
        used.add(value)
        return value

    try:
        equal(
            pick(report, "version", "provider", "model", "poll_ms"),
            dict(version=1, provider="emulator", model="fixture", poll_ms=40),
            "Wrong trial configuration",
        )
        cases = [
            verify_case(case, mode, unique) for case, mode in zip(report["cases"], MODES, strict=True)
        ]
        return dict(verified=True, provider="emulator", model="fixture", cases=cases)
    except (AttributeError, KeyError, TypeError, IndexError, StopIteration, OverflowError):
        raise ValueError("Malformed Intermission record") from None


def unique_keys(pairs):
    obj = dict(pairs)
    check(len(pairs) == len(obj), "Duplicate JSON key")
    return obj


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?", default=DEFAULT)
    try:
        result = verify(json.loads(parser.parse_args().file.read_bytes(), object_pairs_hook=unique_keys))
    except (ValueError, OSError, RecursionError):
        sys.exit("FAIL  Missing or inconsistent Intermission record")
    print(json.dumps(result, indent=2))
