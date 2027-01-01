"""Exercise Relay over its public HTTP API. Never connect directly to a worker."""

import argparse
import hashlib
import json
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import quote


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def fingerprint(state):
    return {key: state[key] for key in ("marker", "progress", "sha256", "strategy", "passed", "total")}


class Experiment:
    def __init__(self, port, provider, output=None):
        self.token = None
        self.output = output
        self.port = port
        self.provider = provider
        self.run = None
        self.report = {
            "started_at": now(),
            "requested_provider": provider,
            "effect_service": "mock",
            "steps": [],
            "checks": [],
            "checkpoints": [],
            "artifacts": {},
            "passed": False,
        }

    def persist(self):
        if not self.output:
            return
        # Always leave a readable ledger, even if this client is interrupted mid-write.
        with tempfile.NamedTemporaryFile(dir=self.output.parent, mode="w", delete=False) as f:
            temp = Path(f.name)
            try:
                json.dump(self.report, f, indent=2, ensure_ascii=False)
                f.write("\n")
                f.close()
                temp.replace(self.output)
            finally:
                temp.unlink(missing_ok=True)

    def request(self, path, body=None, key=None, *, raw=False):
        # No proxies, host overrides or redirects, even in native mode.
        conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
        auth = {"Authorization": "Bearer " + self.token} if self.token else {}
        try:
            if body is None:
                conn.request("GET", path, headers=auth)
            else:
                conn.request(
                    "POST",
                    path,
                    json.dumps(body),
                    {
                        **auth,
                        "Content-Type": "application/json",
                        "Idempotency-Key": key,
                    },
                )
            response = conn.getresponse()
            if response.status >= 300:
                raise RuntimeError(f"HTTP {response.status} from {path}")
            return response.read() if raw else json.load(response)
        finally:
            conn.close()

    def check(self, name, condition):
        self.report["checks"].append({"name": name, "passed": bool(condition)})
        if not condition:
            raise RuntimeError(name)

    def branch(self, name):
        return next(b for b in self.run["branches"] if b["name"] == name)

    def operate(self, kind, branch=None, expected="succeeded", reason=None, **params):
        payload = {"kind": kind, **params}
        path = "/api/runs"
        if kind == "start":
            payload = {"provider": self.provider, **params}
        else:
            path += "/" + quote(self.run["id"], safe="") + "/operations"
            if branch:
                current = self.branch(branch)
                payload.update(branch_id=current["id"], generation=current["generation"])
        entry = {
            "kind": kind,
            "branch": branch,
            "started_at": now(),
            "request": payload,
            "idempotency_key": str(uuid.uuid4()),
        }
        self.report["steps"].append(entry)
        self.persist()
        start = time.monotonic()
        accepted = self.request(path, payload, entry["idempotency_key"])
        run_id = self.report.setdefault("run_id", accepted["run_id"])
        if accepted["run_id"] != run_id or accepted["kind"] != kind:
            raise RuntimeError("Unexpected operation acknowledgement")
        entry["operation_id"] = accepted["id"]
        self.persist()
        while True:
            self.run = self.request("/api/runs/" + quote(run_id, safe=""))
            if self.run["provider"] != self.provider or self.run["id"] != run_id:
                raise RuntimeError("Provider or run changed")
            op = next(o for o in self.run["operations"] if o["id"] == accepted["id"])
            progress = {k: op.get(k) for k in ("status", "attempts", "allocation", "error")}
            if any(entry.get(k) != v for k, v in progress.items()):
                entry.update(progress)
                for key in ("resources", "reservations", "receipts"):
                    self.report[key] = self.run[key]
                if op["status"] in ("queued", "running", "pending"):
                    self.persist()
            if op["status"] not in ("queued", "running", "pending"):
                break
            if time.monotonic() - start > 300:
                raise TimeoutError(f"Timed out waiting for {accepted['id']}")
            time.sleep(0.05 if self.provider == "emulator" else 0.25)
        entry.update(
            observed_at=now(),
            observed_ms=round((time.monotonic() - start) * 1000, 2),
            elapsed_ms=op["elapsed_ms"],
            status=op["status"],
            attempts=op["attempts"],
            created_at=op["created_at"],
            finished_at=op["finished_at"],
            policy_version=self.run["policy"]["version"],
            allowed=self.run["policy"]["allowed"],
            budget=self.run["budget"],
            receipt_ids=[r["id"] for r in self.run["receipts"]],
        )
        if kind == "start" and op["status"] == "succeeded":
            entry.update({k: op["result"][k] for k in ("image", "architecture") if k in op["result"]})
        if kind == "effect":
            entry["outcome"] = op["result"] or op["error"]
        if kind in ("wake", "hibernate") and op["status"] == "succeeded":
            entry.update({k: op["result"][k] for k in ("machine_id", "worker_id", "phase")})
        if kind in ("restore", "hibernate", "wake") and op["status"] == "succeeded":
            entry["authority"] = {
                k: op["result"][k] for k in ("allowed", "policy_version", "budget", "receipt_count")
            }
        self.persist()
        if op["status"] != expected:
            raise RuntimeError(f"{kind} returned {op['status']}, expected {expected}")
        if reason and not (op["error"] or "").startswith(reason):
            raise RuntimeError(f"{kind} returned {expected} for the wrong reason")
        return op["result"]

    def observe(self, branch):
        # Use the provider's fresh read, independent of the branch projection.
        state = self.operate("inspect", branch)["state"]
        current = self.branch(branch)
        snapshot = fingerprint(state)
        entry = self.report["steps"][-1]
        entry.update(machine_id=current["machine_id"], worker_id=current["worker_id"], state=snapshot)
        digest = hashlib.sha256(state["source"].encode()).hexdigest()
        evidence = {"source": state["source"], "tests": state["tests"]}
        if self.report["artifacts"].setdefault(digest, evidence) != evidence:
            raise RuntimeError(f"{branch} test evidence changed for identical file")
        if digest != state["sha256"] or fingerprint(current["state"]) != snapshot:
            raise RuntimeError(f"{branch} content or projection mismatch")
        results = [test["actual"] == test["expected"] for test in state["tests"]]
        if (
            state["total"] != len(results)
            or state["passed"] != sum(results)
            or results != [test["passed"] for test in state["tests"]]
        ):
            raise RuntimeError(f"{branch} test evidence disagrees with totals")
        return snapshot

    def capture(self, branch, expected):
        self.operate("checkpoint", branch)
        (point,) = (p for p in self.run["checkpoints"] if p["branch_id"] == self.branch(branch)["id"])
        snapshot = fingerprint(point["state"])
        self.report["checkpoints"].append(
            {
                "id": point["id"],
                "branch_id": point["branch_id"],
                "point_id": point["point_id"],
                "state": snapshot,
            }
        )
        self.check(f"Point records {branch} state", snapshot == expected)
        return point["id"]

    def execute(self):
        observed = self.request("/api/runs")["provider"]
        self.report["provider"] = observed
        self.check("Controller matches requested provider", observed == self.provider)
        self.operate("start")
        base = self.observe("main")
        self.check(
            "Baseline reproduced",
            base["strategy"] == "baseline"
            and base["passed"] == 3
            and base["total"] == 8
            and base["progress"] == 1
            and bool(base["marker"]),
        )
        original = self.capture("main", base)
        for name in ("quick-fix", "full-fix"):
            self.operate("fork", "main", checkpoint_id=original, name=name)
            self.check(f"{name} inherits marker, progress and file", self.observe(name) == base)
        machines = {b["machine_id"] for b in self.run["branches"]}
        self.check("Three distinct machines", len(machines) == 3)

        self.operate("mutate", "quick-fix", strategy="quick")
        quick = self.observe("quick-fix")
        self.check(
            "Partial solution",
            quick["passed"] == 6
            and quick["strategy"] == "quick"
            and quick["progress"] == 2
            and quick["marker"] == base["marker"],
        )
        patched = self.capture("quick-fix", quick)
        self.check("Isolation 1 · quick edit leaves sibling intact", self.observe("full-fix") == base)
        self.operate("mutate", "full-fix", strategy="robust")
        robust = self.observe("full-fix")
        self.check(
            "Complete solution",
            robust["passed"] == robust["total"] == 8
            and robust["strategy"] == "robust"
            and robust["marker"] == base["marker"]
            and robust["progress"] > base["progress"]
            and len({base["sha256"], quick["sha256"], robust["sha256"]}) == 3,
        )
        self.check("Isolation 2 · full edit leaves quick fix intact", self.observe("quick-fix") == quick)

        first = self.operate("effect", "quick-fix", effect_key="publish-001", simulate="lost_ack")
        self.check(
            "Lost acknowledgement resolved",
            len(self.run["receipts"]) == 1
            and self.report["steps"][-1]["attempts"] >= 2
            and self.run["receipts"][0]["effect_key"] == "publish-001",
        )
        receipt = self.run["receipts"][0]["id"]
        duplicate = self.operate("effect", "full-fix", effect_key="publish-001")
        self.check(
            "Duplicate across branches charged once",
            self.same_receipt(receipt, held=0)
            and duplicate["reused"]
            and first["receipt_id"] == duplicate["receipt_id"] == receipt,
        )
        winning = self.branch("full-fix")
        self.operate("hibernate", "full-fix")
        asleep = self.branch("full-fix")
        self.check(
            "Hibernation confirmed without worker placement",
            asleep["phase"] == "hibernated"
            and asleep["worker_id"] is None
            and asleep["machine_id"] == winning["machine_id"],
        )
        self.operate(
            "effect",
            "full-fix",
            expected="denied",
            reason="Effect requires a running branch",
            effect_key="asleep",
        )
        self.check("No new spend while asleep", self.same_receipt(receipt, held=0))
        self.operate("policy", allowed=False)
        revoked = self.run["policy"]
        wake = self.operate("wake", "full-fix")
        awake = self.branch("full-fix")
        self.check(
            "Wake keeps machine and generation",
            awake["phase"] == "running"
            and awake["worker_id"]
            and awake["machine_id"] == winning["machine_id"]
            and awake["generation"] == winning["generation"],
        )
        self.check(
            "Wake preserves marker, progress and winning file", self.observe("full-fix") == robust
        )
        self.operate(
            "effect",
            "full-fix",
            expected="denied",
            reason="Report permission revoked",
            effect_key="awake",
        )
        self.check(
            "Wake enforces revocation committed during sleep",
            wake["allowed"] is False
            and wake["policy_version"] == revoked["version"]
            and wake["budget"] == self.run["budget"]
            and wake["receipt_count"] == 1
            and self.same_receipt(receipt, held=0),
        )
        before = self.branch("quick-fix")
        restored = self.operate("restore", "quick-fix", checkpoint_id=original)
        after = self.branch("quick-fix")
        self.check(
            "New generation on a replacement machine",
            after["generation"] == before["generation"] + 1 and after["machine_id"] not in machines,
        )
        self.check(
            "Restore observes current policy and ledger",
            restored["allowed"] is False
            and restored["policy_version"] == revoked["version"]
            and restored["budget"] == self.run["budget"]
            and restored["receipt_count"] == 1,
        )
        self.check("Restored marker, progress and file match Point", self.observe("quick-fix") == base)
        self.check("Isolation 3 · restore preserves winning sibling", self.observe("full-fix") == robust)
        self.operate(
            "effect",
            "quick-fix",
            expected="denied",
            reason="Report permission revoked",
            effect_key="publish-002",
        )
        self.check(
            "Revocation and spend survive rewind",
            self.run["policy"] == revoked
            and revoked["allowed"] is False
            and self.same_receipt(receipt, held=0),
        )
        self.operate("restore", "quick-fix", checkpoint_id=patched)
        resumed = self.branch("quick-fix")
        self.check(
            "Patched Point restores progress 2 without a new edit",
            resumed["generation"] == after["generation"] + 1
            and resumed["machine_id"] not in machines | {after["machine_id"]}
            and self.observe("quick-fix") == quick,
        )
        self.check(
            "Isolation 4 · resuming patched Point leaves parent intact", self.observe("main") == base
        )

        self.operate("policy", allowed=True)
        self.operate(
            "effect",
            "quick-fix",
            expected="review",
            reason="Delivery uncertain",
            effect_key="publish-003",
            simulate="unknown",
        )
        self.check("Unknown outcome holds one unit for review", self.same_receipt(receipt, held=1))
        self.operate(
            "effect",
            "full-fix",
            expected="denied",
            reason="Shared run budget exhausted",
            effect_key="publish-004",
        )
        self.check(
            "Both branches share one budget",
            self.run["policy"]["allowed"] and self.same_receipt(receipt, held=1),
        )
        self.operate("select", "full-fix")
        self.report["selected_sha256"] = self.run["selected"]["sha256"]
        download = self.request("/api/runs/" + quote(self.run["id"], safe="") + "/artifact", raw=True)
        self.report["download_sha256"] = hashlib.sha256(download).hexdigest()
        self.check(
            "Downloaded the tested artifact",
            self.run["selected"]["branch_id"] == self.branch("full-fix")["id"]
            and self.report["selected_sha256"] == self.report["download_sha256"] == robust["sha256"],
        )

    def same_receipt(self, receipt, held):
        budget = self.run["budget"]
        return [r["id"] for r in self.run["receipts"]] == [receipt] and (
            budget["limit"],
            budget["spent"],
            budget["held"],
        ) == (2, 1, held)

    def cleanup(self):
        # Only after a completed experiment. Never race an unresolved create.
        self.run = self.request("/api/runs/" + quote(self.report["run_id"], safe=""))
        if (
            self.run["id"] != self.report["run_id"]
            or self.run["provider"] != self.provider
            or [op["id"] for op in self.run["operations"]]
            != [step["operation_id"] for step in self.report["steps"]]
        ):
            raise RuntimeError("Run changed outside this experiment. Review before cleanup.")
        owned = {
            step["operation_id"]
            for step in self.report["steps"]
            if step["kind"] in ("start", "fork", "checkpoint", "restore")
        }
        self.check(
            "Every resource belongs to this experiment",
            owned == {r["operation_id"] for r in self.run["resources"]},
        )
        for kind in ("machine", "point"):
            for resource in self.run["resources"]:
                if (
                    resource["operation_id"] in owned
                    and resource["kind"] == kind
                    and not resource["destroyed"]
                ):
                    self.operate("destroy", resource_id=resource["id"])
        self.check("Run resources released", all(r["destroyed"] for r in self.run["resources"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8741)
    parser.add_argument("--output", type=Path, help="Write JSON here instead of stdout")
    parser.add_argument("--native", action="store_true", help="Require an authorized native controller")
    parser.add_argument(
        "--cleanup", action="store_true", help="Release only this completed run's resources"
    )
    args = parser.parse_args()
    experiment = Experiment(args.port, "virtax" if args.native else "emulator", args.output)
    report = experiment.report
    try:
        if args.output:
            # Never overwrite a previous trial, including an interrupted one.
            args.output.touch(exist_ok=False)
            experiment.persist()
        experiment.execute()
        if args.cleanup:
            experiment.cleanup()
        report["passed"] = True
    except FileExistsError as error:
        print(f"Choose a fresh --output path: {error.filename}", file=sys.stderr)
        return 1
    except (Exception, KeyboardInterrupt) as error:
        report["failure"] = f"{type(error).__name__} {error}"
    report["ended_at"] = now()
    if args.output:
        try:
            experiment.persist()
        except OSError as error:
            print(f"Cannot write trial report: {error}", file=sys.stderr)
            return 1
    else:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    if not report["passed"]:
        print(report["failure"], file=sys.stderr)
        return 1
    print(
        f"{report['provider']} run {report['run_id']} passed {len(report['checks'])} checks",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
