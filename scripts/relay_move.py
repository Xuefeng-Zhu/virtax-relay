r"""Move one Relay VM between approved workers through the loopback HTTP API.

Run from the repository root. Supply two --target-worker names to allow either initial
placement. A single name works only if the VM starts on a different worker.
This trial does not measure packet continuity or authorize draining a worker.

Optional Linux crash trial with the private embedded PostgreSQL launcher:
start .venv/bin/python -m server --native on the control node after ./demo
has installed dependencies. Set the same RELAY_CLUSTER_ID, VIRTAX_API and
private proof for each launch. Give --controller-pid the serving Python PID.
After the SIGKILL message, immediately re-run the same controller command in
its original working directory. Relay reattaches to the existing database.
The client waits up to 120 seconds for restart. A shell can supervise it once:

    .venv/bin/python -m server --native || {
        [ "$?" = 137 ] && exec .venv/bin/python -m server --native
    }

    python3 scripts/relay_move.py --native --target-worker worker-1 \
      --target-worker worker-2 --controller-pid PID --output results/move.json --cleanup

Use an isolated controller with no concurrent activity. Omit --controller-pid
to run only the move. A failed trial retains its resources for review.
"""

import argparse
import os
import re
import select
import signal
import sys
import time
from http.client import HTTPException
from pathlib import Path

if __package__:
    from .evidence import Experiment, now
else:
    from evidence import Experiment, now


def controller_handle(pid, identity):
    """Pin the exact Linux process before sending any workload requests."""
    if (
        not sys.platform.startswith("linux")
        or pid <= 1
        or pid == os.getpid()
        or identity["pid"] != pid
        or identity["provider"] != "virtax"
    ):
        raise ValueError("Expected the serving native controller's Linux PID")
    fd = os.pidfd_open(pid)
    try:
        entry = Path("/proc") / str(pid)
        argv = (entry / "cmdline").read_bytes().split(b"\0")
        root = Path(__file__).resolve().parents[1]
        if (
            entry.stat().st_uid != os.getuid()
            or (entry / "cwd").resolve() != root
            or (entry / "exe").resolve() != (root / ".venv/bin/python").resolve()
            or argv[1:3] != [b"-m", b"server"]
            or b"--native" not in argv[3:]
        ):
            raise ValueError("PID is not this checkout's native Relay controller")
        return fd
    except BaseException:
        os.close(fd)
        raise


class MoveTrial(Experiment):
    def __init__(self, port, provider, output, targets, pid=None):
        super().__init__(port, provider, output)
        self.targets, self.pid = targets, pid
        self.handle = None
        self.report.update(trial="relay_move", targets=targets, interruption_requested=pid is not None)

    def request(self, path, body=None, key=None, *, raw=False):
        response = super().request(path, body, key, raw=raw)
        if (
            self.handle is None
            or "interruption" in self.report
            or path != "/api/runs/" + str(self.report.get("run_id"))
            or body is not None
        ):
            return response
        # Poll faster while waiting for the small window between the machine
        # allocation commit and the first validated guest response.
        start = self.report["steps"][0]
        deadline = time.monotonic() + 165
        while True:
            if response["provider"] != "virtax" or response["id"] != self.report["run_id"]:
                raise RuntimeError("Controller run changed before interruption")
            (op,) = response["operations"]
            if op["kind"] != "start" or op["id"] != start["operation_id"]:
                raise RuntimeError("Unexpected concurrent operation")
            allocation = op.get("allocation") or {}
            if op["status"] == "running" and allocation.get("machine_id") and allocation.get("disk_id"):
                self.interrupt(op)
                return super().request(path)
            if op["status"] not in ("queued", "running", "pending"):
                raise RuntimeError("Missed in-flight allocation window. No signal sent.")
            if time.monotonic() >= deadline:
                raise TimeoutError("No committed in-flight machine allocation. No signal sent.")
            time.sleep(0.02)
            response = super().request(path)

    def interrupt(self, op):
        event = self.report["interruption"] = {
            "operation_id": op["id"],
            "status": op["status"],
            "attempts": op["attempts"],
            "allocation": op["allocation"],
            "observed_at": now(),
        }
        self.persist()
        signal.pidfd_send_signal(self.handle, signal.SIGKILL)
        event["signal_sent_at"] = now()
        self.persist()
        print(
            "SIGKILL sent. Reattach the same controller within 120 seconds.", file=sys.stderr, flush=True
        )
        started = time.monotonic()
        poll = select.poll()
        poll.register(self.handle, select.POLLIN)
        if not poll.poll(5000):
            raise TimeoutError("Interrupted controller did not exit")
        while time.monotonic() - started < 120:
            try:
                current = super().request("/api/controller")
            except (OSError, HTTPException):
                time.sleep(0.25)
                continue
            self.report["reattached"] = current
            event["reattached_at"] = now()
            event["observed_restart_ms"] = round((time.monotonic() - started) * 1000, 2)
            self.check("Controller process changed", current["pid"] != self.pid)
            self.check(
                "PostgreSQL start time unchanged",
                current["postgres_started_at"] == self.report["controller"]["postgres_started_at"],
            )
            self.check("Native controller reattached", current["provider"] == "virtax")
            self.persist()
            return
        raise TimeoutError("Controller did not reattach within 120 seconds")

    def execute(self):
        first = self.report["controller"] = self.request("/api/controller")
        self.report["provider"] = first["provider"]
        self.check("Controller matches requested provider", first["provider"] == self.provider)
        self.check("Controller allows moves", not first["single_server"])
        if self.pid is not None:
            self.handle = controller_handle(self.pid, first)
        try:
            start = self.operate("start")
        finally:
            if self.handle is not None:
                os.close(self.handle)
                self.handle = None
        if self.pid is not None:
            crash = self.report["interruption"]
            resumed = self.report["steps"][0]
            self.check(
                "Same start operation reconciled after interruption",
                resumed["operation_id"] == crash["operation_id"]
                and resumed["attempts"] > crash["attempts"]
                and len(self.run["operations"]) == 1,
            )
            self.check(
                "Same machine and disk retained with one ledger resource",
                start["machine_id"] == crash["allocation"]["machine_id"]
                and start["disk_id"] == crash["allocation"]["disk_id"]
                and len(self.run["resources"]) == 1,
            )
        self.operate("mutate", "main", strategy="robust")
        before = self.observe("main")
        branch = self.branch("main")
        source = branch["worker_id"]
        target = next((candidate for candidate in self.targets if candidate != source), None)
        self.check("Distinct destination available", source and target and source != target)
        self.check("Verified candidate before move", before["passed"] == before["total"] == 8)
        moved = self.operate("move", "main", worker_id=target)
        step = self.report["steps"][-1]
        step.update(
            source_worker_id=source,
            worker_id=moved["worker_id"],
            machine_id=moved["machine_id"],
            safe_to_drain=moved["safe_to_drain"],
        )
        self.persist()
        after = self.observe("main")
        current = self.branch("main")
        self.check(
            "Placement changed to requested worker",
            current["worker_id"] == moved["worker_id"] == target and current["phase"] == "running",
        )
        self.check(
            "Same machine, branch and generation",
            current["machine_id"] == moved["machine_id"] == branch["machine_id"]
            and current["id"] == branch["id"]
            and current["generation"] == branch["generation"],
        )
        self.check("Memory marker, revision, file and tests unchanged", before == after)
        self.check("Move grants no drain permission", moved["safe_to_drain"] is False)
        self.operate("mutate", "main", strategy="quick")
        advanced = self.observe("main")
        self.check(
            "Resident handles another revision on the destination",
            advanced["marker"] == before["marker"]
            and advanced["progress"] == before["progress"] + 1
            and advanced["sha256"] != before["sha256"]
            and self.branch("main")["worker_id"] == target,
        )


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--port", type=int, default=8741)
    parser.add_argument("--native", action="store_true", help="Use explicitly authorized native VMs")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target-worker", action="append", required=True)
    parser.add_argument("--controller-pid", type=int, help="SIGKILL this native controller during start")
    parser.add_argument("--cleanup", action="store_true", help="Remove this trial's VM after success")
    args = parser.parse_args()
    if args.controller_pid is not None and not args.native:
        parser.error("--controller-pid requires --native")
    if not all(re.fullmatch("[a-zA-Z0-9_.-]{1,100}", name) for name in args.target_worker):
        parser.error("Invalid worker name")
    trial = MoveTrial(
        args.port,
        "virtax" if args.native else "emulator",
        args.output,
        args.target_worker,
        args.controller_pid,
    )
    try:
        args.output.touch(exist_ok=False)
    except OSError as exc:
        parser.error(f"Provide a fresh output path in an existing directory ({exc})")
    try:
        trial.persist()
        trial.execute()
        if args.cleanup:
            trial.cleanup()
        trial.report["passed"] = True
    except (Exception, KeyboardInterrupt) as error:
        trial.report["failure"] = f"{type(error).__name__} {error}"
        print(trial.report["failure"], file=sys.stderr)
    finally:
        trial.report["ended_at"] = now()
        trial.persist()
    if trial.report["passed"]:
        print(f"{trial.provider} move trial passed for {trial.report['run_id']}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
