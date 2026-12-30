"""Recompute the recorded two-worker observations offline, including failed flows.

This checks consistency of the published trial files. It cannot authenticate a
host, repeat a fault or prove that an unobserved connection was permanently lost.
No SDK, credentials, network access or execution of recorded code is required.
"""

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[1] / "results" / "pair"
NAMES = (
    "controller",
    "ledger",
    "network",
    "network-setup",
    "observer",
    "service",
    "hard",
    "ec2",
    "inventory",
    "inventory-service",
)
STAGES = ("before", "moving", "after")
FIELDS = ("strategy", "progress", "marker", "sha256", "passed", "total")


class Mismatch(ValueError):
    pass


def check(condition, label):
    if not condition:
        raise Mismatch(label)


def unique(pairs):
    values = dict(pairs)
    check(len(pairs) == len(values), "Duplicate JSON key")
    return values


def read(directory, name):
    path = directory / (name + ".json")
    check(not path.is_symlink(), "Linked evidence file")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def load(directory=DEFAULT):
    return {name: read(directory, name) for name in NAMES}


def expect(record, label, **fields):
    # JSON comparison also distinguishes booleans from numeric counters.
    for key, value in fields.items():
        check(
            json.dumps(record[key], sort_keys=True, allow_nan=False)
            == json.dumps(value, sort_keys=True, allow_nan=False),
            f"{label} · {key}",
        )


def instant(value):
    at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(at.tzinfo is not None, "Missing timestamp offset")
    return at


def fingerprint(state):
    return {field: state[field] for field in FIELDS}


def artifact(state, strategy, progress, marker):
    digest = hashlib.sha256(state["source"].encode()).hexdigest()
    tests = state["tests"]
    check(len(tests) == len({test["name"] for test in tests}) == 8, "Test count")
    for test in tests:
        expect(test, "Test outcome", passed=test["actual"] == test["expected"])
    score = {"baseline": 3, "robust": 8, "quick": 6}[strategy]
    check(sum(t["passed"] for t in tests) == score, "Score")
    expect(
        state,
        "Guest evidence",
        strategy=strategy,
        progress=progress,
        marker=marker,
        passed=score,
        total=8,
        sha256=digest,
    )
    return digest


def controller(trial, ledger):
    expect(
        trial,
        "HTTP trial",
        trial="relay_move",
        passed=True,
        interruption_requested=True,
        provider="virtax",
        requested_provider="virtax",
        run_id=ledger["id"],
    )
    check(
        "failure" not in trial
        and len(trial["checks"]) == 16
        and all(c["passed"] is True for c in trial["checks"]),
        "Trial checks",
    )
    old, new = trial["controller"], trial["reattached"]
    for instance in (old, new):
        expect(instance, "Controller", provider="virtax", single_server=False)
    check(old["pid"] != new["pid"] and min(old["pid"], new["pid"]) > 1, "Controller PID unchanged")
    pg = instant(old["postgres_started_at"])
    check(
        pg == instant(new["postgres_started_at"]) <= instant(trial["started_at"]),
        "PostgreSQL start changed",
    )
    expect(
        ledger,
        "Ledger",
        provider="virtax",
        resources=trial["resources"],
        receipts=[],
        reservations=[],
        checkpoints=[],
        budget={"limit": 2, "spent": 0, "held": 0},
    )
    (branch,) = ledger["branches"]
    (resource,) = ledger["resources"]
    ops, steps = ledger["operations"], trial["steps"]
    kinds = ["start", "mutate", "inspect", "move", "inspect", "mutate", "inspect", "destroy"]
    check(
        [op["kind"] for op in ops] == kinds
        and len({o["id"] for o in ops}) == 8
        and len(steps) == len({s["idempotency_key"] for s in steps}) == 8,
        "Operation sequence",
    )
    first, moved = ops[0]["result"], ops[3]["result"]
    machine, disk, bid = first["machine_id"], first["disk_id"], first["branch_id"]
    source, target = first["worker_id"], moved["worker_id"]
    check(source != target and {source, target} == set(trial["targets"]), "Worker identities")
    expect(branch, "Branch", id=bid, run_id=ledger["id"], machine_id=machine, generation=1, name="main")
    expect(
        resource,
        "Tracked cleanup",
        id=machine,
        kind="machine",
        operation_id=ops[0]["id"],
        run_id=ledger["id"],
        disk_id=disk,
        destroyed=True,
        removing=False,
    )
    crash = trial["interruption"]
    expect(
        crash,
        "In-flight start",
        operation_id=ops[0]["id"],
        status="running",
        allocation=ops[0]["allocation"],
    )
    expect(
        crash["allocation"],
        "Pre-crash identities",
        disk_id=disk,
        machine_id=machine,
        disk_intent=True,
        machine_requested=True,
    )
    check(0 < crash["attempts"] < ops[0]["attempts"], "Start was not reconciled")
    sent, resumed = instant(crash["signal_sent_at"]), instant(crash["reattached_at"])
    check(
        instant(ops[0]["created_at"])
        <= instant(crash["observed_at"])
        <= sent
        < resumed
        <= instant(ops[0]["finished_at"]),
        "Interruption did not overlap start",
    )
    check(
        abs((resumed - sent).total_seconds() * 1000 - crash["observed_restart_ms"]) < 10,
        "Restart timing",
    )
    expect(moved, "Move result", machine_id=machine, safe_to_drain=False)
    expect(
        steps[3],
        "Move report",
        machine_id=machine,
        safe_to_drain=False,
        source_worker_id=source,
        worker_id=target,
    )
    marker = first["state"]["marker"]
    check(bool(marker), "Empty resident marker")
    states = [first["state"], ops[1]["result"]["state"], ops[5]["result"]["state"]]
    hashes = {
        name: artifact(state, name, index + 1, marker)
        for index, (state, name) in enumerate(zip(states, ("baseline", "robust", "quick")))
    }
    check(len(set(hashes.values())) == 3, "Artifact changes missing")
    expect(branch, "Final branch", state=states[-1])
    last = instant(trial["started_at"])
    for i, (step, op) in enumerate(zip(steps, ops)):
        kind, result = op["kind"], op["result"]
        expect(op, kind, status="succeeded", error=None, run_id=ledger["id"])
        check(op["attempts"] >= 1, "Missing operation attempt")
        start, end = instant(op["created_at"]), instant(op["finished_at"])
        check(
            last <= start <= end and abs((end - start).total_seconds() * 1000 - op["elapsed_ms"]) < 0.02,
            "Operation times",
        )
        last = end
        shared = (
            "kind",
            "status",
            "attempts",
            "created_at",
            "finished_at",
            "elapsed_ms",
            "allocation",
            "error",
        )
        expect(
            step,
            "Operation observation",
            operation_id=op["id"],
            budget=ledger["budget"],
            **{key: op[key] for key in shared},
        )
        if kind == "start":
            params = {"provider": "virtax"}
        elif kind == "destroy":
            params = {"resource_id": machine}
        else:
            params = {"branch_id": bid, "generation": 1}
            if kind == "move":
                params["worker_id"] = target
            if kind == "mutate":
                params["strategy"] = "robust" if i == 1 else "quick"
        expect(op, "Operation parameters", params=params)
        expect(step, "HTTP intent", request=params if i == 0 else dict(params, kind=kind))
        if kind == "destroy":
            continue
        state = states[0 if i == 0 else 1 if i < 5 else 2]
        worker = source if i < 3 else target
        expect(result, kind, state=state, worker_id=worker, branch_id=bid)
        if kind == "inspect":
            expect(
                step,
                "Independent guest read",
                machine_id=machine,
                worker_id=worker,
                state=fingerprint(state),
            )
            expect(
                trial["artifacts"][state["sha256"]],
                "Artifact copy",
                source=state["source"],
                tests=state["tests"],
            )
    check(last <= instant(trial["ended_at"]), "Controller trial ended early")
    return hashes, dict(
        start_attempts_before_signal=crash["attempts"],
        start_attempts_total=ops[0]["attempts"],
        postgres_start_unchanged=True,
        move_elapsed_ms=ops[3]["elapsed_ms"],
        source=source,
        target=target,
        safe_to_drain=False,
    )


def stream(name, rows, marker, reported):
    """Receiver observations and guest ACKs are separate measurements."""
    inbound = name.startswith("in_")
    stages = [STAGES.index(event["stage"]) for event in rows]
    check(stages == sorted(stages), "Out-of-order stream stage")
    for seq, event in enumerate(rows, 1):
        check("error" not in event and event["connection"], "Unusable network sample")
        ack = {"ack": seq} if inbound else {"previous_ack": seq - 1}
        expect(event, name, seq=seq, marker=marker, **ack)
    gaps = [round(b["ms"] - a["ms"], 3) for a, b in zip(rows, rows[1:])]
    check(all(gap >= 0 for gap in gaps), "Observer clock reversed")
    connections = len({row["connection"] for row in rows})
    check(
        connections == (int(bool(rows)) if name.endswith("existing") else len(rows)),
        "Socket identity changed",
    )
    samples = {stage: stages.count(i) for i, stage in enumerate(STAGES)}
    peers = [] if inbound else sorted({row["peer"] for row in rows})
    expect(
        reported,
        name,
        samples=samples,
        connections=connections,
        peers=peers,
        max_gap_ms=max(gaps, default=None),
        errors=0,
        sequence_breaks=0,
        ack_mismatches=0,
    )
    if inbound:
        check(samples["before"] and samples["after"], "Inbound observations missing")
    return samples


def network(record, setup=False):
    before, after = record["before"], record["after"]
    source, target = record["source"], record["target"]
    check(source != target, "Identical network workers")
    expect(
        record,
        "Network trial",
        safe_to_drain=False,
        move_pending=False,
        public_ports_created=0,
        continuity=True,
        labels={"relay-move": record["trial"]},
        continuity_checks={"memory_marker": True, "guest_progress": True, "boot_file_sha256": True},
    )
    check(not {"pending", "error", "cleanup_error", "observer_error"} & record.keys(), "Network error")
    check(
        set(record["ids"]) == {"network", "disk", "peer_disk", "machine", "peer"}
        and len(set(record["ids"].values())) == 5
        and sorted(record["ids"].values()) == sorted(record["removed"]),
        "Network trial cleanup",
    )
    marker = before["marker"]
    check(
        marker
        and before["tick"] < after["tick"]
        and before["file_bytes"] == 65536
        and len(before["file_sha256"]) == 64,
        "Guest progress or file",
    )
    expect(after, "Guest continuity", marker=marker, file_sha256=before["file_sha256"], file_bytes=65536)
    requested, observed = record["move_requested_ns"], record["move_observed_ns"]
    check(
        requested < observed and abs((observed - requested) / 1e6 - record["move_observed_ms"]) < 1,
        "Move duration",
    )
    placement = record["placement"]
    check(all(not row["called_off"] for row in placement), "Move called off")
    for worker, stage in (
        (source, [r for r in placement if r["utc_ns"] < requested]),
        (target, [r for r in placement if r["utc_ns"] <= observed]),
        (target, placement),
    ):
        expect(
            stage[-1], "Settled placement", worker=worker, phase="running", moving=None, arriving=False
        )
    streams = {
        "in_existing": [],
        "in_new": [],
        "out_existing": [],
        "out_new_source": [],
        "out_new_target": [],
    }
    for side, allowed in (
        ("local", {"out_existing", "out_new_source"}),
        ("remote", {"out_new_target"}),
        ("inbound", {"in_existing", "in_new"}),
    ):
        if side != "inbound":
            expect(record[side], "Observer identity", trial=record["trial"])
            rows = record[side]["events"]
        else:
            rows = record[side]
        for event in rows:
            check(event["stream"] in allowed, "Sample at wrong observer")
            streams[event["stream"]].append(event)
    check(record["streams"].keys() == streams.keys(), "Unexpected stream")
    samples = {
        name: stream(name, rows, marker, record["streams"][name]) for name, rows in streams.items()
    }
    for name in ("out_existing", "out_new_source", "out_new_target"):
        rows = streams[name]
        for snapshot in (before, after):
            event = snapshot["progress"][name]
            ack = event["ack"]
            check(0 <= ack <= len(rows), "Unobserved guest ACK")
            if "error" not in event:
                check(ack > 0, "Missing guest ACK")
                expect(
                    event, "Guest ACK", marker=marker, seq=ack, connection=rows[ack - 1]["connection"]
                )
        if name == "out_new_target":
            check(
                samples[name]["before"] == 0
                and samples[name]["after"] > 0
                and before["progress"][name]["ack"] == 0
                and after["progress"][name]["ack"] > 0
                and rows[after["progress"][name]["ack"] - 1]["stage"] == "after",
                "Destination egress",
            )
        else:
            baseline = before["progress"][name]
            check(samples[name]["after"] == 0, "Unexpected egress after placement")
            if setup:
                check(
                    not rows and baseline["ack"] == 0 and baseline.get("error"), "Setup baseline failed"
                )
            else:
                check(
                    0 < baseline["ack"] <= samples[name]["before"] and "error" not in baseline,
                    "No pre-move guest egress",
                )
    check(after["progress"]["out_new_source"].get("error") == "TimeoutError", "Old-path timeout")
    if setup:
        return {"source_egress": "inconclusive, missing baseline"}
    check(
        after["progress"]["out_existing"]["ack"] == len(streams["out_existing"])
        and streams["out_existing"][-1]["stage"] == "moving",
        "Existing egress last ACK",
    )
    return dict(
        move_observed_ms=record["move_observed_ms"],
        inbound_existing_max_gap_ms=record["streams"]["in_existing"]["max_gap_ms"],
        existing_egress_after_samples=0,
        existing_egress_continuity="not demonstrated",
        new_source_egress="timeout",
        new_target_samples=samples["out_new_target"]["after"],
        new_target_guest_ack=after["progress"]["out_new_target"]["ack"],
        safe_to_drain=False,
    )


def loss(record, scenario, hashes, workers):
    expect(
        record,
        "Fault trial",
        operator_scenario=scenario,
        provider="virtax",
        sdk="0.1.25",
        recovery_verified=True,
        stage="completed",
        passed=True,
        cleanup_issues={},
        remaining={"machine": [], "point": [], "disk": []},
    )
    source, target = record["source_worker"], record["target_worker"]
    check({source, target} == workers and "failure" not in record, "Fault topology")
    up, down = {source: "alive", target: "alive"}, {source: "dead", target: "alive"}
    resources = record["resources"]
    check(
        set(resources) == {"source", "replacement", "checkpoint"}
        and len({resource["operation_id"] for resource in resources.values()}) == 3,
        "Loss operations",
    )
    first, replacement = resources["source"], resources["replacement"]
    point = resources["checkpoint"]["point_id"]
    check(
        first["machine_id"] != replacement["machine_id"] and first["disk_id"] != replacement["disk_id"],
        "Expected a new VM and boot disk",
    )
    events = iter(record["events"])
    previous = -1

    def take(name, **fields):
        nonlocal previous
        event = next(events, None)
        check(event and event["elapsed_ms"] >= previous, "Missing or unordered loss event")
        previous = event["elapsed_ms"]
        expect(event, name, event=name, **fields)
        return event

    def allocate(role, kind):
        take("allocated", role=role, kind=kind, id=resources[role][kind + "_id"])

    take("starting", workers=up)
    take("allocation_intent", role="source")
    allocate("source", "disk")
    allocate("source", "machine")
    baseline = take("baseline")["state"]
    marker = baseline["marker"]
    check(bool(marker), "Missing loss marker")
    expect(
        baseline,
        "Initial revision",
        strategy="baseline",
        progress=1,
        sha256=hashes["baseline"],
        passed=3,
        total=8,
    )
    take("allocation_intent", role="checkpoint")
    capture = take("capture_requested", machine_id=first["machine_id"], revision=baseline["progress"])
    answer = take("capture_answered", point_id=point)
    allocate("checkpoint", "point")
    ready = take("point_ready", point_id=point, ready=True, local_usable_ms=None)
    shared = ready["request_to_verified_shared_ready_ms"]
    check(
        0 < answer["request_to_answer_ms"] <= shared
        and abs(ready["elapsed_ms"] - capture["elapsed_ms"] - shared) < 10,
        "Shared Point timing",
    )
    check(ready["frozen_boot"] not in (first["disk_id"], replacement["disk_id"]), "Frozen disk reused")
    advanced = take("source_advanced")["state"]
    expect(
        advanced,
        "Post-Point edit",
        strategy="quick",
        progress=2,
        sha256=hashes["quick"],
        marker=marker,
        passed=6,
        total=8,
    )
    take("source_points", when="after_source_edit", all_ids=[point], ready_ids=[point])
    waiting = take("awaiting_fault")
    dead = take("worker_dead", workers=down, original_machine_id=first["machine_id"])
    take("source_points", when="source_dead", all_ids=[point], ready_ids=[point])
    take("point_rechecked", point_id=point, ready=True)
    allocating = take("allocation_intent", role="replacement")
    allocate("replacement", "disk")
    allocate("replacement", "machine")
    restored = take("restored_from_point", state=baseline, worker_id=target, source_health="dead")
    rewound = advanced["progress"] - restored["state"]["progress"]
    check(rewound == restored["revisions_rewound"] == 1, "Incorrect replay gap")
    duration = record["dead_to_verified_ms"]
    check(
        0 < record["restore_ms"] <= duration
        and abs(restored["elapsed_ms"] - allocating["elapsed_ms"] - record["restore_ms"]) < 10
        and abs(restored["elapsed_ms"] - dead["elapsed_ms"] - duration) < 10
        and abs(dead["elapsed_ms"] - waiting["elapsed_ms"] - dead["ready_to_dead_ms"]) < 10,
        "Worker detection or restore timing",
    )
    # The replacement reaches revision 2 with a different edit. This cannot
    # count as replay of the uncheckpointed change on the original machine.
    current = take("rejoin", workers=down)["state"]
    expect(
        current,
        "New work while source dead",
        marker=marker,
        strategy="robust",
        progress=2,
        sha256=hashes["robust"],
        passed=8,
        total=8,
    )
    take("source_rejoined", workers=up)
    if scenario == "host-stop":
        event = take("source_unverified_after_rejoin")
        check(bool(event["reason"]), "Missing post-rejoin diagnostic")
        original = "unverified"
    else:
        take("source_observed_after_rejoin", matches_pre_fault=True, same_marker=True, state=advanced)
        original = "pre-fault edit still present"
    for role in ("replacement", "source", "checkpoint"):
        take("released", role=role)
    take("completed")
    check(next(events, None) is None, "Extra loss event")
    return dict(
        shared_point_ready_ms=shared,
        restore_ms=record["restore_ms"],
        dead_to_verified_ms=duration,
        revisions_rewound=rewound,
        original_after_rejoin=original,
    )


def teardown(ec2):
    expect(ec2, "Teardown", states=["terminated", "terminated"], count=2, verified_host_keys=True)
    keys = (
        "security-groups",
        "key-pairs",
        "volumes",
        "network-interfaces",
        "nonterminated",
        "volumes_by_id",
        "network-interfaces_by_id",
    )
    expect(ec2["remaining"], "Remaining resources", **dict.fromkeys(keys, 0))
    check(all(type(n) is int and n == 0 for n in ec2["remaining"].values()), "Remaining resources")
    events = ec2["interruption"]
    order = [
        "stop_requested_skip_os_shutdown",
        "stopping",
        "stopped",
        "start_same_id",
        "running_same_instance",
        "verified_pinned_key_and_new_boot",
    ]
    check([row["event"] for row in events] == order, "Host fault order")
    times = [instant(row["utc"]) for row in events]
    check(times == sorted(times), "Host fault times")
    return times


def timeline(records):
    ec2 = records["ec2"]
    requested, stopping, stopped, restart, running, verified = teardown(ec2)
    launch = instant(ec2["launch_utc"])
    termination = instant(ec2["termination_requested_utc"])
    check(launch < requested < verified < termination <= instant(ec2["utc"]), "Host lifetime")
    for name in ("controller", "service", "hard"):
        trial = records[name]
        check(
            launch < instant(trial["started_at"]) < instant(trial["ended_at"]) < termination,
            "Trial outside host lifetime",
        )
    for name in ("network", "network-setup"):
        check(
            launch.timestamp()
            < records[name]["move_requested_ns"] / 1e9
            < records[name]["move_observed_ns"] / 1e9
            < termination.timestamp(),
            "Move outside host lifetime",
        )
    observations = ec2["service_observations"]
    check(
        observations[2] == "ActiveState=inactive" and observations[4] == "active",
        "Service interruption unverified",
    )
    service_stop, inactive, active = (instant(observations[i]) for i in (0, 1, 3))
    for name, start, off, resume in (
        ("service", service_stop, inactive, active),
        ("hard", requested, stopping, restart),
    ):
        events = records[name]["events"]
        at = {row["event"]: instant(row["at"]) for row in events}
        check(
            at["awaiting_fault"]
            < start
            <= off
            <= at["worker_dead"]
            < at["restored_from_point"]
            < at["rejoin"]
            < resume
            <= at["source_rejoined"],
            "Fault timeline",
        )
        if name == "hard":
            # A Virtax dead-worker observation can precede the cloud's first
            # stopped observation. Report both instead of equating them.
            check(running <= at["source_rejoined"], "Source rejoined before cloud restart")
            observed = stopped <= at["restored_from_point"]
    return observed


def verify(records):
    hashes, move = controller(records["controller"], records["ledger"])
    workers = {move["source"], move["target"]}
    primary, setup = records["network"], records["network-setup"]
    check(records["observer"] == primary["remote"], "Independent observer mismatch")
    check(
        primary["trial"] != setup["trial"] and records["service"]["run_id"] != records["hard"]["run_id"],
        "Reused trial",
    )
    for run in (primary, setup):
        check({run["source"], run["target"]} == workers, "Network and controller worker sets differ")
    network_report = network(primary)
    setup_report = network(setup, setup=True)
    service = loss(records["service"], "worker-service", hashes, workers)
    hard = loss(records["hard"], "host-stop", hashes, workers)
    for name in ("inventory-service", "inventory"):
        expect(
            records[name],
            "Virtax inventory",
            workers=dict.fromkeys(workers, "alive"),
            machines=[],
            points=0,
            disks=0,
            frozen=0,
            networks=0,
        )
    hard["ec2_stopped_observed_before_restore_verified"] = timeline(records)
    return dict(
        consistent=True,
        controller=move,
        network=network_report,
        network_setup=setup_report,
        worker_service=service,
        host_stop=hard,
        cleanup="empty recorded inventories",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=DEFAULT)
    args = parser.parse_args()
    try:
        result = verify(load(args.directory))
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        print(f"Evidence check failed ({error})", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
