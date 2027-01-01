"""Offline consistency checks for the bounded BYOC trial. No SDK, VM or account access.

These unsigned records cannot attest their origin, prove host-loss recovery, or settle a bill.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts.verify_fleet import check, equal, instant  # noqa: E402
from scripts.verify_intermission_native import counter, finite, unique_fields  # noqa: E402
from server import workload  # noqa: E402

DEFAULT = ROOT / "results/byoc-native"
WORKER = "worker-0"
SDK = "0.1.25"
EMPTY = dict(machines=0, points=0, writable=0, frozen=0)
BUDGET = dict(limit=1, spent=0, held=0)


def expect(row, **values):
    equal({k: row[k] for k in values}, values, "Unexpected " + ", ".join(values))


def catalog(report):
    expect(report, id="linux", compatible=True, version=SDK, build="14b855de77d891b0")
    check(counter(report["rules"]) in range(5, 14), "Unsupported cluster rules")
    labels = {
        "Control",
        "Topology",
        "Version",
        "Storage",
        "Worker 1",
        "Worker 1 build",
        "Worker 1 CPU",
        "Worker 1 resources",
    }
    checks = report["checks"]
    check(
        {c["label"] for c in checks} == labels and all(c["ok"] is True for c in checks),
        "Incomplete compatibility evidence",
    )
    (worker,) = report["nodes"]
    expect(
        worker,
        id=WORKER,
        arch="x86-64",
        cpu=4,
        membership="serving",
        health="alive",
        placement="included",
    )
    check(
        counter(worker["memory_mib"]) - counter(worker["in_use_mib"]) >= 1024
        and counter(report["pool_bytes"]) > 0,
        "Insufficient reported headroom",
    )


def connection(start, finish):
    for record, status, generation in ((start, "ready", 1), (finish, "unlinked", 5)):
        check(re.fullmatch("[a-f0-9]{32}", record["process"]), "Missing process identity")
        counter(record["pid"], 1)
        counter(record["monotonic_ns"], 1)
        catalog(record["catalog"])
        expect(record["pool"], pool_id="linux", nodes=[WORKER], status=status, generation=generation)
    check(start["process"] != finish["process"], "Expected a new connector")
    equal(start["catalog"]["rules"], finish["catalog"]["rules"], "Cluster rules changed")
    equal(start["inventory"], dict(EMPTY, machines=1, writable=1), "Unexpected initial inventory")
    equal(finish["inventory"], EMPTY, "Virtax cleanup incomplete")
    expect(finish["reconnect"], status="ready", generation=3)
    (worker,) = finish["reconnect"]["nodes"]
    expect(worker, id=WORKER)
    loss = finish["loss"]
    elapsed = (finish["monotonic_ns"] - start["monotonic_ns"]) / 1e9
    check(45 <= loss["gap_s"] <= elapsed, "Invalid connector gap")
    turns = sum(e["kind"] == "dispatch" for e in start["events"])
    check(turns > 0, "Missing first dispatch")
    expect(
        loss, stale=True, disconnected=True, denied=True, operations_before=turns, operations_after=turns
    )


def history(start, finish):
    events = finish["events"]
    equal(events[: len(start["events"])], start["events"], "History changed across reconnection")
    run = finish["run"]
    times = [instant(e["at"]) for e in events]
    seq = [counter(e["seq"], 1) for e in events]
    check(
        seq == sorted(set(seq))
        and times == sorted(times)
        and all(e["run_id"] == run["id"] for e in events),
        "Events out of order or foreign",
    )
    kinds = [e["kind"] for e in events]
    check(kinds[0] == "queued" and kinds[-1] == "cancelled", "Missing queue or cancel")
    expect(events[1], kind="placement", detail="Bound to linux · generation 1 · native Virtax")
    check(
        instant(run["created_at"]) <= times[0] < times[-1] < instant(run["deadline_at"]),
        "Invalid job window",
    )
    transitions = [e for e in events if e["kind"] == "compute"]
    off, ready = transitions
    check(
        off["detail"].endswith("disconnected · generation 2")
        and ready["detail"].endswith("ready · generation 3"),
        "Unexpected connection transitions",
    )
    last_seen = instant(start["pool"]["last_seen"])
    gap = (instant(off["at"]) - last_seen).total_seconds()
    check(
        last_seen >= instant(start["events"][-1]["at"]) and 0 <= gap - finish["loss"]["gap_s"] < 45,
        "Heartbeat had not expired",
    )
    events_in_order = [e["kind"] for e in events if e["kind"] in {"dispatch", "release"}]
    equal(events_in_order, ["dispatch", "release"] * kinds.count("dispatch"), "Overlapping dispatches")
    dispatch = [e for e in events if e["kind"] == "dispatch"]
    ops = [o for o in run["operations"] if o["kind"] != "policy"]
    check(
        sum(counter(o["attempts"], 1) for o in ops) == len(dispatch), "Wrong total number of dispatches"
    )
    expected = [o["kind"] for o in ops for _ in range(o["attempts"])]
    completed = [e for e in events if e["kind"] == "operation"]
    check(len(completed) == len(ops), "Missing operation event")
    for event, op in zip(completed, ops, strict=True):
        check(
            event["detail"].split(" · ")[:2] == [op["kind"], "succeeded"]
            and instant(op["created_at"]) <= instant(op["finished_at"]) <= instant(event["at"]),
            "Mismatched operation event",
        )
    for e, op in zip(dispatch, expected, strict=True):
        if op == "start":
            check(e["seq"] < off["seq"], "Start replayed")
            place = f"{WORKER} · pool generation 1"
        else:
            check(e["seq"] > ready["seq"], "Dispatch before reconnection")
            place = "Control plane" if op == "destroy" else f"{WORKER} · pool generation 3"
        check(e["detail"] == f"{place} · {op}", "Wrong placement or operation")
    return times[0], times[-1]


def ledger(start, finish):
    initial, paused, reviewed, selected, final = (
        start["run"],
        finish["paused"],
        finish["reviewed"],
        finish["selected"],
        finish["run"],
    )
    rid = initial["id"]
    check(re.fullmatch("run_[a-f0-9]{32}", rid), "Invalid run ID")
    main, a, b = reviewed["branches"]
    marker = main["state"]["marker"]
    check(re.fullmatch("[a-f0-9]{32}", marker), "Missing resident marker")
    baseline = dict(workload.execute("baseline"), marker=marker)
    expect(finish["witness"], machine_id=main["machine_id"], worker_id=WORKER, state=baseline)
    expect(main, name="main", checkpoint_id=None, worker_id=WORKER, phase="running", state=baseline)
    expect(initial, branches=[main], checkpoints=[], selected=None)
    expect(
        paused, branches=[dict(main, worker_id=None, phase="hibernated")], checkpoints=[], selected=None
    )
    expect(reviewed, selected=None)
    expect(
        selected,
        branches=reviewed["branches"],
        checkpoints=reviewed["checkpoints"],
        resources=reviewed["resources"],
    )
    expect(
        final,
        selected=selected["selected"],
        checkpoints=reviewed["checkpoints"],
        branches=[dict(row, worker_id=None, phase="uncertain") for row in reviewed["branches"]],
        resources=[dict(r, destroyed=True) for r in reviewed["resources"]],
    )
    for snapshot in (initial, paused, reviewed, selected, final):
        expect(
            snapshot,
            id=rid,
            provider="virtax",
            task="duration",
            tenant="atlas",
            budget_limit=1,
            budget=BUDGET,
            reservations=[],
            receipts=[],
            policy=snapshot["policies"][-1],
            policies=final["policies"][: len(snapshot["policies"])],
            operations=final["operations"][: len(snapshot["operations"])],
        )
        for key in ("branches", "checkpoints", "resources", "operations", "policies"):
            check(all(row["run_id"] == rid for row in snapshot[key]), "Foreign " + key)
    for snapshot, version in zip(
        (initial, paused, reviewed, selected, final), (1, 2, 2, 2, 3), strict=True
    ):
        expect(snapshot["policy"], version=version, allowed=version < 3)
        check(len(snapshot["policies"]) == version, "Missing policy fence")
    points = reviewed["checkpoints"]
    branches = reviewed["branches"]
    check(
        len({x["id"] for x in branches}) == len({x["id"] for x in points}) == 3,
        "Duplicate branch or checkpoint",
    )
    for i, (branch, cp, strategy) in enumerate(
        zip(branches, points, ("baseline", "quick", "robust"), strict=True)
    ):
        expect(
            branch,
            name=("main", "candidate-a", "candidate-b")[i],
            generation=1,
            worker_id=WORKER,
            checkpoint_id=points[0]["id"] if i else None,
            phase="running",
            state=workload.execute(strategy, baseline),
        )
        expect(
            cp, branch_id=branch["id"], generation=1, simulated=False, shared_ready=None, state=baseline
        )
    winner = b["state"]
    expect(
        selected["selected"],
        run_id=rid,
        branch_id=b["id"],
        generation=1,
        sha256=winner["sha256"],
        source=winner["source"],
    )
    check(winner["passed"] == winner["total"] == 8, "Incorrect test oracle")
    verify_operations(initial, paused, reviewed, selected, final, baseline)
    return dict(run_id=rid, tests_passed=winner["passed"], artifact_sha256=winner["sha256"])


def verify_operations(initial, paused, reviewed, selected, final, baseline):
    """Match the actual guest results to the lifecycle order, ownership and retained decisions."""
    main, a, b = reviewed["branches"]
    first = reviewed["checkpoints"][0]["id"]
    operations = iter(final["operations"])
    ids = [o["id"] for o in final["operations"]]
    check(len(ids) == len(set(ids)), "Repeated operation identity")
    resources = {r["id"]: r for r in reviewed["resources"]}
    check(len(resources) == len(reviewed["resources"]) == 6, "Expected 3 machines and 3 Points")
    check(
        len({r["disk_id"] for r in resources.values() if r["kind"] == "machine"}) == 3,
        "Machine disks not isolated",
    )

    def take(kind, branch=None, **params):
        op = next(operations)
        if branch:
            params.update(branch_id=branch["id"], generation=1)
        expect(op, kind=kind, status="succeeded", params=params, error=None)
        return op

    def created(branch):
        op = (
            take("start", provider="virtax")
            if branch is main
            else take("fork", main, checkpoint_id=first, name=branch["name"])
        )
        mid = branch["machine_id"]
        machine = resources[mid]
        disk = machine["disk_id"]
        check(mid.startswith("mch_") and disk.startswith("dsk_"), "Invalid machine identity")
        expect(machine, kind="machine", operation_id=op["id"], destroyed=False, removing=False)
        expect(op["allocation"], machine_id=mid, disk_id=disk, disk_intent=True, machine_requested=True)
        expect(
            op["result"],
            branch_id=branch["id"],
            machine_id=mid,
            worker_id=WORKER,
            disk_id=disk,
            state=baseline,
        )

    def capture(branch, point):
        op = take("checkpoint", branch)
        pid = point["point_id"]
        check(pid.startswith("pnt_"), "Invalid Point identity")
        expect(resources[pid], kind="point", operation_id=op["id"], destroyed=False, removing=False)
        expect(op, allocation={"point_id": pid})
        expect(op["result"], checkpoint_id=point["id"], point_id=pid)

    created(main)
    for snapshot in (initial, paused):
        expect(snapshot, resources=[resources[main["machine_id"]]])
    expect(initial, operations=final["operations"][:1])
    expect(take("policy", allowed=True)["result"], version=2)
    for kind, phase, node in (("hibernate", "hibernated", None), ("wake", "running", WORKER)):
        op = take(kind, main)
        expect(
            op["result"],
            branch_id=main["id"],
            machine_id=main["machine_id"],
            phase=phase,
            worker_id=node,
            budget=BUDGET,
            policy_version=2,
            receipt_count=0,
        )
        if node:
            expect(op["result"], state=baseline)
        else:
            expect(paused, operations=final["operations"][:3])
    capture(main, reviewed["checkpoints"][0])
    created(a)
    created(b)
    for branch, point in zip((a, b), reviewed["checkpoints"][1:], strict=True):
        capture(branch, point)
        op = take("mutate", branch, strategy=branch["state"]["strategy"])
        expect(op["result"], branch_id=branch["id"], worker_id=WORKER, state=branch["state"])
    expect(reviewed, operations=final["operations"][:11])
    expect(take("select", b)["result"], branch_id=b["id"], state=b["state"], worker_id=WORKER)
    expect(selected, operations=final["operations"][:12])
    expect(take("policy", allowed=False)["result"], version=3)
    for res in sorted(resources.values(), key=lambda r: (r["kind"], r["id"])):
        take("destroy", resource_id=res["id"])
    check(not list(operations), "Extraneous operations")


def teardown(ec2, after, tx, first, last):
    expect(
        ec2,
        count=1,
        states=["terminated"],
        release=SDK,
        instance_type="c7i.xlarge",
        volume="80 GiB encrypted gp3",
        gp3_throughput_mib_s=500,
        gp3_iops=3000,
        ipv4_count=1,
        by_id_checked=True,
        terminate_on_shutdown=True,
        encrypted_delete_on_termination=True,
        host_timer_verified=True,
        ssh_verified=True,
        cap_usd=0.2,
        settled_charge_usd=None,
        remaining=dict(volumes=0, interfaces=0, nonterminated=0, security_groups=0, key_pairs=0),
    )
    expect(
        after,
        state="terminated",
        instance_address_detached=True,
        tagged_addresses=0,
        tagged_key_pairs=0,
        by_tag_and_id={"network-interfaces": 0, "volumes": 0, "security-groups": 0},
    )
    start, end = instant(ec2["launch"]), instant(ec2["verified"])
    check(
        start < first < last < instant(ec2["termination_requested"]) < end <= instant(after["checked"]),
        "Run outside host window",
    )
    elapsed = (end - start).total_seconds()
    check(
        elapsed < 1800
        and 0 < ec2["watchdog_seconds"] <= 1500
        and 0 < ec2["host_shutdown_at_uptime_seconds"] <= 1500,
        "Invalid teardown window",
    )
    for stage in ("credits_before", "credits_after"):
        credit = ec2[stage]
        expect(
            credit,
            enabled_sufficient_after_estimates=True,
            purchase_restriction=False,
            products=[
                "AWS Data Transfer",
                "Amazon Elastic Compute Cloud",
                "Amazon Virtual Private Cloud",
            ],
        )
        counter(credit["unexpired_eligible_grants_above_10_usd"], 1)
    check(
        instant(ec2["credits_before"]["checked"]) < start
        and instant(ec2["credits_after"]["checked"]) >= end,
        "Invalid credit verification window",
    )
    expect(tx, timer="active")
    check(counter(tx["host_tx_bytes"], 1) < ec2["egress_guard_bytes"], "Traffic exceeded guard")
    rates = ec2["rates"]
    equal(
        [rates[k]["usd"] for k in ("ec2", "ipv4", "gp3", "gp3_throughput")],
        [0.1785, 0.005, 0.08, 0.04],
        "Unexpected recorded rates",
    )
    hourly = 0.1785 + 0.005 + (80 * 0.08 + 375 * 0.04) / 720
    estimate = round(hourly * max(60, elapsed) / 3600, 6)
    expect(ec2, estimated_compute_ipv4_gp3_usd=estimate, elapsed_s=round(elapsed, 3))
    check(estimate < ec2["cap_usd"], "Over budget")
    return estimate


# Reverse edits are local verification material. Never accept a patch or a
# filename supplied by a trial bundle. Only the caller's fixed file set is read.
WORKER_DELTA_SHA256 = "a9b3eb6701a0d12ef8a4e69581ea2e7416f21230067c269bb6bb10dfd256df1e"


def worker_delta(root):
    src = root / "docs/byoc-worker-sources.json"
    check(src.resolve() == src and src.is_file(), "Invalid source path")
    raw = src.read_bytes()
    check(hashlib.sha256(raw).hexdigest() == WORKER_DELTA_SHA256, "Worker source delta mismatch")
    return json.loads(raw, object_pairs_hook=unique_fields)


def restored_source(raw, delta, *, label="worker"):
    """Apply half-open line spans to the exact reviewed revision, in memory."""
    check(hashlib.sha256(raw).hexdigest() == delta["current_sha256"], f"Current {label} digest mismatch")
    lines = raw.decode("utf-8").splitlines(keepends=True)
    for start, stop, original in reversed(delta["restore"]):
        lines[start:stop] = [original]
    return "".join(lines).encode("utf-8")


def trial_digest(src, name, delta):
    check(src.resolve() == src and src.is_file(), "Invalid source path")
    raw = src.read_bytes()
    if name in delta:
        raw = restored_source(raw, delta[name], label="UI" if name.startswith("web/") else "worker")
    return hashlib.sha256(raw).hexdigest()


def sources(path):
    scripts = "byoc_native.py compute_check.py resident_native.py preflight.sh"
    modules = (
        "__init__.py access.py actions.py compatibility.py compute.py controller.py db.py fleet.py "
        "fleet.sql intermission.py intermission_policy.py invoice.py jobs.py local.py native.py "
        "native_pool.py po.py provider.py publish.py receiver.py recovery.py schema.sql workload.py"
    )
    expected = {"scripts/" + f for f in scripts.split()} | {"server/" + f for f in modules.split()}
    expected.add("requirements.txt")
    delta = worker_delta(ROOT)
    checked = set()
    for row in path.read_text(encoding="utf-8").splitlines():
        digest, name = row.split("  ")
        check(name in expected and name not in checked, "Unexpected source path")
        src = ROOT / name
        check(
            trial_digest(src, name, delta) == digest,
            "Source digest mismatch",
        )
        checked.add(name)
    check(expected == checked, "Missing source")
    return len(checked)


def verify_bundle(directory=DEFAULT):
    def file(name):
        path = Path(directory) / name
        check(
            path.is_file() and not path.is_symlink() and path.stat().st_size <= 4_000_000,
            "Invalid bundle member",
        )
        return path

    def read(name):
        return json.loads(
            file(name).read_bytes(),
            object_pairs_hook=unique_fields,
            parse_float=finite,
            parse_constant=finite,
        )

    try:
        start, finish = read("start.json"), read("finish.json")
        host, control = read("host.json"), read("configured.json")
        expect(host, source="local_host", assessment="checks_passed")
        expect(
            control,
            source="local_control",
            assessment="checks_passed",
            checks=start["catalog"]["checks"],
        )
        check(
            [c["label"] for c in host["checks"]]
            == ["Linux kernel", "Processor", "Host memory", "KVM device", "Host module"]
            and all(c["ok"] is True for c in host["checks"]),
            "Invalid host checks",
        )
        prelink = read("prelink-observation.json")
        expect(
            prelink["observation"],
            name_match=True,
            at_local=True,
            bound=False,
            permitted_by_local_route=True,
            inventory=EMPTY,
            runs=0,
            pools=0,
        )
        expect(
            prelink,
            final_native_pool_sha256=hashlib.sha256(
                (ROOT / "server/native_pool.py").read_bytes()
            ).hexdigest(),
        )
        check(
            prelink["initial_native_pool_sha256"] != prelink["final_native_pool_sha256"],
            "Missing prelink change",
        )
        equal(read("inventory.json"), EMPTY, "Provider recheck failed")
        connection(start, finish)
        first, last = history(start, finish)
        output = ledger(start, finish)
        cost = teardown(read("ec2.json"), read("recheck.json"), read("transfer.json"), first, last)
        return dict(
            verified=True,
            **output,
            gap_s=finish["loss"]["gap_s"],
            source_count=sources(file("sources.txt")),
            cleanup_verified=True,
            estimated_compute_ipv4_gp3_usd=cost,
            settled_charge_usd=None,
            scope="Recorded single-host connector restart, synthetic task",
        )
    except (
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        StopIteration,
        OverflowError,
        RecursionError,
    ):
        raise ValueError("Malformed BYOC evidence") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=DEFAULT)
    args = parser.parse_args()
    try:
        print(json.dumps(verify_bundle(args.bundle), indent=2))
    except (OSError, ValueError):
        print("FAIL: missing or inconsistent BYOC evidence", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
