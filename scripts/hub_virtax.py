"""Northwind live EFI acceptance on the local Linux controller, opt-in only."""

import argparse
import fcntl
import json
import os
import re
import secrets
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import virtax

from scripts import check_hub_resources as lab
from scripts.hub_virtax_guest import PREFIX
from scripts.resident_native import deadline
from server.hub_virtax import HubVirtax, Intent, Placement, require
from server.native import NativeProvider, configuration
from server.provider import Pending, ReviewRequired

ROOT = Path(__file__).resolve().parents[1]
CHECKS = {"capture": ["V01"], "exercise": ["V01", "V02", "V03", "V04"], "cleanup": []}


@contextmanager
def _serial(client, machine, seconds):
    """Cancel only this RPC from a worker thread. SIGALRM belongs to the main thread."""
    if threading.current_thread() is threading.main_thread():
        with deadline(seconds), client.machine.console(machine) as conn:
            yield conn
        return

    with client.machine.console(machine) as conn:
        expired = threading.Event()

        def cancel():
            expired.set()
            conn.close()

        timer = threading.Timer(seconds, cancel)
        timer.start()
        try:
            yield conn
        finally:
            timer.cancel()
            timer.join()
            if expired.is_set():
                raise TimeoutError("Guest console deadline exceeded") from None


def console(client, machine, action, arg):
    """No shell or arbitrary commands. A failed write is never automatically retried."""
    nonce = secrets.token_hex(16)
    request = {"nonce": nonce, "action": action, "arg": arg}
    # The opt-in EFI builders can export the cached base and import the new image.
    slow = action in ("refund-build", "refund-install", "case-build", "case-exercise")
    with _serial(client, machine, 90 if slow else 30) as conn:
        conn.send(virtax.Chunk(bytes=b"\n" + PREFIX + json.dumps(request).encode() + b"\n"))
        buffer = bytearray()
        total = 0
        for chunk in conn:
            total += len(chunk.bytes)
            # A fresh Ubuntu EFI boot emits more than 64 KiB before the guest
            # service owns ttyS0. Bound the boot stream and protocol separately.
            require(total <= 2 * 1024**2, "Excessive console data")
            buffer.extend(chunk.bytes)
            while b"\n" in buffer:
                line, _, rest = buffer.partition(b"\n")
                buffer = bytearray(rest)
                if line.startswith(PREFIX):
                    require(len(line) <= 8192, "Excessive guest receipt")
                    answer = json.loads(line[len(PREFIX) :])
                    if answer.get("nonce") == nonce and "data" in answer:
                        if answer["data"] is None:
                            raise Pending("Fixture unavailable")
                        return answer["data"]
            require(len(buffer) <= 65536, "Unterminated console line")
    raise Pending("No guest receipt")


def initialize_base_disks(client, machine, markers):
    """Single dispatch. ManagedBase independently checks every marker via attest."""
    try:
        reply = console(client, machine, "prepare-base", markers)
    except (TimeoutError, Pending):
        # The write may have completed. Never resend it or fall back to fault seeding.
        return
    require(reply == {"ok": True}, "Unexpected Base initialization receipt")


def runtime_guest(client):
    """Bind Hub's runtime to a new Northwind guest, independently of W1 business checks."""

    def observe(machine, action, arg):
        if action == "read":
            require(isinstance(arg, str) and re.fullmatch("[a-f0-9]{64}", arg), "Invalid challenge")
            return console(client, machine, "attest", arg)
        require(action == "detach" and arg == "", "Unexpected runtime action")
        return console(client, machine, "detach", "")

    return observe


def guest(client, machine, action, arg):
    # A cold control may still be starting Linux and Docker.
    until = time.monotonic() + 100
    while True:
        try:
            return console(client, machine, action, arg)
        except (TimeoutError, Pending):
            if action not in ("read", "case-read") or time.monotonic() >= until:
                raise
            time.sleep(0.5)


class Permit:
    """Reopen the lab permit and C03 evidence at every dispatch, including after disk waits."""

    def __init__(self, args):
        self.args = args
        self.document = lab.read_json(args.permit)
        self.lease = secrets.token_hex(32)
        self.client = None

    def intent(self, environment):
        return Intent(
            "op_" + uuid4().hex,
            environment,
            1,
            self.document["actor_id"],
            self.lease,
            self.document["source_id"],
        )

    def __call__(self, intent, action):
        args = self.args
        now = int(time.time())
        doc = lab.read_json(args.permit)
        require(
            doc == self.document
            and doc["trial_id"] == args.trial_id
            and args.command in doc["allow"]
            and doc["project"] == "northwind-lab"
            and doc["cluster_id"] == os.getenv("RELAY_CLUSTER_ID")
            and intent.actor_id == doc["actor_id"]
            and intent.lease == self.lease
            and intent.source_id == doc["source_id"]
            and intent.generation == 1
            and type(doc["valid_until"]) is int
            and doc["valid_until"] > now,
            "Lab authorization changed",
        )
        allocation, observed = lab.read_json(args.allocation), lab.read_json(args.observation)
        report = lab.compare(lab.read_json(lab.INVENTORY), allocation, observed, args.trial_id, now)
        checks = report["checks"]
        require(
            all(checks[c]["status"] == "matched" for c in CHECKS[args.command]), "Unverified resources"
        )
        workers = {"primary": "source"}
        if args.command == "exercise":
            workers["dev"] = "target"
        for role, name in workers.items():
            require(
                report["resources"][role]["status"] == "matched"
                and observed["resources"][role]["subject_sha256"] == doc[name + "_host"],
                "Host receipt mismatch",
            )
        if self.client:
            nodes = self.client.cluster.nodes()
            members = {node.name: node for node in nodes.members if node.kind == "worker"}
            for name in workers.values():
                member = members[doc[name + "_worker"]]
                require(
                    member.health == "alive"
                    and member.membership == "serving"
                    and member.placement == "included"
                    and not member.held,
                    "Worker no longer eligible",
                )
            require(
                len({members[doc[n + "_worker"]].at for n in workers.values()}) == len(workers),
                "Worker addresses alias",
            )
        return Placement(
            args.trial_id,
            doc["source_id"],
            doc["source_worker"],
            doc["source_host"],
            min(doc["valid_until"], allocation["valid_until"], observed["valid_until"]),
            doc.get("target_worker", ""),
            doc.get("target_host", ""),
            report["resources"]["dev"]["matched_slots"],
            frozenset(doc.get("fences", [])),
            frozenset(doc.get("nics", [])),
        )


@contextmanager
def locked(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "ledger.json"
    with (directory / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ledger = lab.read_json(path) if path.exists() else {"state": {}, "events": []}

        def commit(intent, event, state):
            ledger["events"].append(
                {
                    "operation_id": intent.operation_id,
                    "generation": intent.generation,
                    "environment_id": intent.environment_id,
                    "actor_id": intent.actor_id,
                    "event": event,
                    "at_ns": time.time_ns(),
                }
            )
            ledger["state"] = state
            tmp = path.with_suffix(".tmp")
            with tmp.open("w") as out:
                json.dump(ledger, out, indent=2, sort_keys=True)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, path)
            os.fsync(lock_fd)

        lock_fd = os.open(directory, os.O_DIRECTORY)
        try:
            yield ledger["state"], commit
        finally:
            os.close(lock_fd)


def run(adapter, permit, command):
    source = permit.intent("source")
    if command == "cleanup":
        for key in adapter.state["environments"]:
            adapter.release(permit.intent(key))
        for point in adapter.state["points"].values():
            if point["status"] == "ready":
                adapter.retire(source, point["point_id"])
            else:
                adapter.reconcile(source)
        return {"state": "cleaned"}
    if adapter.state["points"]:
        point = adapter.reconcile(source)
        require(point["status"] == "ready", "A new trial is required")
    else:
        adapter.prepare(source)
        point = adapter.capture(permit.intent("source"))
    if command == "capture":
        return point
    require(point["evidence"]["sync"], "Source requires synchronous business PostgreSQL")
    adapter.prepare(permit.intent("source"), advance=True)
    expires = permit(source, "exercise").valid_until
    cold = permit.intent("cold")
    adapter.fork(cold, point["point_id"], expires, cold=True)
    adapter.release(permit.intent("cold"))
    for key in ("a", "b"):
        adapter.fork(permit.intent(key), point["point_id"], expires)
        adapter.verify_value(permit.intent(key), key, write=True)
    adapter.verify_value(permit.intent("a"), "a")
    adapter.verify_value(permit.intent("b"), "b")
    adapter.verify_value(source, "base")
    adapter.release(permit.intent("a"))
    adapter.verify_value(permit.intent("b"), "b")
    adapter.reconcile(source)
    adapter.release(permit.intent("b"))
    adapter.verify_value(source, "base")
    adapter.retire(permit.intent("source"), point["point_id"])
    return {"state": "guest_checks_passed", "independent_side_effect_review": "unverified"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", *CHECKS], nargs="?", default="check")
    parser.add_argument("--trial-id")
    parser.add_argument("--permit", type=Path)
    parser.add_argument("--observation", type=Path)
    parser.add_argument("--allocation", type=Path)
    args = parser.parse_args(argv)
    if args.command == "check":
        return lab.main([arg for name in CHECKS["exercise"] for arg in ("--require", name)])
    if not (
        args.trial_id
        and re.fullmatch("[a-z0-9-]{1,64}", args.trial_id)
        and args.permit
        and args.allocation
        and args.observation
    ):
        parser.error("Live actions require --trial-id, --permit, --allocation and --observation")
    directory = ROOT / "output" / ("hub-virtax-" + args.trial_id)
    try:
        permit = Permit(args)
        permit(permit.intent("source"), "preflight")
        require(configuration().startswith("cluster:"), "Use a dedicated local Linux cluster")
        with locked(directory) as (state, journal), deadline(1200):
            native = NativeProvider()
            try:
                native._verify_topology("inspect", {})
                permit.client = native.client
                adapter = HubVirtax(
                    native.client,
                    state=state,
                    journal=journal,
                    guard=permit,
                    guest=lambda *params: guest(native.client, *params),
                )
                report = run(adapter, permit, args.command)
            finally:
                native.close()
        print(json.dumps(report, indent=2))
        return 0
    except Exception as exc:
        # SDK diagnostics, console data and arbitrary paths can contain sensitive details.
        public = str(exc) if isinstance(exc, (ReviewRequired, Pending)) else type(exc).__name__
        print("Lab action incomplete. Review journal and current inventory.", public, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
