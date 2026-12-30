"""Check the recorded BYOC web trial offline. Requires neither the SDK nor AWS.

The Mac and worker have different monotonic clocks. Cross-check observations
by run, machine, artifact and order, never by subtracting the two clocks.
These unsigned records cannot authenticate their origin or settle a bill.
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

from scripts.verify_byoc_native import BUDGET, EMPTY, WORKER, catalog, expect, teardown  # noqa: E402
from scripts.verify_fleet import NAMES, STRATEGIES, check, equal, instant  # noqa: E402
from scripts.verify_fleet import ms as nonnegative  # noqa: E402
from scripts.verify_intermission_native import counter, finite, unique_fields  # noqa: E402
from server import workload  # noqa: E402

DEFAULT = ROOT / "results/byoc-web"
# The single-worker trial predates the integrated Fleet UI. Pin the reverse
# edits independently of the bundle and check the current files before use.
WEB_DELTA_SHA256 = "e21519dae2dd212ec61bde486221725b054d0358715b54367f8aa4706e424e2b"
READY = "Virtax single server · ready · generation 2"
BROWSER_CHECKS = {
    "Dedicated owner workspace",
    "Admission waits for consent",
    "Selection alone cannot grant dispatch",
    "Explicit worker enrolled",
    "Explicit pool required",
    "One native guest on selected worker",
    "Bridge reports lost tunnel",
    "Still unavailable after lease expiry",
    "Transport alone cannot restore authority",
    "Same run, no further dispatch",
    "New grant for same worker",
    "Same job tested two forks",
    "Downloaded bytes match verified selection",
    "Grant removed, same job retained",
} | {
    f"{step} fits viewport"
    for step in (
        "01-consent 02-enrolled 03-submit 04-running 05-offline 05-offline-mobile "
        "06-stale 07-reconnected 08-comparison 09-download 10-unlinked"
    ).split()
}


def trail(record, order):
    rows = record["trail"]
    equal([r["kind"] for r in rows], order.split(), "Unexpected trial steps")
    stamps = [counter(r["ns"], 1) for r in rows]
    check(stamps == sorted(set(stamps)), "Non-monotonic trial steps")
    return {r["kind"]: r for r in rows}


def connection(web, browser, tunnel, during, output):
    check(re.fullmatch("[0-9a-f]{32}", web["session"]), "Missing controller session")
    counter(web["pid"], 1)
    expect(browser, run_id=output["run_id"], artifact_sha256=output["artifact_sha256"], errors=[])
    checks = browser["checks"]
    check(
        isinstance(checks, list) and set(checks) == BROWSER_CHECKS,
        "Missing browser checks",
    )
    local = trail(browser, "running offline restored reconnected selected unlinked")
    link = trail(tunnel, "connected dropped rebuilt closed")
    witness = web["witness"]
    first = dict(
        machine_id=witness["machine_id"],
        marker=witness["state"]["marker"],
        sha256=witness["state"]["sha256"],
    )
    expect(browser, first=first)
    expect(local["running"], **first)
    expect(local["reconnected"], generation=2)
    expect(local["selected"], sha256=output["artifact_sha256"])
    expect(local["offline"], status=503)
    expect(local["restored"], status="stale")
    check(
        link["connected"]["ns"]
        < local["running"]["ns"]
        < link["dropped"]["ns"]
        < local["offline"]["ns"]
        < link["rebuilt"]["ns"]
        < local["restored"]["ns"]
        < local["unlinked"]["ns"]
        < link["closed"]["ns"],
        "Browser observations outside tunnel window",
    )
    down_s = (link["rebuilt"]["ns"] - link["dropped"]["ns"]) / 1e9
    check(45 <= down_s < 600, "Tunnel did not outlast lease")
    remote = trail(
        web,
        "linked queued running silent stale reconnected review selected cancelled disconnected unlinked",
    )
    # The observer used an independent connection on the worker while
    # the browser tunnel was absent. Bind the sample to the same controller.
    expect(
        during,
        session=web["session"],
        pid=web["pid"],
        run_id=output["run_id"],
        live=True,
        last=remote["silent"],
    )
    check(
        remote["silent"]["ns"] < counter(during["ns"], 1) < remote["stale"]["ns"],
        "Controller observation outside worker silence",
    )
    expect(remote["queued"], run_id=output["run_id"])
    running = remote["running"]
    expect(running, machine_id=web["witness"]["machine_id"], observation_seconds=12)
    check(
        remote["stale"]["ns"] - running["ns"] > running["observation_seconds"] * 10**9,
        "Denial must outlast the initial observation interval",
    )
    for generation, kind in enumerate(("linked", "reconnected", "disconnected", "unlinked"), 1):
        expect(remote[kind], generation=generation)
    for step in ("silent", "stale", "reconnected"):
        expect(remote[step], dispatches=1)
    expect(web, cancelled=True)
    expect(remote["linked"], dispatches=0)
    expect(remote["selected"], sha256=output["artifact_sha256"])
    last_seen = remote["silent"]["last_seen"]
    for step, status in (("silent", "ready"), ("stale", "stale")):
        expect(remote[step], status=status, permitted=False, generation=1, last_seen=last_seen)
    for step in ("disconnected", "unlinked"):
        expect(remote[step], dispatches=sum(e["kind"] == "dispatch" for e in web["events"]))
    silent, stale, gap = (nonnegative(remote[k]["age_s"]) for k in ("silent", "stale", "reconnected"))
    elapsed = (remote["reconnected"]["ns"] - remote["linked"]["ns"]) / 1e9
    check(8 <= silent < 45 <= stale <= gap <= elapsed + 0.01, "Invalid heartbeat gap")
    (ready,) = (instant(e["at"]) for e in web["events"] if e["kind"] == "compute")
    check(
        gap <= (ready - instant(last_seen)).total_seconds()
        and instant(web["pool"]["last_seen"]) > instant(last_seen),
        "Inconsistent lease renewal",
    )
    check(
        abs((remote["stale"]["ns"] - remote["silent"]["ns"]) / 1e9 - (stale - silent)) < 1,
        "Inconsistent grant ages",
    )
    expect(web["pool"], pool_id="linux", nodes=[WORKER], status="unlinked", generation=4)
    equal(web["inventory"], EMPTY, "Virtax cleanup incomplete")
    return dict(tunnel_down_s=round(down_s, 3), heartbeat_gap_s=gap, browser_checks=len(set(checks)))


def history(events, run):
    """Reconstruct dispatch, release and settlement from the ledger, including polling."""
    times = [instant(e["at"]) for e in events]
    seq = [counter(e["seq"], 1) for e in events]
    check(
        seq == sorted(set(seq))
        and times == sorted(times)
        and all(e["run_id"] == run["id"] for e in events),
        "Foreign or reordered events",
    )
    check(
        instant(run["created_at"]) <= times[0] < times[-1] < instant(run["deadline_at"]),
        "Invalid job window",
    )
    rows = iter(events)

    def take(kind, detail=None):
        row = next(rows)
        expect(row, kind=kind)
        if detail is not None:
            expect(row, detail=detail)
        return instant(row["at"])

    take("queued", "synthetic/timers · fixture · 600s deadline")
    take("placement", "Bound to linux · generation 1 · native Virtax")
    started = None
    for op in run["operations"]:
        kind = op["kind"]
        if kind == "policy":
            expect(op, attempts=0)
            if op["params"]["allowed"]:
                take("authority", READY + " · review again under policy v2")
                ready = take("compute", READY)
                check((ready - started).total_seconds() >= 45, "Lease could not expire after start")
            else:
                take("policy", "Publication revoked · policy v3")
                take("cleaning")
            continue
        if kind == "select":
            take("review")
            take("running")
        epoch = 1 if kind == "start" else 2
        place = "Control plane" if kind == "destroy" else f"{WORKER} · pool generation {epoch}"
        attempts = counter(op["attempts"], 1)
        check(attempts <= len(events) and (kind != "start" or attempts == 1), "Invalid dispatch count")
        for i in range(attempts):
            if i:
                take("waiting")
            take("dispatch", f"{place} · {kind}")
            take("release", "Slot 1")
        detail = f"{kind} · succeeded"
        if state := op["result"].get("state"):
            detail += f" · {state['passed']}/{state['total']} tests · {state['sha256'][:12]}"
        settled = take("operation", detail)
        check(instant(op["created_at"]) <= instant(op["finished_at"]) <= settled, "Invalid settlement")
        if kind == "start":
            started = settled
        elif kind == "select":
            take("review")
    take("cancelled")
    check(next(rows, None) is None, "Unexpected events after cancellation")
    return times[0], times[-1]


def ledger(web):
    first, reviewed, selected, final = (web[k] for k in ("first", "reviewed", "selected", "run"))
    rid = first["id"]
    check(re.fullmatch("run_[a-f0-9]{32}", rid), "Invalid run ID")
    for snapshot, version, count in ((first, 1, 1), (reviewed, 2, 9), (selected, 2, 10), (final, 3, 17)):
        expect(
            snapshot,
            id=rid,
            provider="virtax",
            tenant="atlas",
            task="duration",
            budget_limit=1,
            budget=BUDGET,
            reservations=[],
            receipts=[],
            policy=snapshot["policies"][-1],
            policies=final["policies"][:version],
            operations=final["operations"][:count],
            created_at=first["created_at"],
            deadline_at=first["deadline_at"],
        )
        expect(snapshot["policy"], version=version, allowed=version < 3)
        for key in ("branches", "checkpoints", "resources", "operations", "policies"):
            check(all(row["run_id"] == rid for row in snapshot[key]), "Foreign " + key)
    branches, points = reviewed["branches"], reviewed["checkpoints"]
    main, _, winner = branches
    marker = main["state"]["marker"]
    check(re.fullmatch("[a-f0-9]{32}", marker), "Missing guest marker")
    baseline = dict(workload.execute("baseline"), marker=marker)
    expect(web["witness"], machine_id=main["machine_id"], worker_id=WORKER, state=baseline)
    expect(first, branches=[main], checkpoints=[], selected=None)
    expect(reviewed, selected=None)
    expect(selected, branches=branches, checkpoints=points, resources=reviewed["resources"])
    expect(
        final,
        selected=selected["selected"],
        checkpoints=points,
        branches=[dict(b, worker_id=None, phase="uncertain") for b in branches],
        resources=[dict(r, destroyed=True) for r in reviewed["resources"]],
    )
    check(
        len({b["id"] for b in branches}) == len({p["id"] for p in points}) == 3,
        "Duplicate branch or checkpoint",
    )
    for branch, cp, name, strategy in zip(branches, points, NAMES, STRATEGIES["duration"], strict=True):
        expect(
            branch,
            name=name,
            generation=1,
            worker_id=WORKER,
            phase="running",
            checkpoint_id=None if branch is main else points[0]["id"],
            state=workload.execute(strategy, baseline),
        )
        expect(
            cp, branch_id=branch["id"], generation=1, simulated=False, shared_ready=None, state=baseline
        )
    state = winner["state"]
    expect(state, passed=8, total=8)
    expect(
        selected["selected"],
        run_id=rid,
        branch_id=winner["id"],
        generation=1,
        sha256=state["sha256"],
        source=state["source"],
    )
    allocations(first, reviewed, final, baseline)
    return dict(run_id=rid, tests_passed=state["passed"], artifact_sha256=state["sha256"])


def allocations(first, reviewed, final, baseline):
    """Bind each machine and Point to the creating operation and its cleanup."""
    main, a, b = reviewed["branches"]
    points = reviewed["checkpoints"]
    operations = final["operations"]
    seq = [counter(o["seq"], 1) for o in operations]
    check(
        seq == sorted(set(seq)) and len({o["id"] for o in operations}) == 17, "Operation identity reused"
    )
    resources = {r["id"]: r for r in reviewed["resources"]}
    check(
        len(resources) == len(reviewed["resources"]) == 6
        and len({r["disk_id"] for r in resources.values() if r["kind"] == "machine"}) == 3,
        "Expected three isolated disks and three Points",
    )
    pending = iter(operations)

    def take(kind, branch=None, **params):
        op = next(pending)
        if branch:
            params.update(branch_id=branch["id"], generation=1)
        expect(op, kind=kind, status="succeeded", params=params, error=None)
        return op

    def create(branch):
        op = (
            take("start", provider="virtax")
            if branch is main
            else take("fork", main, checkpoint_id=points[0]["id"], name=branch["name"])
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
            disk_id=disk,
            worker_id=WORKER,
            state=baseline,
            architecture="x86-64",
            image="docker.io/library/python:3.12-slim" if branch is main else None,
        )

    def capture(branch, point):
        op = take("checkpoint", branch)
        pid = point["point_id"]
        check(pid.startswith("pnt_"), "Invalid Point identity")
        expect(resources[pid], kind="point", operation_id=op["id"], destroyed=False, removing=False)
        expect(op, allocation={"point_id": pid})
        expect(op["result"], checkpoint_id=point["id"], point_id=pid, evidence="verified before capture")

    create(main)
    expect(first, resources=[resources[main["machine_id"]]])
    expect(take("policy", allowed=True)["result"], version=2, allowed=True)
    capture(main, points[0])
    create(a)
    create(b)
    for branch, point in zip((a, b), points[1:], strict=True):
        capture(branch, point)
        op = take("mutate", branch, strategy=branch["state"]["strategy"])
        expect(op["result"], branch_id=branch["id"], worker_id=WORKER, state=branch["state"])
    expect(take("select", b)["result"], branch_id=b["id"], worker_id=WORKER, state=b["state"])
    expect(take("policy", allowed=False)["result"], version=3, allowed=False)
    for resource in sorted(resources.values(), key=lambda r: (r["kind"], r["id"])):
        take("destroy", resource_id=resource["id"])
    check(next(pending, None) is None, "Unexpected operation")


def read_source(src):
    check(src.resolve() == src and src.is_file(), "Invalid source path")
    return src.read_bytes()


def web_delta():
    raw = read_source(ROOT / "docs/byoc-web-sources.json")
    check(hashlib.sha256(raw).hexdigest() == WEB_DELTA_SHA256, "Web source delta mismatch")
    return json.loads(raw, object_pairs_hook=unique_fields)


def restored_web_source(raw, delta):
    """Reconstruct the trial file in memory using zero-based, half-open line spans."""
    check(hashlib.sha256(raw).hexdigest() == delta["current_sha256"], "Current UI digest mismatch")
    lines = raw.decode("utf-8").splitlines(keepends=True)
    for start, stop, original in reversed(delta["restore"]):
        lines[start:stop] = [original]
    return "".join(lines).encode("utf-8")


def sources(path, *, web=False):
    """Never resolve a path supplied by a manifest until it matches the trial's file set."""
    if web:
        files = (
            "Cloud.tsx Dialogs.tsx Fleet.tsx Graph.tsx Intermission.tsx Invoice.tsx JobDetail.tsx "
            "Overview.tsx Panels.tsx ProofLab.tsx Records.tsx RestoreEvidence.tsx cloud.css "
            "detail.css evidence.ts fleet.css intermission.css invoice.css jobs.tsx main.tsx "
            "model.ts overview.css records.css style.css workspace.ts"
        )
        expected = {"web/src/" + f for f in files.split()} | {
            "scripts/byoc_web.py",
            "scripts/browser-byoc-native.cjs",
            "web/package-lock.json",
            "web/index.html",
        }
    else:
        scripts = "byoc_native.py byoc_service.py compute_check.py resident_native.py preflight.sh"
        modules = (
            "__init__.py access.py actions.py compatibility.py compute.py controller.py db.py fleet.py "
            "fleet.sql intermission.py intermission_policy.py invoice.py jobs.py local.py native.py "
            "native_pool.py po.py provider.py publish.py receiver.py recovery.py schema.sql web_pool.py workload.py"
        )
        expected = {"scripts/" + f for f in scripts.split()} | {"server/" + f for f in modules.split()}
        expected.add("requirements.txt")
    delta = web_delta() if web else {}
    total = len(expected)
    for row in path.read_text(encoding="utf-8").splitlines():
        digest, name = row.split("  ")
        check(name in expected, "Unexpected source path")
        expected.remove(name)
        raw = read_source(ROOT / name)
        if name in delta:
            raw = restored_web_source(raw, delta[name])
        check(hashlib.sha256(raw).hexdigest() == digest, "Source digest mismatch")
    check(not expected, "Missing source")
    return total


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
        web = read("web.json")
        host, control = read("host.json"), read("configured.json")
        catalog(web["catalog"])
        expect(web["catalog"], kind="host", name="Virtax single server", capabilities=["Single worker"])
        expect(host, source="local_host", assessment="checks_passed")
        expect(
            control, source="local_control", assessment="checks_passed", checks=web["catalog"]["checks"]
        )
        check(
            [c["label"] for c in host["checks"]]
            == ["Linux kernel", "Processor", "Host memory", "KVM device", "Host module"]
            and all(c["ok"] is True for c in host["checks"]),
            "Invalid host checks",
        )
        output = ledger(web)
        first, last = history(web["events"], web["run"])
        loss = connection(
            web, read("browser.json"), read("tunnel.json"), read("during-loss.json"), output
        )
        equal(read("inventory.json"), EMPTY, "Provider recheck failed")
        cost = teardown(read("ec2.json"), read("recheck.json"), read("transfer.json"), first, last)
        return dict(
            verified=True,
            **output,
            **loss,
            source_count=sources(file("sources.txt")),
            web_source_count=sources(file("web-sources.txt"), web=True),
            controller_observed_live=True,
            cleanup_verified=True,
            estimated_compute_ipv4_gp3_usd=cost,
            settled_charge_usd=None,
            scope="Recorded browser tunnel loss and reconnection on one live controller, synthetic task",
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
        raise ValueError("Malformed BYOC web evidence") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=DEFAULT)
    args = parser.parse_args()
    try:
        print(json.dumps(verify_bundle(args.bundle), indent=2))
    except (OSError, ValueError):
        print("FAIL: missing or inconsistent BYOC web evidence", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
