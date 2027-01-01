"""Recheck a recorded two-worker recovery offline. No SDK, credentials or network.

These checks cannot authenticate an unsigned run or settle a bill.
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts.verify_byoc_native import EMPTY, SDK, expect, trial_digest, worker_delta  # noqa: E402
from scripts.verify_byoc_web import web_delta  # noqa: E402
from scripts.verify_fleet import check, equal, instant, ms  # noqa: E402
from scripts.verify_intermission_native import counter, finite, unique_fields  # noqa: E402
from server import workload  # noqa: E402

DEFAULT = ROOT / "results/byoc-pair"
SOURCE, TARGET = "worker-1", "worker-0"
KINDS = "start policy checkpoint mutate checkpoint mutate restore mutate mutate select".split()
KINDS += ["destroy"] * 4


def fingerprint(state):
    return {key: state[key] for key in ("progress", "strategy", "sha256", "marker", "passed", "total")}


def ledger(report, run):
    rid = report["run_id"]
    check(re.fullmatch("run_[0-9a-f]{32}", rid), "Missing run identity")
    expect(report, stage="released", version=SDK, worker=TARGET, generation=2, safe_to_drain=False)
    expect(report, inventory=EMPTY, error=None)
    for node, wanted in zip(report["nodes"], (SOURCE, TARGET), strict=True):
        expect(node, id=wanted, health="alive", cpu=4)
        counter(node["memory_mib"], 4096)
    labels = ["Control", "Topology", "Version"]
    for i in (1, 2):
        labels.extend(f"Worker {i}" + suffix for suffix in ("", " build", " CPU", " resources"))
    equal([c["label"] for c in report["checks"]], labels + ["Storage"], "Missing compatibility check")
    check(all(c["ok"] is True for c in report["checks"]), "Unverified worker or cluster")
    counter(report["pool_bytes"], 8 << 30)
    budget = dict(limit=0, held=0, spent=0)
    expect(
        run,
        id=rid,
        tenant="atlas",
        provider="virtax",
        task="duration",
        budget_limit=budget["limit"],
        budget=budget,
        receipts=[],
        reservations=[],
    )
    for table in ("operations", "policies", "resources", "checkpoints", "branches"):
        check(all(row["run_id"] == rid for row in run[table]), "Foreign " + table)
    initial, current = run["policies"]
    expect(initial, version=1, allowed=True)
    expect(current, version=2, allowed=False)
    equal(run["policy"], current, "Authority changed")
    ops = run["operations"]
    equal([op["kind"] for op in ops], KINDS, "Unexpected operation sequence")
    seq = [counter(op["seq"], 1) for op in ops]
    check(seq == sorted(set(seq)) and len({op["id"] for op in ops}) == len(seq), "Reused operation")
    last = instant(run["created_at"])
    for i, op in enumerate(ops):
        begin, end = instant(op["created_at"]), instant(op["finished_at"])
        check(
            last <= begin <= end
            and abs((end - begin).total_seconds() * 1000 - ms(op["elapsed_ms"])) < 0.01,
            "Invalid operation timing",
        )
        # Start and the no-effects policy are committed together, before dispatch.
        if i == 1:
            check(end <= instant(ops[0]["finished_at"]), "Policy applied after launch")
        last = begin if i == 0 else max(end, instant(ops[0]["finished_at"]))
        if i == 7:
            expect(
                op,
                status="denied",
                attempts=0,
                result=None,
                allocation=None,
                error="Stale or unknown branch generation",
            )
        else:
            expect(op, status="succeeded", error=None)
            if op["kind"] != "policy":
                counter(op["attempts"], 1)
    expect(ops[0], params={"provider": "virtax"})
    expect(ops[1], attempts=0, params={"allowed": False}, result=dict(version=2, allowed=False))

    # Only execute trusted local fixtures. Guest code and diffs are observations.
    marker = report["source"]["marker"]
    check(re.fullmatch("[0-9a-f]{32}", marker), "Invalid guest marker")
    base = dict(workload.execute("baseline"), marker=marker)
    saved = workload.execute("quick", base)
    final = workload.execute("robust", saved)
    (branch,) = run["branches"]
    first, latest = run["checkpoints"]
    bid = branch["id"]
    old = dict(branch_id=bid, generation=1)
    new = dict(branch_id=bid, generation=2)
    resources = {r["id"]: r for r in run["resources"]}
    check(
        len(resources) == len(run["resources"]) == 4 and first["id"] != latest["id"], "Duplicate object"
    )
    for point, cp, op, state in zip(
        report["points"], (first, latest), (ops[2], ops[4]), (base, saved), strict=True
    ):
        pid = cp["point_id"]
        check(pid.startswith("pnt_"), "Invalid native Point")
        expect(point, id=pid, ready=True, **fingerprint(state))
        # The shared-readiness witness is independent of the generic checkpoint row.
        expect(cp, **old, state=state, simulated=False, shared_ready=None)
        expect(op, params=old, allocation=dict(point_id=pid))
        expect(op["result"], point_id=pid, checkpoint_id=cp["id"], evidence="verified before capture")
        expect(resources[pid], kind="point", operation_id=op["id"], disk_id=None)
    expect(report, chosen=latest["point_id"])
    expect(ops[6], params=dict(old, checkpoint_id=latest["id"]))
    expect(ops[6]["result"], policy_version=2, allowed=False, budget=budget, receipt_count=0)
    src, dst = report["source"]["machine_id"], report["restored"]["machine_id"]
    check(
        src != dst and ops[0]["result"]["disk_id"] != ops[6]["result"]["disk_id"],
        "Expected a replacement",
    )
    for op, mid, node, state in ((ops[0], src, SOURCE, base), (ops[6], dst, TARGET, saved)):
        disk = op["result"]["disk_id"]
        check(mid.startswith("mch_") and disk.startswith("dsk_"), "Invalid VM or disk")
        expect(resources[mid], kind="machine", operation_id=op["id"], disk_id=disk)
        expect(op["allocation"], machine_id=mid, disk_id=disk, disk_intent=True, machine_requested=True)
        expect(op["result"], branch_id=bid, machine_id=mid, worker_id=node, state=state)
    expect(report["source"], **fingerprint(final))
    expect(report["restored"], **fingerprint(saved))
    expect(report["final"], machine_id=dst, **fingerprint(final))
    for i, node, state in (
        (3, SOURCE, saved),
        (5, SOURCE, final),
        (8, TARGET, final),
        (9, TARGET, final),
    ):
        params = dict(old if i < 6 else new)
        if i != 9:
            params["strategy"] = state["strategy"]
        expect(ops[i], params=params)
        expect(ops[i]["result"], branch_id=bid, worker_id=node, state=state)
    expect(ops[7], params=dict(old, strategy="baseline"))
    expect(
        branch,
        name="main",
        machine_id=dst,
        generation=2,
        checkpoint_id=latest["id"],
        worker_id=None,
        phase="uncertain",
        state=final,
    )
    expect(run["selected"], **new, run_id=rid, source=final["source"], sha256=final["sha256"])
    equal(sorted(op["params"]["resource_id"] for op in ops[10:]), sorted(resources), "Missing destroy")
    for resource in resources.values():
        expect(resource, destroyed=True, removing=False)
    return dict(
        run_id=rid,
        point_id=latest["point_id"],
        replayed_edits=final["progress"] - saved["progress"],
        tests_passed=final["passed"],
        artifact_sha256=final["sha256"],
    )


def browser(record, report):
    expect(record, errors=[], requests=["/api/link", "/api/run", "/api/release"])
    fields = "run_id source restored final points chosen generation worker safe_to_drain".split()
    expect(record, **{k: report[k] for k in fields})
    expect(record["armed"], source=report["source"], points=report["points"])
    stages = record["stages"]
    rows = record["trail"]
    equal([r["kind"] for r in rows], stages, "Unexpected browser stages")
    order = "inventory linked armed complete rejoined released".split()
    equal([s for s in stages if s in order], order, "Missing browser observation")
    # Polling can miss stages, never observe them backwards. Browser and
    # controller monotonic clocks are independent.
    host = iter(e["kind"] for e in report["events"])
    times = [counter(r["ns"], 1) for r in rows]
    check(times == sorted(set(times)) and all(s in host for s in stages), "Invalid browser timeline")
    expect(rows[stages.index("armed")], generation=1, worker=SOURCE)
    expect(rows[stages.index("complete")], generation=2, worker=TARGET)
    expect(rows[stages.index("rejoined")], generation=2, worker=TARGET)
    required = {
        "Two dedicated Virtax workers",
        "Dispatch disabled before consent",
        "Selecting both workers still requires consent",
        "Both enrolled workers alive",
        "Newer ready Point and subsequent edit",
        "Latest shared Point selected",
        "Same run on alternate VM",
        "Point marker and file recovered",
        "One edit rewound",
        "Replay reached matching 8/8 result",
        "No automatic drain claim",
        "Dead and fence events precede verification",
        "Released inventory empty",
        "No browser recovery or duplicate write",
        "No browser errors",
    }
    shots = "01-consent 02-linked 03-armed 04-complete 05-rejoined 06-released".split()
    required.update(name + " fits viewport" for name in shots)
    check(
        len(record["checks"]) == len(required) and set(record["checks"]) == required,
        "Browser checks differ",
    )
    return len(required)


def outage(report, run, interruption, armed, complete):
    events = report["events"]
    ids = [e["kind"] for e in events]
    expected = (
        "inventory linked queued running capturing running running capturing running running "
        "armed dead fenced restoring verified complete rejoined releasing released"
    ).split()
    equal(ids, expected, "Unexpected host recovery order")
    # The external observer fetched these snapshots on either side of the
    # outage before requesting StopInstances and StartInstances respectively.
    common = {k: v for k, v in report.items() if k != "inventory"}
    before = dict(
        common,
        stage="armed",
        events=events[: ids.index("armed") + 1],
        worker=SOURCE,
        generation=1,
        chosen=None,
        restored=None,
        final=None,
    )
    dead_nodes = [dict(common["nodes"][0], health="dead"), common["nodes"][1]]
    after = dict(common, stage="complete", events=events[: ids.index("complete") + 1], nodes=dead_nodes)
    equal(armed, before, "Pre-interruption state or history changed")
    equal(complete, after, "Missing replay on survivor during outage")
    host = {e["kind"]: e for e in events}
    times = [instant(e["at"]) for e in events]
    elapsed = [ms(e["ms"]) for e in events]
    check(times == sorted(set(times)) and elapsed == sorted(set(elapsed)), "Invalid host timeline")
    for i, point in ((5, 1), (8, 2)):
        expect(events[i], detail=f"Point {point} verified shared-ready")
    check(
        all(
            abs((t - times[0]).total_seconds() * 1000 - (v - elapsed[0])) < 100
            for t, v in zip(times, elapsed)
        ),
        "Host clocks disagree",
    )
    host_at = {k: instant(e["at"]) for k, e in host.items()}
    # EC2 polling may first report stopped *after* recovery. Require no restart
    # until the replacement has replayed its edit and selected the result.
    observed = [instant(e["at"]) for e in interruption]
    raw = [counter(e["ns"], 1) for e in interruption]
    check(observed == sorted(set(observed)) and raw == sorted(set(raw)), "Reordered EC2 observations")
    faults = [e["event"] for e in interruption]
    steps = "stop_requested_skip_os_shutdown stopped start_same_id running_same_instance verified_pinned_key_and_new_boot".split()
    check(faults in (steps, [steps[0], "stopping", *steps[1:]]), "Missing EC2 stop and restart evidence")
    expect(interruption[0], worker=SOURCE, run_id=run["id"], machine_id=report["source"]["machine_id"])
    requested, stopped, restart, running, pinned = (observed[faults.index(k)] for k in steps)
    check(requested < stopped <= restart < running <= pinned, "Incomplete reboot")
    ops = run["operations"]
    for i, j in ((2, 4), (4, 7)):
        check(
            times[j]
            < instant(ops[i]["created_at"])
            <= instant(ops[i]["finished_at"])
            <= times[j + 1]
            < instant(ops[i + 1]["created_at"])
            <= instant(ops[i + 1]["finished_at"])
            <= times[j + 2],
            "Capture and edit boundaries disagree",
        )
    check(
        instant(ops[5]["finished_at"]) <= host_at["armed"] < requested < host_at["dead"]
        and host_at["dead"]
        <= instant(ops[6]["created_at"])
        <= host_at["fenced"]
        <= host_at["restoring"]
        <= instant(ops[6]["finished_at"])
        <= host_at["verified"]
        <= instant(ops[7]["created_at"])
        and instant(ops[9]["finished_at"]) <= host_at["complete"] < restart < host_at["rejoined"]
        and host_at["rejoined"]
        <= instant(ops[10]["created_at"])
        < instant(ops[-1]["finished_at"])
        <= host_at["released"],
        "Recovery outside source outage",
    )
    return dict(
        stop_request_to_dead_approx_ms=round((host_at["dead"] - requested).total_seconds() * 1000, 3),
        dead_to_verified_ms=round(host["verified"]["ms"] - host["dead"]["ms"], 3),
        dead_to_complete_ms=round(host["complete"]["ms"] - host["dead"]["ms"], 3),
    )


def teardown(ec2, recheck, run):
    expect(
        ec2,
        count=2,
        states=["terminated", "terminated"],
        release=SDK,
        instance_type="c7i.xlarge",
        cap_usd=0.2,
        settled_charge_usd=None,
        by_id_checked=True,
        ssh_verified=True,
        remaining={
            "volumes": 0,
            "network-interfaces": 0,
            "nonterminated": 0,
            "security-groups": 0,
            "key_pairs": 0,
            "addresses": 0,
        },
        volume="80 GiB encrypted gp3 per host",
        gp3_throughput_mib_s=500,
        ipv4_count=2,
        terminate_on_shutdown=True,
        encrypted_delete_on_termination=True,
        host_timer_verified=True,
        ssh_key_pair_imported=False,
        ssh_prefix=32,
    )
    expect(
        recheck,
        states=["terminated", "terminated"],
        instance_address_detached=True,
        tagged_addresses=0,
        tagged_key_pairs=0,
        by_tag_and_id={"network-interfaces": 0, "volumes": 0, "security-groups": 0},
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
    start, end = instant(ec2["launch"]), instant(ec2["verified"])
    check(
        instant(ec2["credits_before"]["checked"])
        < start
        < instant(run["created_at"])
        < instant(run["operations"][-1]["finished_at"])
        < instant(ec2["termination_requested"])
        < end
        <= instant(recheck["checked"])
        and end <= instant(ec2["credits_after"]["checked"]),
        "Outside host or credit window",
    )
    elapsed = (end - start).total_seconds()
    equal(
        [ec2["rates"][k]["usd"] for k in ("ec2", "ipv4", "gp3", "gp3_throughput")],
        [0.1785, 0.005, 0.08, 0.04],
        "Wrong recorded rates",
    )
    # Match the recorder's conservative restart allowance on both hosts.
    hourly = 0.1785 + 0.005 + 0.08 * 80 / 720 + 0.04 * 375 / 720
    cost = round(hourly * 2 * (elapsed + 60) / 3600, 6)
    expect(ec2, elapsed_s=round(elapsed, 3), estimated_compute_ipv4_gp3_usd=cost)
    check(cost < ec2["cap_usd"], "Over budget")
    return cost


def sources(path, *, web=False):
    if web:
        required = {
            "scripts/pair_web.py",
            "scripts/browser-byoc-pair.cjs",
            "scripts/pair_record.cjs",
            "web/pair.html",
            "web/package-lock.json",
        }
    else:
        modules = "__init__.py actions.py compatibility.py controller.py db.py local.py native.py pair_pool.py provider.py recovery.py schema.sql workload.py"
        scripts = "compute_check.py pair_service.py resident_native.py preflight.sh"
        required = {"server/" + name for name in modules.split()} | {
            "scripts/" + name for name in scripts.split()
        }
        required.add("requirements.txt")
    delta = web_delta() if web else worker_delta(ROOT)
    count = len(required)
    for line in path.read_text().splitlines():
        digest, name = line.split("  ")
        check(name in required, "Unexpected or duplicate manifest path")
        required.remove(name)
        src = ROOT / name
        check(
            trial_digest(src, name, delta) == digest,
            "Source mismatch",
        )
    check(not required, "Incomplete manifest")
    return count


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
            file(name + ".json").read_bytes(),
            object_pairs_hook=unique_fields,
            parse_float=finite,
            parse_constant=finite,
        )

    try:
        report, run = read("report"), read("ledger")
        result = ledger(report, run)
        timing = outage(report, run, read("interruption"), read("armed"), read("complete"))
        checks = browser(read("browser"), report)
        equal(read("inventory"), EMPTY, "Incomplete Virtax cleanup")
        cost = teardown(read("ec2"), read("recheck"), run)
        return dict(
            verified=True,
            **result,
            **timing,
            browser_checks=checks,
            source_count=sources(file("sources.txt")),
            web_source_count=sources(file("web-sources.txt"), web=True),
            cleanup_verified=True,
            estimated_compute_ipv4_gp3_usd=cost,
            settled_charge_usd=None,
            safe_to_drain=False,
            scope="Recorded single source loss. Control and shared storage survived.",
        )
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError, RecursionError):
        raise ValueError("Malformed BYOC recovery evidence") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=DEFAULT)
    args = parser.parse_args()
    try:
        print(json.dumps(verify_bundle(args.bundle), indent=2))
    except (ValueError, OSError):
        print("FAIL: missing or inconsistent two-worker recovery evidence", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
