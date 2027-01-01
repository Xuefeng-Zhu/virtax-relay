"""Exercise the real controller API, synthetic HTTP receiver, and two durable stores."""

import argparse
import json
import tempfile
from pathlib import Path
from uuid import uuid4

from scripts.evidence import now
from scripts.interruption import controller, wait_for
from server import receiver
from server.local import postgres
from server.publish import effect_id


def setup(api):
    step = api.operate
    step("start")
    cp = step("checkpoint", "main")["checkpoint_id"]
    step("fork", "main", name="contender", checkpoint_id=cp)
    for branch in ("main", "contender"):
        step("mutate", branch, strategy="robust")
    step("select", "main")
    binding = dict(
        artifact_sha256=api.run["selected"]["sha256"],
        base_revision=api.run["ci"]["base_revision"],
        policy_version=api.run["policy"]["version"],
    )
    return cp, binding


def snapshot(api):
    run = api.run
    return dict(
        at=now(),
        policy=run["policy"],
        budget=run["budget"],
        receipts=run["receipts"],
        reservations=run["reservations"],
        branches=[
            dict(id=b["id"], name=b["name"], generation=b["generation"], sha256=b["state"]["sha256"])
            for b in run["branches"]
        ],
        operations=[
            {k: op[k] for k in ("id", "kind", "status", "attempts", "params", "error", "elapsed_ms")}
            for op in run["operations"]
        ],
    )


def experiment(url, folder):
    report = dict(
        started=now(),
        compute="emulator",
        receiver="synthetic HTTP over private Unix socket",
        stores=["PostgreSQL", "SQLite"],
        checks=[],
    )

    def check(name, value):
        if not value:
            raise RuntimeError(name)
        report["checks"].append(name)
        print("PASS ", name, flush=True)

    with receiver.running(folder, url) as ci, controller(url, folder) as (proc, api):
        report["pids"] = dict(controller=proc.pid, receiver=ci.pid)
        cp, binding = setup(api)
        rid = report["run_id"] = api.run["id"]
        path = "/api/runs/" + rid
        step = api.operate
        step("approve", "main", expected="denied", **dict(binding, base_revision="f" * 64))
        step("approve", "main", expected="denied", **dict(binding, artifact_sha256="0" * 64))
        step("approve", "contender", expected="denied", **binding)
        first = step("approve", "main", **binding)["approval_id"]
        step("policy", allowed=False)
        step("publish", "main", expected="denied", approval_id=first, **binding)
        step("policy", allowed=True)
        step("publish", "main", expected="denied", approval_id=first, **binding)
        binding.update(policy_version=api.run["policy"]["version"])
        old = step("approve", "main", **binding)["approval_id"]
        current = step("approve", "main", **binding)["approval_id"]
        step("publish", "main", expected="denied", approval_id=old, **binding)
        step("publish", "contender", expected="denied", approval_id=current, **binding)
        check(
            "Unselected branch, stale base, hash, policy and superseded approvals refused",
            len(receiver.audit(folder)) == 0 and api.run["budget"]["held"] == 0,
        )
        intent = dict(
            kind="publish",
            branch_id=api.branch("main")["id"],
            generation=1,
            approval_id=current,
            simulate="lost_ack",
            **binding,
        )
        key = uuid4().hex
        op = api.request(path + "/operations", intent, key)
        oid = report["publication_id"] = op["id"]
        pending = wait_for(api, path, oid, "pending")
        accepted = receiver.audit(folder)
        check(
            "HTTP response lost after independent SQLite commit",
            len(accepted) == 1
            and accepted[0]["payload"]["operation_id"] == oid
            and pending["error"].startswith("CI response lost")
            and not api.run["receipts"]
            and api.run["budget"]["held"] == 1,
        )
        api.request(path + "/operations", {"kind": "policy", "allowed": False}, uuid4().hex)
        api.run = api.request(path)
        report["before_kill"] = snapshot(api)
        report["external_before_kill"] = accepted
        check(
            "Policy revoked before import", not api.run["policy"]["allowed"] and not api.run["receipts"]
        )
        proc.kill()
        check(
            "Controller exited on SIGKILL, receiver stayed alive",
            proc.wait(timeout=5) == -9 and ci.poll() is None,
        )
    # Restart both processes. Any in-memory receiver deduplication is gone.
    with receiver.running(folder, url) as ci, controller(url, folder) as (proc, api):
        report["pids"].update(replacement=proc.pid, receiver_reopened=ci.pid)
        completed = wait_for(api, path, oid, "succeeded")
        report["after_restart"] = snapshot(api)
        check(
            "Replacement imported the original receipt by effect ID",
            completed["attempts"] == 2
            and completed["result"]["lookup"]
            and completed["result"]["receipt_id"] == accepted[0]["receipt_id"]
            and completed["result"]["effect_id"] == effect_id(rid),
        )
        check(
            "Same client intent resolves to its original operation",
            api.request(path + "/operations", intent, key)["id"] == oid,
        )
        api.operate("restore", "main", checkpoint_id=cp)
        api.operate("publish", expected="denied", **{k: v for k, v in intent.items() if k != "kind"})
        report["after_rewind"] = snapshot(api)
        report["external_after_rewind"] = receiver.audit(folder)
        check(
            "Rewind fenced generation 1 and preserved one receipt, one charge and one acceptance",
            api.branch("main")["generation"] == 2
            and not api.run["policy"]["allowed"]
            and len(api.run["receipts"]) == 1
            and api.run["budget"] == dict(limit=2, spent=1, held=0)
            and report["external_after_rewind"] == accepted,
        )
        # A second run deliberately gets no lookup capability.
        api.run = None
        api.report["steps"] = []
        api.report.pop("run_id", None)
        _, binding = setup(api)
        approval = api.operate("approve", "main", **binding)["approval_id"]
        api.operate(
            "publish", "main", expected="review", approval_id=approval, simulate="unknown", **binding
        )
        api.operate("publish", "main", expected="review", approval_id=approval, **binding)
        report["no_lookup"] = snapshot(api)
        other = [e for e in receiver.audit(folder) if e["payload"]["run_id"] == api.run["id"]]
        report["external_no_lookup"] = other
        check(
            "Unsupported lookup stays in review with one held unit and no blind resend",
            len(other) == 1
            and not api.run["receipts"]
            and api.run["budget"] == dict(limit=2, spent=0, held=1),
        )
    report["finished"] = now()
    return report


def run():
    with tempfile.TemporaryDirectory(prefix="relay-ci-") as temp:
        root = Path(temp)
        with postgres(root / "database") as url:
            report = experiment(url, root / "receiver")
    report["temporary_stores_removed"] = not root.exists()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    output = parser.parse_args().output
    if output and output.exists():
        parser.error("Use a new output path")
    result = run()
    if output:
        with output.open("x") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
    print(len(result["checks"]), "checks. Synthetic CI experiment finished.")
