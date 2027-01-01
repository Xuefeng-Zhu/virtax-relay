"""Dedicated Northwind development exercise on a stopped two-worker EFI lab.

The template is the pristine image builder disk, never an incident Point.
All created resources carry a new batch ID. Preserve the two incident journals.
"""

import hashlib
import json
import multiprocessing
import os
import re
import secrets
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import virtax

from scripts.hub_virtax import console, guest, locked
from scripts.hub_virtax_boot import begin, read
from scripts.hub_virtax_phases import Session
from scripts.hub_virtax_resume import stopped
from scripts.hub_virtax_rolling import MIN_FREE, pool
from scripts.hub_virtax_trial import Trial
from scripts.hub_virtax_wake import inspect
from server.hub_build import BASE, northwind_services, revision
from server.hub_virtax import FENCES, Placement, check_target, devices, require
from server.provider import Pending

FIXTURE = "e44aba3ef2a05e8ef2849aa60d9b371c43043fdd"
INPUTS = {
    "api": "1740a81bb7b22e7eb0b6520b685d450f5953bb5787391e6a8740f9c7409d8c81",
    "cron": "35d53e3561b988078351256e982f746d62f147f3179faa40cc583da2078daa6c",
    "worker": "bdc1d3432e7f2c1fc888ec61f8ad8397becfb5693cd986ba11dae04c0a526c14",
    "web": "e7d90182dd2696934329181c963b9f43d78db59db5580ffc417396c853186efa",
    "sink": "2520640d4e512f544827f8556231a937210ab8cea7d6c26d967dbfedef06b06d",
}
WORKERS = ("worker-0", "worker-1")
ROOT = Path("incident-measurement/development")


def services():
    # The lab image supplies Python plus a read-only mounted source tree.
    manifest = northwind_services(dict.fromkeys(("api", "worker", "web"), BASE), 42)
    for name in ("api", "worker", "web", "cron"):
        manifest[name]["command"] = ["python", "-B", "-u", name + ".py"]
    manifest["cron"]["config_refs"]["API_VERSION"] = "config://api-version/42"
    manifest["redis"]["command"][-1] += " --appendonly yes --appendfsync always"
    revision(manifest)
    return manifest


def template(t):
    require(t.docker and stopped(t.validate()), "Expected a stopped Docker builder")
    data = json.loads(Path("transferred.json").read_text())
    digest = Path("ubuntu.raw.sha256").read_text().split()[0]
    require(
        data == dict(destination=read("efi-target"), digest=digest)
        and re.fullmatch("[0-9a-f]{64}", digest)
        and digest == "8d1b6286d7dad1f82be7e4e0acd75e18d63daeaf7a279b89566bae6ed8f76966",
        "Unverified template",
    )
    for name, value in INPUTS.items():
        require(
            hashlib.sha256(Path(f"fixture/{name}.py").read_bytes()).hexdigest() == value,
            "Unverified fixture input",
        )
    return data


def wait_services(c, mid):
    end = time.monotonic() + 200
    last = None
    while time.monotonic() < end:
        try:
            state = console(c, mid, "status", "")
            if state.get("stage") != last:
                last = state.get("stage")
                print("starting", last, flush=True)
            if state == dict(stage="ready", state="active", daemon="active"):
                health = console(c, mid, "health", "")
                require(
                    health["ok"] is True
                    and health["orders"] == 0
                    and set(health["services"]) == set(services()) | {"observer"},
                    "Dirty source",
                )
                return
        except (Pending, TimeoutError):
            pass
        require(c.machine.get(mid).phase == "running", "Base failed to boot")
        time.sleep(1)
    raise TimeoutError("Northwind containers did not become ready")


class Development(Session):
    commit_sha = FIXTURE

    def __init__(self, t, state, commit):
        super().__init__(t, state, commit)
        self.client = self.c
        self.trial = "dev-" + state["batch"]
        self.services = services()
        self.source = None
        self.inventory = t.inventory

    def save(self, event):
        self.commit(self.t.intent("development"), event, self.state)

    def labels(self, part):
        return {"relay-hub": self.trial, "hub-role": part, "hub-op": self.state["owner"]}

    def record(self, event, data):
        require(
            self.state.setdefault("project", data["project_id"]) == data["project_id"], "Project drift"
        )
        self.state["events"].append(dict(event=event, **data))
        self.save(event)
        print(event, data["operation_id"], {k: len(v) for k, v in data["inventory"].items()}, flush=True)

    def new_lan(self):
        net = self.new("network", "private", lambda labels: self.c.network.create(labels=labels))
        return net, virtax.NetDevice(name="lan", network=net.id, egress=False)

    def bind(self, oid):
        require(
            self.source is None
            and "owner" not in self.state
            and self.state["events"][-1]["operation_id"] == oid,
            "Reused base",
        )
        image = template(self.t)
        self.state.update(owner=oid, template=image, services=self.services, commit_sha=FIXTURE)
        self.save("template")
        c = self.c
        boot = self.new(
            "disk", "system", lambda labels: c.disk.copy(image["destination"], labels=labels)
        )
        extra = []
        for name in ("postgres", "redis"):
            disk = self.new("disk", name, lambda labels: c.disk.create(1 << 30, labels=labels))
            extra.append(virtax.BlockDevice(disk=disk.id, name=name))
        net, nic = self.new_lan()
        extra.append(nic)
        node = self.state["base_node"]

        def start(labels):
            self.network(net, set())
            check_target(
                c.cluster.node(node),
                virtax.Needs(architecture="x86-64", interrupt_controller=None),
                node,
            )
            return c.machine.create(
                virtax.FromEfi(disk=boot.id, architecture="x86-64"),
                on=node,
                cpus=2,
                memory=2 << 30,
                devices=extra,
                labels=labels,
            )

        self.source = vm = self.new("machine", "source", start)
        self.network(net, {vm.id})
        disks, nets = devices(vm.shape)
        require(
            vm.on == node
            and disks == {"boot": boot.id, **{d.name: d.disk for d in extra[:2]}}
            and set(nets) == {"lan"}
            and nets["lan"].network == net.id
            and nets["lan"].egress is False
            and not c.port.list(),
            "Unverified base",
        )
        wait_services(c, vm.id)
        self.check()
        self.save("before-seed")
        require(console(c, vm.id, "seed", "") == {"ok": True}, "Seed receipt missing")
        self.save("seeded")

    def owned_vm(self, mid):
        m = self.c.machine.get(mid)
        require(
            m.id == mid
            and mid not in self.state["inventory"]["machine"]
            and m.labels.get("relay-hub") == self.trial
            and self.owns_operation(m.labels)
            and m.labels.get("hub-role") in ("source", "machine")
            and not self.c.port.list(machine=mid),
            "Untrusted VM",
        )
        return m

    def owns_operation(self, labels):
        return any(e["operation_id"] == labels.get("hub-op") for e in self.state["events"])

    def guest(self, mid, action, arg):
        m = self.owned_vm(mid)
        require(
            (action == "read" and re.fullmatch("[a-f0-9]{64}", arg))
            or (
                action == "write"
                and arg == "a"
                and m.labels["hub-role"] == "machine"
                and self.state["events"][-1]["event"] == "task-write"
                and self.state["events"][-1]["machine_id"] == mid
            ),
            "Unapproved guest action",
        )
        return guest(self.c, mid, action, arg)

    def placement_for(self, op, mid, action):
        self.t.verify()
        require(
            time.time() < self.t.layout["deadline"]
            and not self.c.port.list()
            and op["project_id"] == self.state["project"]
            and self.owns_operation({"hub-op": op["id"]}),
            "Scope changed",
        )
        active = [m for m in self.c.machine.list() if not stopped(m) or m.wanted != "stopped"]
        for m in active:
            self.owned_vm(m.id)
        require(len(active) <= 2 and (action != "create-machine" or len(active) == 1), "Guest limit")
        source = self.state["base_node"]
        if mid != self.source.id:
            require(
                any(e.get("machine_id") == mid for e in self.state["events"])
                or any(m.id == mid and m.labels["hub-op"] == op["id"] for m in active),
                "Unknown task",
            )
            source = WORKERS[1 - WORKERS.index(source)]
        target = WORKERS[1 - WORKERS.index(source)]
        if action in ("capture", "create-point", "fork", "create-machine"):
            host = source if action in ("capture", "create-point") else target
            room = pool(self.c)["hosts"][host]
            print(action, host, "available", room["limit"] - room["used"], flush=True)
            require(room["limit"] - room["used"] >= MIN_FREE + (3 << 30), "Low workspace capacity")
        return Placement(
            self.trial,
            mid,
            source,
            self.t.layout["subjects"][1 + WORKERS.index(source)],
            self.t.layout["deadline"],
            target,
            self.t.layout["subjects"][1 + WORKERS.index(target)],
            1,
            frozenset(FENCES),
            frozenset({"lan"}),
        )

    def retire_children(self):
        """Delete only this synthetic project's positively identified test allocations."""
        for kind in ("machine", "point", "disk", "network"):
            api = getattr(self.c, kind)
            for item in api.list(labels={"relay-hub": self.trial}):
                if (
                    kind != "point"
                    and item.labels.get("hub-op") == self.state.get("owner")
                    and any(
                        r["kind"] == kind
                        and r["id"] in (None, item.id)
                        and item.labels == self.labels(r["part"])
                        for r in self.state["resources"]
                    )
                ):
                    continue  # builder resources use Session's exact creation receipts below
                self.t.verify()
                labels = item.labels
                require(
                    item.id not in self.state["inventory"][kind]
                    and self.owns_operation(labels)
                    and labels.get("relay-hub") == self.trial
                    and labels.get("hub-role")
                    in {
                        "machine": {"machine"},
                        "point": {"point"},
                        "disk": {"postgres", "redis", "boot"},
                        "network": {"nic-lan"},
                    }[kind],
                    "Unrecognized workspace resource",
                )
                if kind == "machine":
                    m = self.owned_vm(item.id)
                    if not stopped(m) or m.wanted != "stopped":
                        self.save("stopping:" + item.id)
                        api.stop(item.id, force=True, wait=True)
                    settled = self.owned_vm(item.id)
                    require(stopped(settled) and settled.wanted == "stopped", "Pending machine")
                if kind == "point":
                    require(
                        len(item.disks) == 3
                        and {d.name for d in item.disks} == {"boot", "postgres", "redis"}
                        and all(d.disk not in self.state["inventory"]["disk"] for d in item.disks),
                        "Original disk in cut",
                    )
                if kind == "disk":
                    require(not item.frozen, "Point still referenced")
                self.save("removing:" + item.id)
                require(api.get(item.id).labels == labels, "Changed ownership")
                api.remove(item.id)
                require(not api.list(labels=labels), "Missing removal receipt")
                self.save("removed:" + item.id)

    def finish(self):
        self.retire_children()
        self.release()
        require(self.t.inventory() == self.state["inventory"], "Trial inventory drift")
        self.state["closed"] = True
        self.save("inventory-restored")
        print("Initial inventory restored", flush=True)


def _planning_child(state, url, pid, sid, oid, base_id, source, challenge, initial):
    """The parent retains the trial locks and is the only cleanup authority."""
    from scripts.hub_virtax_workspace import _plan_worker
    from server.db import DB
    from server.hub.jobs import Runner

    provider, layout = begin()
    try:
        t = Trial(provider.client, layout)
        require(
            state["subjects"] == layout["subjects"]
            and state["trial"] == t.trial
            and state["project"] == pid
            and state["owner"] == base_id
            and state["events"][-1]["event"] == "task-dispatch"
            and state["events"][-1]["operation_id"] == oid,
            "Worker trial changed",
        )
        lab = Development(t, state, None)
        lab.source = lab.owned_vm(source)
        h = SimpleNamespace(database=DB(url), pid=pid, sid=sid)
        worker = _plan_worker(
            h, lab, base_id, source, challenge, initial, drop=True, on_explored=lambda: os._exit(77)
        )
        worker.runner = Runner(h.database, seconds=15)
        worker.tick(oid)
        raise RuntimeError("Child did not reach exploration")
    finally:
        provider.close()


def crash_worker(h, lab, oid, base_id, source, challenge, initial):
    args = lab.state, h.database.url, h.pid, h.sid, oid, base_id, source, challenge, initial
    # Spawn a clean interpreter with independent gRPC/DB connections. No private
    # data is put in argv. An unplanned exit must not count as a successful trial.
    child = multiprocessing.get_context("spawn").Process(target=_planning_child, args=args)
    child.start()
    try:
        child.join(timeout=360)
        require(child.exitcode == 77, "Unexpected child outcome")
    finally:
        if child.is_alive():
            child.kill()
            child.join()
        child.close()


def reserve(t, source, rolling, state, commit, root, mode, base_node):
    batch = root.name
    if mode == "cleanup":
        require(
            state
            and state["batch"] == batch
            and not state.get("closed")
            and state["trial"] == t.trial
            and state["subjects"] == t.layout["subjects"],
            "No matching open trial",
        )
    else:
        require(not state and time.time() + 780 < t.layout["deadline"], "Short or reused reservation")
        inspect(t, source, rolling)
        template(t)
        room = pool(t.client)["hosts"][base_node]
        require(
            room["limit"] - room["used"] >= MIN_FREE + (6 << 30)
            and all(n["available_kib"] >= 6 * 1024**2 for n in t.fingerprints[1:]),
            "Base pressure",
        )
        state.update(
            trial=t.trial,
            subjects=t.layout["subjects"],
            base_node=base_node,
            inventory=t.inventory(),
            resources=[],
            events=[],
            batch=batch,
        )
        commit(t.intent("development"), "begin", state)


def drive(t, source, rolling, state, commit, root, mode, base_node):
    reserve(t, source, rolling, state, commit, root, mode, base_node)
    lab = Development(t, state, commit)
    try:
        if mode != "cleanup":
            from scripts.hub_virtax_lab_api import controller
            from scripts.hub_virtax_workspace import run

            with controller(root.resolve()) as h:
                run(h, lab, resume=mode == "resume", crash=crash_worker if mode == "crash" else None)
    except Exception as exc:
        print("Trial stopped", type(exc).__name__, flush=True)
        for m in t.client.machine.list(labels={"relay-hub": lab.trial}):
            print("Before cleanup", m.labels.get("hub-role"), m.phase, m.wanted, m.on, flush=True)
        raise
    finally:
        lab.finish()
        inspect(t, source, rolling)


def main():
    args = sys.argv[1:]
    require(
        len(args) == 2 and args[0] in ("plan", "resume", "crash", "cleanup"),
        "Expected plan WORKER, resume WORKER, crash WORKER or cleanup BATCH",
    )
    mode, value = args
    cleanup = mode == "cleanup"
    require(re.fullmatch("[0-9a-f]{24}", value) if cleanup else value in WORKERS, "Unknown target")
    batch = value if cleanup else secrets.token_hex(12)
    root = ROOT / batch
    require((root / "ledger.json").is_file() if cleanup else not root.exists(), "Check journal")
    provider, layout = begin()
    try:
        t = Trial(provider.client, layout)
        with (
            locked(Path("exercise")) as (source, _),
            locked(Path("incident-measurement/journal")) as (rolling, _),
            locked(root) as (state, commit),
        ):
            print("Workspace batch", batch, flush=True)
            drive(t, source, rolling, state, commit, root, mode, value)
    finally:
        provider.close()


if __name__ == "__main__":
    main()
