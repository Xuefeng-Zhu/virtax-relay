"""Run on the authorized control node with RELAY_CLUSTER_ID and the native API environment.

    python scripts/worker_loss.py --ready-file /tmp/probe.ready --output /tmp/probe.json

External operator intervenes on worker-1 only after the fresh ready file appears.
Restore connectivity immediately at stage rejoin or failed. Use an independent
restart watchdog. This script never manages host services, processes or networks.
Both guests may run concurrently. Neither receives credentials or external actions.
"""

import argparse
import json
import os
import signal
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from uuid import uuid4

import virtax

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import native, workload
from server.provider import Pending

SOURCE, TARGET = "worker-1", "worker-0"


class Failure(Exception):
    """A diagnostic produced by this probe, never arbitrary provider output."""


def require(ok, message):
    if not ok:
        raise Failure(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def elapsed(start):
    return round((time.monotonic() - start) * 1000, 2)


def describe(exc):
    if isinstance(exc, Failure):
        return str(exc)
    if isinstance(exc, virtax.VirtaxError):
        return type(exc.failure).__name__
    return type(exc).__name__


def save(path, data, *, exclusive=False):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(data, stream, indent=2)
            stream.write("\n")
            stream.close()
            if exclusive:
                os.link(temp, path)
            else:
                temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def deadline(seconds):
    # The SDK's synchronous reads have no overall deadline. This is a Linux CLI.
    def expired(*_):
        raise TimeoutError()

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def poll(read, timeout=20):
    """Retry observations only. Never resubmit an ambiguous create or mutation."""
    end = time.monotonic() + timeout
    while True:
        try:
            return read()
        except (Pending, virtax.Unavailable):
            if time.monotonic() >= end:
                raise TimeoutError() from None
            time.sleep(0.3)


def fingerprint(state):
    return {k: state[k] for k in ("strategy", "marker", "progress", "sha256", "passed", "total")}


class Probe:
    def __init__(self, args):
        self.args = args
        self.run = "loss_" + uuid4().hex
        self.start = time.monotonic()
        self.resources = {}
        self.report = {
            "run_id": self.run,
            "provider": "virtax",
            "sdk": virtax.__version__,
            "operator_scenario": args.scenario,
            "source_worker": SOURCE,
            "target_worker": TARGET,
            "started_at": now(),
            "events": [],
            "resources": self.resources,
            "recovery_verified": False,
        }

    def log(self, event, **facts):
        self.report["events"].append(
            dict(at=now(), elapsed_ms=elapsed(self.start), event=event, **facts)
        )
        save(self.args.output, self.report)
        print(event, flush=True)

    def stage(self, name, **facts):
        self.report["stage"] = name
        self.log(name, **facts)

    def health(self):
        members = self.client.cluster.nodes().members
        return {w.name: w.health for w in members if w.kind == "worker" and w.name in (SOURCE, TARGET)}

    def wait_health(self, value):
        def read():
            health = self.health()
            require(health.get(TARGET) == "alive", "Surviving worker unavailable")
            if health.get(SOURCE) != value:
                raise Pending()
            return health

        return poll(read, 150 if value == "alive" and self.args.scenario == "host-stop" else 100)

    def allocate(self, name, kind, create):
        """Journal ownership before the call. Look up a lost reply by unique labels."""
        item = self.resources[name] = {"kind": kind, "operation_id": "op_" + uuid4().hex}
        labels = {"relay-run": self.run, "relay-op": item["operation_id"], "relay-kind": kind}
        self.log("allocation_intent", role=name)
        create(labels, item)

    def obtain(self, name, kind, labels, issue):
        def lookup():
            matches = getattr(self.client, kind).list(labels=labels)
            if not matches:
                raise Pending()
            require(len(matches) == 1, "Ambiguous allocation")
            return matches[0]

        try:
            obj = issue()
        except virtax.Unavailable:
            obj = poll(lookup)
        native._owned(obj, self.run, labels["relay-op"])
        self.resources[name][kind + "_id"] = obj.id
        self.log("allocated", role=name, kind=kind, id=obj.id)
        return obj

    def machine(self, role, worker, point=None):
        c = self.client

        def create(labels, item):
            if point is None:
                disk_call = partial(c.disk.from_image, native.IMAGE, labels=labels)
                options = dict(
                    command=[native.PYTHON], args=["-c", native._bootstrap()], when_it_ends="stop"
                )
            else:
                labels["relay-point"] = point.id
                disk_call = partial(c.disk.copy, point.disks[0].disk, labels=labels)
                options = {}
            disk = self.obtain(role, "disk", labels, disk_call)
            disk = poll(lambda: native._ready(c.disk.get(disk.id)), 120)
            native._owned(disk, self.run, item["operation_id"])
            require(not disk.frozen, "Unexpected frozen boot disk")
            start = (
                virtax.FromOci(disk=disk.id)
                if point is None
                else virtax.FromPoint(point=point.id, disk=disk.id)
            )
            self.obtain(
                role,
                "machine",
                labels,
                lambda: c.machine.create(start, on=worker, labels=labels, **options),
            )

        self.allocate(role, "start" if point is None else "restore", create)
        return self.read(role, worker)

    def placed(self, role, worker):
        item = self.resources[role]
        vm = self.client.machine.get(item["machine_id"])
        native._owned(vm, self.run, item["operation_id"])
        require(
            vm.id == item["machine_id"] and native._boot(vm) == item["disk_id"],
            "Machine or boot disk mismatch",
        )
        require(vm.on == worker and not vm.moving and not vm.arriving, "Worker placement mismatch")
        return vm

    def read(self, role, worker, timeout=30):
        return poll(lambda: self.provider._guest(native._running(self.placed(role, worker))), timeout)

    def patch(self, role, worker, previous, strategy):
        vm = native._running(self.placed(role, worker))
        try:
            self.provider._guest(vm, strategy)
        except (Pending, virtax.Unavailable):
            pass  # Resolve by direct status read. No second edit.
        state = self.read(role, worker)
        require(
            workload.same_state(state, workload.execute(strategy, previous)), "Unexpected patch result"
        )
        return state

    def point(self):
        item = self.resources["checkpoint"]
        p = self.client.point.get(item["point_id"])
        native._owned(p, self.run, item["operation_id"])
        require(
            p.id == item["point_id"] and p.of == self.resources["source"]["machine_id"],
            "Point origin mismatch",
        )
        native._ready(p)
        require(len(p.disks) == 1 and p.disks[0].name == "boot", "Unexpected Point devices")
        return p

    def point_inventory(self, when):
        source = self.resources["source"]["machine_id"]
        points = self.client.point.list(of=source)
        ready = [p.id for p in points if p.ready and not p.failed and not p.doubtful]
        self.log("source_points", when=when, all_ids=[p.id for p in points], ready_ids=ready)
        require(ready == [self.resources["checkpoint"]["point_id"]], "Unexpected ready Point")

    def prepare(self):
        self.provider._verify_topology("start", {})
        for name in (SOURCE, TARGET):
            w = self.client.cluster.node(name)
            require(
                w.kind == "worker"
                and w.membership == "serving"
                and w.health == "alive"
                and w.placement == "included"
                and not w.held,
                "Worker not ready",
            )
        require(not self.client.machine.list(on=SOURCE), "Source must be empty before this trial")
        self.stage("starting", workers=self.health(), image=native.IMAGE)
        self.base = self.machine("source", SOURCE)
        require(self.base["strategy"] == "baseline" and self.base["progress"] == 1, "Invalid baseline")
        self.log("baseline", state=fingerprint(self.base))
        mid = self.resources["source"]["machine_id"]

        def capture(labels, _item):
            def request():
                self.log("capture_requested", machine_id=mid, revision=self.base["progress"])
                self.requested = time.monotonic()
                point = self.client.machine.capture(mid, labels=labels)
                self.log(
                    "capture_answered",
                    point_id=point.id,
                    ready=point.ready,
                    request_to_answer_ms=elapsed(self.requested),
                )
                return point

            self.obtain("checkpoint", "point", labels, request)

        self.allocate("checkpoint", "checkpoint", capture)
        p = poll(self.point, 120)
        self.log(
            "point_ready",
            point_id=p.id,
            frozen_boot=p.disks[0].disk,
            ready=p.ready,
            request_to_verified_shared_ready_ms=elapsed(self.requested),
            local_usable_ms=None,
            local_usable_note="SDK exposes no separate local-ready flag",
        )
        self.advanced = self.patch("source", SOURCE, self.base, "quick")
        require(self.advanced["sha256"] != self.base["sha256"], "Expected a changed artifact")
        require(self.advanced["progress"] == self.base["progress"] + 1, "Expected revision N+1")
        self.log("source_advanced", state=fingerprint(self.advanced))
        self.point_inventory("after_source_edit")
        require(
            [m.id for m in self.client.machine.list(on=SOURCE)] == [mid], "Source no longer isolated"
        )
        require(self.health() == {SOURCE: "alive", TARGET: "alive"}, "Premature worker outage")
        self.stage("awaiting_fault")
        self.ready = time.monotonic()
        save(
            self.args.ready_file,
            dict(run_id=self.run, machine_id=mid, worker_id=SOURCE, point_id=p.id, at=now()),
            exclusive=True,
        )

    def recover(self):
        with deadline(100):
            health = self.wait_health("dead")
        with deadline(90):
            self.restore(time.monotonic(), health)

    def restore(self, detected, health):
        old = self.placed("source", SOURCE)
        self.stage(
            "worker_dead",
            workers=health,
            ready_to_dead_ms=round((detected - self.ready) * 1000, 2),
            original_machine_id=old.id,
            last_reported_phase=old.phase,
        )
        point = self.point()
        self.point_inventory("source_dead")
        self.log("point_rechecked", ready=point.ready, point_id=point.id)
        started = time.monotonic()
        restored = self.machine("replacement", TARGET, point)
        self.report["restore_ms"] = elapsed(started)
        self.report["dead_to_verified_ms"] = elapsed(detected)
        require(self.resources["replacement"]["machine_id"] != old.id, "Expected a replacement machine")
        require(workload.same_state(restored, self.base), "Restored evidence diverged from Point")
        require(
            self.health() == {SOURCE: "dead", TARGET: "alive"}, "Source returned before verification"
        )
        self.log(
            "restored_from_point",
            state=fingerprint(restored),
            worker_id=TARGET,
            source_health="dead",
            revisions_rewound=self.advanced["progress"] - restored["progress"],
        )
        current = self.patch("replacement", TARGET, restored, "robust")
        health = self.health()
        require(health == {SOURCE: "dead", TARGET: "alive"}, "Source returned before new progress")
        self.report["recovery_verified"] = True
        self.stage("rejoin", workers=health, state=fingerprint(current))

    def rejoin(self):
        with deadline(160 if self.args.scenario == "host-stop" else 90):
            self.log("source_rejoined", workers=self.wait_health("alive"))
        try:
            with deadline(25):
                state = self.read("source", SOURCE, timeout=20)
            self.log(
                "source_observed_after_rejoin",
                state=fingerprint(state),
                matches_pre_fault=workload.same_state(state, self.advanced),
                same_marker=state["marker"] == self.base["marker"],
            )
        except Exception as error:
            self.log("source_unverified_after_rejoin", reason=describe(error))

    def cleanup(self):
        # An unresponsive source cannot acknowledge stop. Its ID stays in the report.
        issues = {}
        for name in ("replacement", "source", "checkpoint"):
            item = self.resources.get(name)
            if not item:
                continue
            try:
                with deadline(25):
                    if name == "source" and self.health().get(SOURCE) != "alive":
                        raise Failure("Source still unavailable")
                    args = dict(run_id=self.run, owner_op_id=item["operation_id"])
                    if "machine_id" in item:
                        args.update(machine_id=item["machine_id"], disk_id=item["disk_id"])
                    elif "point_id" in item:
                        args.update(point_id=item["point_id"])
                    else:
                        raise Failure("Partial allocation, inspect by operation label")
                    poll(lambda: self.provider._destroy(args), timeout=20)
                self.log("released", role=name)
            except Exception as error:
                issues[name] = describe(error)
        labels = {"relay-run": self.run}
        with deadline(15):
            self.report["remaining"] = {
                key: [x.id for x in getattr(self.client, key).list(labels=labels)]
                for key in ("machine", "point", "disk")
            }
        self.report["cleanup_issues"] = issues
        require(not issues and not any(self.report["remaining"].values()), "Cleanup incomplete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ready-file", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--scenario",
        choices=["worker-service", "worker-and-vmm", "host-stop"],
        default="worker-service",
        help="Operator's planned external fault, recorded as context only",
    )
    args = parser.parse_args()
    if args.output.resolve() == args.ready_file.resolve() or os.path.lexists(args.ready_file):
        parser.error("Output and readiness require distinct, fresh paths")
    probe = Probe(args)
    save(args.output, probe.report, exclusive=True)
    try:
        require(
            native.configuration().startswith("cluster:"),
            "Requires local RELAY_CLUSTER_ID configuration",
        )
        probe.provider = native.NativeProvider()
        probe.client = probe.provider.client
        try:
            with deadline(300):
                probe.prepare()
            probe.recover()
            probe.rejoin()
        except (Exception, KeyboardInterrupt) as error:
            probe.stage("failed", reason=describe(error))
            probe.report["failure"] = describe(error)
        finally:
            try:
                if probe.resources:
                    probe.cleanup()
            finally:
                probe.provider.close()
    except (Exception, KeyboardInterrupt) as error:
        probe.report["failure"] = describe(error)
    probe.report["ended_at"] = now()
    probe.report["passed"] = "failure" not in probe.report
    probe.stage("completed" if probe.report["passed"] else "failed")
    return int(not probe.report["passed"])


if __name__ == "__main__":
    sys.exit(main())
