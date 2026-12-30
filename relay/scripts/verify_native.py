"""Check consistency of the recorded native trial offline. No VM calls or guest code execution.

This checks what the files record. It cannot authenticate the host or provider.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[1] / "results" / "aws"
FILES = ("trial.json", "run.json", "run-after.json")
MAIN, QUICK, FULL = "main", "quick-fix", "full-fix"


class Mismatch(ValueError):
    pass


def check(ok, label):
    if not ok:
        raise Mismatch(label)


def fingerprint(state):
    return {k: state[k] for k in ("marker", "progress", "sha256", "strategy", "passed", "total")}


def expect(record, label, **fields):
    check(all(record[k] == v for k, v in fields.items()), label)


def artifacts(trial, branches):
    base, partial, winner = (branches[n]["state"] for n in (MAIN, QUICK, FULL))
    states = (base, partial, winner)
    check(len(trial["artifacts"]) == len({s["sha256"] for s in states}) == 3, "Files")
    check(bool(base["marker"]), "Missing memory marker")
    for state, strategy, progress, passed in zip(
        states, ("baseline", "quick", "robust"), (1, 2, 2), (3, 6, 8)
    ):
        digest = hashlib.sha256(state["source"].encode()).hexdigest()
        check(digest == state["sha256"], "Artifact digest")
        tests = state["tests"]
        expect(trial["artifacts"][digest], "Artifact contents", source=state["source"], tests=tests)
        expect(state, "Continuity", marker=base["marker"], strategy=strategy, progress=progress)
        outcomes = [t["expected"] == t["actual"] for t in tests]
        check([t["passed"] for t in tests] == outcomes, "Test outcomes")
        check(
            state["total"] == len(tests) == 8 and state["passed"] == sum(outcomes) == passed,
            "Score",
        )
    return states


def verify(trial, run, after):
    check(run == after, "Run changed across controller restart")
    check(trial["requested_provider"] == trial["provider"] == run["provider"] == "virtax", "Provider")
    expect(trial, "Trial identity", effect_service="mock", run_id=run["id"], passed=True)
    checks, steps, ops = trial["checks"], trial["steps"], run["operations"]
    names = {c["name"] for c in checks if c["passed"] is True}
    check(len(checks) == len(names) == 30 and "failure" not in trial, "Trial checks")
    check(len(steps) == len(ops) == len({o["id"] for o in ops}) == 40, "Operation count")
    tables = "branches checkpoints operations resources policies receipts reservations"
    for table in tables.split():
        check(all(row["run_id"] == run["id"] for row in run[table]), "Foreign run reference")
    for table in ("resources", "reservations", "receipts"):
        check(run[table] == trial[table], "Ledger mismatch")

    branches = {b["name"]: b for b in run["branches"]}
    check(len(run["branches"]) == len({b["id"] for b in branches.values()}) == 3, "Branch identities")
    base, partial, winner = artifacts(trial, branches)
    (receipt,) = run["receipts"]
    policies = [(p["version"], p["allowed"]) for p in run["policies"]]
    check(policies == [(1, True), (2, False), (3, True)], "Policy history")
    check(run["policy"] == run["policies"][-1], "Current policy")
    allocations, machines, generations = {}, {}, {}
    version = 1
    spent = held = 0
    records = iter(zip(steps, ops))

    def take(kind, branch=None, state=None, *, status="succeeded", reason=None, **params):
        """Consume one paired HTTP observation and database operation in scenario order."""
        nonlocal version, spent, held
        s, o = next(records)
        label = f"{kind} {branch or ''}".strip()
        expect(s, label, operation_id=o["id"], kind=kind, status=status, branch=branch)
        keys = "kind status attempts allocation error created_at finished_at elapsed_ms"
        check(all(s[k] == o[k] for k in keys.split()), label + " operation")
        if branch:
            params.update(branch_id=branches[branch]["id"], generation=generations[branch])
        if kind == "destroy":
            params["resource_id"] = o["params"]["resource_id"]
        request = params if kind == "start" else {"kind": kind, **params}
        if kind == "effect":
            params.setdefault("simulate", "normal")
        check(request == s["request"] and params == o["params"], label + " request")
        result = o["result"] or {}
        if state is not None:
            check(result["state"] == state, label + " observed state")
        if kind in ("start", "fork", "restore"):
            target = MAIN if kind == "start" else params.get("name", branch)
            machines[target] = result["machine_id"]
            generations[target] = generations.get(target, 0) + 1
            expect(result, label, branch_id=branches[target]["id"])
            check(
                result["worker_id"] and result["machine_id"].startswith("mch_"),
                label + " placement",
            )
            check(result["disk_id"].startswith("dsk_"), label + " boot disk")
        elif kind in ("inspect", "mutate", "wake", "hibernate", "select"):
            check(result["branch_id"] == params["branch_id"], label + " branch")
        if kind in ("start", "fork", "restore", "checkpoint"):
            resource = "point" if kind == "checkpoint" else "machine"
            rid, disk = result[resource + "_id"], result.get("disk_id")
            allocation = o["allocation"]
            check(allocation[resource + "_id"] == rid and allocation.get("disk_id") == disk, label)
            allocations[rid] = (resource, disk, o["id"])
        if kind == "inspect":
            expect(s, label, machine_id=machines[branch], worker_id=result["worker_id"])
            check(s["state"] == fingerprint(state), label + " fingerprint")
        if kind == "policy":
            version += 1
            check(result == dict(allowed=params["allowed"], version=version), "Policy change")
        if kind == "effect":
            check(s["outcome"] == (o["result"] or o["error"]), "Effect observation")
            if reason:
                check(o["error"].startswith(reason), "Effect reason")
            if status == "succeeded":
                expect(result, label, receipt_id=receipt["id"], effect_key="publish-001")
                expect(result, label, version=1, reused=bool(spent))
                spent = 1
            if status == "review":
                held = 1
        budget = dict(limit=2, spent=spent, held=held)
        authority = dict(allowed=version != 2, policy_version=version, budget=budget)
        expect(s, label + " ledger", **authority, receipt_ids=[receipt["id"]] if spent else [])
        if kind in ("hibernate", "wake", "restore"):
            authority["receipt_count"] = spent
            expect(result, label, **authority)
            check(s["authority"] == authority, label + " authority")
        if kind in ("hibernate", "wake"):
            sleeping = kind == "hibernate"
            phase = "hibernated" if sleeping else "running"
            worker = result["worker_id"]
            check(worker is None if sleeping else worker, label + " worker")
            expect(result, label, machine_id=machines[FULL], phase=phase)
            expect(s, label, machine_id=machines[FULL], phase=phase, worker_id=worker)
        return o

    def capture(branch, state, index):
        result = take("checkpoint", branch)["result"]
        cp = run["checkpoints"][index]
        ids = dict(id=result["checkpoint_id"], point_id=result["point_id"])
        ids["branch_id"] = branches[branch]["id"]
        check(cp["point_id"].startswith("pnt_"), "Native Point")
        expect(cp, "Point state", **ids, generation=1, state=state)
        expect(trial["checkpoints"][index], "Point observation", **ids, state=fingerprint(state))
        return cp["id"]

    def denied(branch, key, reason):
        take("effect", branch, effect_key=key, status="denied", reason=reason)

    check(len(run["checkpoints"]) == len(trial["checkpoints"]) == 2, "Point count")
    take("start", state=base, provider="virtax")
    take("inspect", MAIN, base)
    original = capture(MAIN, base, 0)
    for branch in (QUICK, FULL):
        take("fork", MAIN, base, name=branch, checkpoint_id=original)
        take("inspect", branch, base)
    take("mutate", QUICK, partial, strategy="quick")
    take("inspect", QUICK, partial)
    patched = capture(QUICK, partial, 1)
    check(original != patched, "Point identities")
    take("inspect", FULL, base)  # Isolation 1
    take("mutate", FULL, winner, strategy="robust")
    take("inspect", FULL, winner)
    take("inspect", QUICK, partial)  # Isolation 2
    first = take("effect", QUICK, effect_key="publish-001", simulate="lost_ack")
    check(first["attempts"] >= 2, "Lost acknowledgement")
    expect(receipt, "Receipt", operation_id=first["id"], version=1, effect_key="publish-001")
    take("effect", FULL, effect_key="publish-001")
    take("hibernate", FULL)
    denied(FULL, "asleep", "Effect requires a running branch")
    take("policy", allowed=False)
    take("wake", FULL, winner)
    take("inspect", FULL, winner)
    denied(FULL, "awake", "Report permission revoked")
    take("restore", QUICK, base, checkpoint_id=original)
    take("inspect", QUICK, base)
    take("inspect", FULL, winner)  # Isolation 3
    denied(QUICK, "publish-002", "Report permission revoked")
    take("restore", QUICK, partial, checkpoint_id=patched)
    take("inspect", QUICK, partial)
    take("inspect", MAIN, base)  # Isolation 4
    take("policy", allowed=True)
    review = take(
        "effect",
        QUICK,
        effect_key="publish-003",
        simulate="unknown",
        status="review",
        reason="Delivery uncertain",
    )
    denied(FULL, "publish-004", "Shared run budget exhausted")
    take("select", FULL, winner)
    expect(run["selected"], "Winner", branch_id=branches[FULL]["id"], generation=1, run_id=run["id"])
    expect(run["selected"], "Artifact", source=winner["source"], sha256=winner["sha256"])
    expect(trial, "Download", selected_sha256=winner["sha256"], download_sha256=winner["sha256"])
    expect(run, "Budget", budget_limit=2, budget=dict(limit=2, spent=1, held=1))
    check(len(run["reservations"]) == 2, "Reservations")
    charges = {r["operation_id"]: r for r in run["reservations"]}
    expect(charges[first["id"]], "Spend", status="spent", effect_key="publish-001", version=1)
    expect(charges[review["id"]], "Hold", status="sent", effect_key="publish-003", version=3)
    for name, b in branches.items():
        expect(b, "Final generation", generation=generations[name], machine_id=machines[name])
    removed = {take("destroy")["params"]["resource_id"] for _ in range(7)}
    resources = run["resources"]
    check(len(resources) == len(allocations) == 7 and removed == set(allocations), "Scoped cleanup")
    check({r["id"] for r in resources} == removed, "Resource identities")
    check(len({r["disk_id"] for r in resources if r["disk_id"]}) == 5, "Boot disks")
    for r in resources:
        check(r["destroyed"] is True and not r["removing"], "Resource cleanup")
        check(allocations[r["id"]] == (r["kind"], r["disk_id"], r["operation_id"]), "Ownership")


def load(directory):
    return tuple(json.loads((directory / name).read_text()) for name in FILES)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=DEFAULT)
    try:
        verify(*load(parser.parse_args().directory))
    except Mismatch as error:
        sys.exit(f"FAIL  {error}")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, StopIteration):
        sys.exit("FAIL  missing or malformed evidence")
    print(
        "PASS  Native trial records agree across restart. 30 checks, 40 operations, 7 resources released."
    )


if __name__ == "__main__":
    main()
