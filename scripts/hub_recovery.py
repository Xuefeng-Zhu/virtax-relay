"""Run isolated recovery and Atlas release simulations using a completed P01–P03 receipt directory."""

import argparse
import copy
import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from scripts.hub_host import op
from scripts.hub_orders import ROOT, run, write
from scripts.hub_virtax import locked
from server.hub_recovery import CHANNELS, RecoveryCoordinator, plan_response, require, respond

FORMATS = {"migration": ["orders-v1"] * 2, "queue": ["dispatch-v1"] * 2, "data": ["rows-v1"] * 2}


def protection(path):
    def read(name):
        return json.loads((path / name).read_text())

    def lines(name):
        return [json.loads(line) for line in (path / name).read_text().splitlines()]

    summary = read("summary.json")
    writer = summary["P02"]["old_writer"]
    local = summary.get("passed_local") is True and writer["state"] == "exited:137"
    process = (
        summary.get("passed") is True
        and writer["state"] == "SIGKILL"
        and writer.get("process_absent") is True
        and writer.get("listener_closed") is True
    )
    require(
        (local or process) and "P03" in summary,
        "Complete PostgreSQL crash and Redis evidence from one trial required",
    )
    before, after = lines("redis-observer.jsonl")
    (unknown,) = lines("uncertain.jsonl")
    require(unknown["id"] == 104 and unknown["result"] == "observer_deadline", "Missing uncertain order")
    require(summary["P01"]["no_sync"]["wait_event"] == "SyncRep", "Expected blocked synchronous write")
    return {
        "before": summary["P01"]["sync"],
        "after": summary["P02"]["first_new_commit"],
        "system_id": read("p01.json")["sync"]["system_id"],
        "timeline": 1,
        "confirmed": list(range(1, 104)),
        "first_write": 105,
        "unknown": [104],
        "receipts": lines("confirmed.jsonl"),
        "recovered": read("recovered.json"),
        "replica": read("resync.json"),
        "receiver": "standby",
        "replacement": "resync",
        "redis": {
            "mode": "persistent",
            "observation": {
                "source": before["source"],
                "replica": before["replica"],
                "before": before["confirmed"],
                "after": after["recovered"],
                "consumed": ["1105"],
                "uncertain": ["session:unknown"],
            },
        },
    }


class LabDestinations:
    """External-to-controller, file-backed simulated destination enforcement under a single OS lock."""

    def __init__(self, directory, scope, initial):
        self.directory, self.scope = directory, scope
        directory.mkdir(parents=True, exist_ok=True)
        self.file = directory / "destinations.json"
        self.unreachable, self.failed, self.unhealthy = set(), set(), set()
        self.lose_reply = False
        with self._transaction() as state:
            if not state:
                state.update(
                    scope=list(scope),
                    generation=1,
                    host="a",
                    accepting=True,
                    fenced={},
                    capacity=["b"],
                    route=initial,
                    switches=[],
                    writes=[],
                    alerts=[],
                    rows=[1105],
                    queue=[1106],
                    operations={},
                )
            require(state["scope"] == list(scope), "Wrong destination scope")

    @contextmanager
    def _transaction(self):
        with (self.directory / "destinations.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            original = self.file.read_text() if self.file.exists() else ""
            data = json.loads(original) if original else {}
            yield data
            updated = json.dumps(data, indent=2, sort_keys=True)
            if original != updated:
                tmp = self.file.with_suffix(".tmp")
                with tmp.open("w") as stream:
                    stream.write(updated)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp, self.file)

    def read(self):
        with self._transaction() as state:
            return state

    def writer(self):
        state = self.read()
        return (state["generation"], state["host"]) if state["accepting"] else None

    def _verify(self, op, state):
        require(
            self.scope == (op.project_id, op.environment_id) and op.generation == state["generation"],
            "Stale destination writer",
        )

    def write(self, generation, host, channel):
        with self._transaction() as state:
            if (
                channel not in CHANNELS
                or not state["accepting"]
                or (generation, host) != (state["generation"], state["host"])
            ):
                return False
            state["writes"].append([generation, host, channel])
            return True

    def halt(self, op):
        with self._transaction() as state:
            self._verify(op, state)
            state["accepting"] = False

    def block(self, op, channel, target):
        with self._transaction() as state:
            self._verify(op, state)
            require(not state["accepting"] and channel in CHANNELS, "Writes not stopped")
            state["fenced"][channel] = {
                "old_host": state["host"],
                "channel": channel,
                "blocked": True,
                "generation": state["generation"],
                "target": target,
            }

    def witness(self, channel):
        if channel in self.unreachable:
            raise TimeoutError
        return self.read()["fenced"].get(channel)

    def capacity(self, target):
        return target in self.read()["capacity"]

    def activate(self, op, target, revision):
        with self._transaction() as state:
            self._verify(op, state)
            require(not state["accepting"] and target in state["capacity"], "No reservation")
            require(
                not self.unreachable
                and all(
                    state["fenced"].get(c)
                    == {
                        "old_host": state["host"],
                        "generation": state["generation"],
                        "channel": c,
                        "target": target,
                        "blocked": True,
                    }
                    for c in CHANNELS
                ),
                "Destination guard changed",
            )
            state.update(generation=op.generation + 1, host=target, accepting=True, route=revision)

    def notify(self, reason):
        with self._transaction() as state:
            state["alerts"].append(reason)

    def route(self):
        return self.read()["route"]

    def healthy(self, target):
        return target not in self.unhealthy

    def business(self, target):
        return self.route() == target and target not in self.failed and self.healthy(target)

    def application_only(self, op, action, revision):
        with self._transaction() as state:
            self._verify(op, state)
            require(state["accepting"], "No writer")
            previous = state["operations"].setdefault(op.operation_id, [action, revision])
            require(previous == [action, revision], "Operation changed")
            state["route"] = revision

    def switch(self, op, source, target):
        with self._transaction() as state:
            self._verify(op, state)
            require(state["accepting"] and state["route"] == source, "Unexpected route")
            state.update(route=target)
            state["switches"].append([source, target])
        if self.lose_reply:
            self.lose_reply = False
            raise TimeoutError

    def drain(self, op, source):
        with self._transaction() as state:
            self._verify(op, state)
            require(state["accepting"] and state["route"] != source, "Not switched")
            state.setdefault("drained", []).append(source)


def writer(state, initial):
    state.setdefault("host_id", "a")
    state.setdefault("generation", 1)
    state.setdefault("revision_id", initial)
    state.setdefault("phase", "active")


def drill(output, evidence):
    scope = ("northwind", "lab")
    directory = output / "northwind"
    backend = LabDestinations(directory, scope, "v42")

    def issue(generation=1):
        return op((*scope, generation))

    def policy(intent, action, target, approval_id):
        return (action, target) in {
            ("fence", "b"),
            ("takeover", "v42"),
            ("rollback", "v41"),
            ("restart", "v42"),
        }

    with locked(directory) as (state, commit):
        writer(state, "v42")
        coordinator = RecoveryCoordinator(backend, state=state, guard=policy, journal=commit)
        require(backend.write(1, "a", "storage"), "Expected original writer")
        backend.unreachable.add("queue")
        hold = coordinator.fence(issue(), "b")
        require(hold["status"] == "manual-review" and backend.writer() is None, "Fail closed")
        require(not any(backend.write(1, host, c) for host in ("a", "b") for c in CHANNELS), "Leak")

    backend = LabDestinations(directory, scope, "v42")
    with locked(directory) as (state, commit):
        coordinator = RecoveryCoordinator(backend, state=state, guard=policy, journal=commit)
        require(coordinator.fence(issue(), "b")["status"] == "fenced", "Fence failed")
        degraded = copy.deepcopy(evidence)
        degraded["after"]["sync_state"] = "async"
        denied = coordinator.takeover(issue(), "b", "v42", degraded)
        require(denied["status"] == "manual-review" and backend.writer() is None, "Unsafe takeover")
        fenced = coordinator.fence(issue(), "b")
        current = coordinator.takeover(issue(), "b", "v42", evidence)
        require(current["status"] == "active" and backend.writer() == (2, "b"), "Promotion failed")
        stale = [backend.write(1, "a", c) for c in CHANNELS]
        live = [backend.write(2, "b", c) for c in CHANNELS]
        require(not any(stale) and all(live), "Duplicate writer")
        write(output / "r01.json", dict(partition=hold, fenced=fenced, revived=stale, active=live))
        write(output / "r02.json", dict(protection_lost=denied, takeover=current))
        before = backend.read()
        restart = coordinator.recover(issue(2), "restart", "v42", FORMATS)
        rolled = coordinator.recover(issue(2), "rollback", "v41", FORMATS)
        after = backend.read()
        require(all(before[key] == after[key] for key in ("queue", "rows")), "Data changed")
        incompatible = coordinator.recover(issue(2), "rollback", "v41", FORMATS | {"data": ["v2", "v1"]})
        require(incompatible["status"] == "manual-review", "Unsafe rollback")
        write(
            output / "r03.json",
            dict(restart=restart, rollback=rolled, rejected=incompatible, data_unchanged=True),
        )

    directory = output / "atlas"
    scope = ("atlas", "lab")
    backend = LabDestinations(directory, scope, "v7")

    def approve(intent, action, target, approval):
        return action == "release" and (target, approval) in {("v8", "first"), ("v8", "second")}

    with locked(directory) as (state, commit):
        writer(state, "v7")
        coordinator = RecoveryCoordinator(backend, state=state, guard=approve, journal=commit)
        params = dict(source="v7", target="v8", formats=FORMATS)
        backend.failed.add("v8")
        fallback = coordinator.release(issue(), approval_id="first", **params)
        require(fallback["route"] == "v7", "Incompatible route")
        backend.failed.clear()
        backend.lose_reply = True
        delivery = issue()
        live = coordinator.release(delivery, approval_id="second", **params)
        replay = coordinator.release(delivery, approval_id="second", **params)
        require(
            live == replay and live["route"] == "v8" and len(backend.read()["switches"]) == 3,
            "Unexpected rollout count",
        )
        write(
            output / "l02.json", {"fallback": fallback, "reconciled": live, "observed": backend.read()}
        )

    def blocked():
        raise TimeoutError

    dispatches = {}
    for severity in ("P0", "P1", "P2", "P3"):
        result = respond(severity, capture=blocked, recover=lambda: "dispatched", enqueue=blocked)
        require(
            result["recovery"] == ("dispatched" if severity in ("P0", "P1") else "manual-review"),
            "Incorrect urgency",
        )
        dispatches[severity] = {"plan": plan_response(severity), **result}
    write(output / "l03.json", dispatches)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protection", type=Path, required=True)
    args = parser.parse_args()
    output = Path(tempfile.mkdtemp(prefix="hub-recovery-", dir=ROOT / "output"))
    print(output, flush=True)
    files = [
        Path(__file__).resolve(),
        ROOT / "server/hub_recovery.py",
        ROOT / "server/hub_protection.py",
    ]
    summary = dict(
        scope="local simulation, no live writer or traffic",
        physical_acceptance="unverified",
        passed=False,
        head=run("git", "rev-parse", "HEAD"),
        changes=run("git", "status", "--short", "-uall").splitlines(),
        protection=args.protection.name,
        sha256={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
    )
    try:
        drill(output, protection(args.protection))
        summary["passed"] = True
    finally:
        write(output / "summary.json", summary)


if __name__ == "__main__":
    main()
