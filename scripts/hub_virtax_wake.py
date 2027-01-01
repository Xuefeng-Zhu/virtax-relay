"""One cold restart of the retained private Docker witness and source per reservation.

From the original trial directory run `check`, then `start --temporary-exclude-worker-1`.
SDK 0.1.25 cannot pin start() to a worker. For this dedicated pair only, exclude
the second worker during the starts and restore its placement even on failure.
Any interrupted journal needs operator review. Never replay a start.
"""

import hashlib
import ipaddress
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import virtax

from scripts.check_hub_resources import read_json
from scripts.hub_virtax import locked
from scripts.hub_virtax_boot import begin, read
from scripts.hub_virtax_lab import check
from scripts.hub_virtax_resume import identify, incident_points, require, stopped
from scripts.hub_virtax_trial import Trial
from scripts.resident_native import deadline
from server.native import _ready, _running

PEER, SOURCE = "peer", "northwind-source"
SECOND = "worker-1"
JOURNAL = Path("incident-measurement/wake")


def window_journal(root, end, review, *, cleanup=False):
    """Select under both incident locks. Preserve the original, unnumbered receipt."""
    now = time.time()
    require(type(end) is int and now < end <= now + 3600 and not root.is_symlink())
    seen, unfinished = set(), None
    if root.exists():
        entries = [root, *(p for p in root.iterdir() if p.is_dir())]
        for directory in entries:
            require(not directory.is_symlink() and not (directory / "ledger.tmp").exists())
            path = directory / "ledger.json"
            require(not path.is_symlink())
            if not path.exists():
                # Preflight can fail before the first journaled operation.
                require(directory == root or directory.name == str(end))
                continue
            receipt = read_json(path)
            prior, complete = review(receipt["state"], receipt["events"][-1]["event"])
            require(type(prior) is int and 0 < prior <= end and prior not in seen)
            require(directory == root or directory.name == str(prior))
            seen.add(prior)
            if not complete:
                require(unfinished is None)
                unfinished = prior, directory
    latest = max(seen, default=0)
    if cleanup:
        require(unfinished is not None and unfinished[0] == latest)
        return unfinished[1]
    require(unfinished is None and latest <= now)
    return root / str(end)


def wake_journal(t, source):
    def review(state, event):
        require(state["binding"] == source["binding"])
        require(state["machines"] == {PEER: read(PEER), SOURCE: t.source_id})
        return state["deadline"], (
            event == "verified"
            and state["placement"] == "included"
            and state["worker"] == SECOND
            and state["pending"] is None
            and state["running"] == [PEER, SOURCE]
        )

    return window_journal(JOURNAL, t.layout["deadline"], review)


def _placement(t, *, restoring=False):
    """Read back the exact control and worker identities, including during exclusion."""
    nodes = t.client.cluster.nodes()
    (control,) = nodes.controls
    require(control.name == nodes.leader == "ctl-0" and str(control.at) == t.layout["addresses"][0])
    workers = {w.name: w for w in nodes.members}
    require(len(nodes.members) == 2 and set(workers) == {"worker-0", SECOND})
    for index, name in enumerate(("worker-0", SECOND), 1):
        node = workers[name]
        require(node.kind == "worker" and str(node.at) == t.layout["addresses"][index])
        if not restoring:
            require(node.health == "alive" and node.membership == "serving" and not node.held)
    if not restoring:
        require(workers["worker-0"].placement == "included")
    require(workers[SECOND].placement in ("included", "excluded"))
    return workers[SECOND].placement


def _machine(t, vm, name, running, disks, lan, net):
    require(vm.labels == t.labels(name) and identify(t, t.layout, vm) == name)
    require(not vm.moving and not vm.arriving and vm.from_ is None)
    if name in running:
        require(_running(vm).on == "worker-0")
    else:
        require(stopped(vm) and vm.wanted == "stopped")
    if name == SOURCE:
        require(vm.inside is None and vm.shape.kind == "efi")
        require(vm.shape.cpus == 2 and vm.shape.memory == 2 << 30)
        address = lan["source"]
        roles = {"boot": "system", "postgres": "postgres", "redis": "redis"}
    else:
        require(vm.shape.kind == "oci" and vm.shape.memory == 512 << 20)
        require(vm.inside.command == ("/usr/local/bin/python",))
        require(vm.inside.args == ("-c", Path("fixture/peer.py").read_text()))
        require(vm.inside.when_it_ends == "stop")
        address = lan["peer"]
        roles = {"boot": "peer-python"}
    devices = {d.name: d for d in vm.shape.devices}
    require(len(vm.shape.devices) == len(roles) + 1 and devices.keys() == {*roles, "lan"})
    nic = devices["lan"]
    require(isinstance(nic, virtax.NetDevice) and nic.network == net.id and nic.egress is False)
    require(nic.address == address)
    for key, role in roles.items():
        device = devices[key]
        require(isinstance(device, virtax.BlockDevice) and device.mount_at is None)
        disk = _ready(t.client.disk.get(device.disk))
        require(
            device.disk == disk.id == read(role) and disk.labels == t.labels(role) and not disk.frozen
        )
        if name == SOURCE:
            require(disk.id == disks[key])


def inspect(t, source, rolling, running=(), *, excluded=False):
    c = t.client
    require(t.docker and t.generation == 1 and t.source_id == read(SOURCE))
    require(t.layout == json.loads(Path("relay-layout.json").read_text()))
    require(t.placement == json.loads(Path("placement.json").read_text()))
    require(t.attested_sha == hashlib.sha256(Path("transferred.json").read_bytes()).hexdigest())
    check(t.layout)
    require(t.layout["deadline"] - time.time() <= 3600)
    placement = "excluded" if excluded else "included"

    def verify():
        require(_placement(t) == placement)

    # Trial.verify normally requires both workers to be included.
    guard = SimpleNamespace(verify=verify, trial=t.trial, source_id=t.source_id)
    incident_points(c, guard, source, rolling)
    for state in (source, rolling):
        require(state["binding"] == [t.trial, t.source_id, "worker-0", t.layout["subjects"][1]])
        (cut,) = [v for v in state["points"].values() if v["status"] == "ready"]
        require(cut["generation"] == t.generation and cut["host_id"] == state["binding"][3])
        require(all(v["status"] in ("ready", "released") for v in state["points"].values()))
        require(all(v["status"] == "released" for v in state["environments"].values()))
    ids = {PEER: read(PEER), SOURCE: t.source_id}
    require(len(set(ids.values())) == 2)
    machines = c.machine.list()
    require(set(ids.values()) <= {m.id for m in machines})
    for machine in machines:
        role = identify(t, t.layout, machine)
        if machine.id not in ids.values():
            require(stopped(machine) and machine.wanted == "stopped")
        else:
            require(ids[role] == machine.id and source["stops"][machine.id] == role)
    lan = json.loads(Path("lan.json").read_text())
    net = c.network.get(read("synthetic"))
    require(net.id == read("synthetic") and net.labels == t.labels("synthetic") and net.extern is None)
    block = ipaddress.IPv4Network(str(net.range))
    require(block.prefixlen == 24 and lan == dict(source=str(block[2]), peer=str(block[3])))
    require({m.id for m in c.machine.list(network=net.id)} == set(ids.values()))
    for name, ident in ids.items():
        vm = c.machine.get(ident)
        require(vm.id == ident)
        _machine(t, vm, name, running, cut["disks"], lan, net)
    require(not c.port.list())
    verify()
    return ids


def wake(t, source, rolling, state, commit):
    require(not state)
    t.verify()
    ids = inspect(t, source, rolling)
    require(t.layout["deadline"] > time.time() + 90)
    intent = t.intent("wake")
    state.update(
        binding=source["binding"],
        machines=ids,
        running=[],
        deadline=t.layout["deadline"],
        worker=SECOND,
        placement="included",
    )
    cluster = t.client.cluster
    commit(intent, "before:exclude", state)
    require(_placement(t) == "included")
    try:
        cluster.exclude(SECOND)
        require(_placement(t) == "excluded")
        state["placement"] = "excluded"
        commit(intent, "after:exclude", state)
        for name, ident in ids.items():
            require(inspect(t, source, rolling, state["running"], excluded=True) == ids)
            state["pending"] = name
            commit(intent, "before:start:" + name, state)
            seconds = min(150, int(t.layout["deadline"] - time.time()) - 30)
            require(seconds > 0 and _placement(t) == "excluded")
            with deadline(seconds):
                result = t.client.machine.start(ident, wait=True)
            require(isinstance(result, virtax.Arrived) and result.machine.id == ident)
            require(_running(result.machine).on == "worker-0")
            started = [*state["running"], name]
            require(inspect(t, source, rolling, started, excluded=True) == ids)
            state.update(running=started, pending=None)
            commit(intent, "after:start:" + name, state)
    finally:
        # Restore only the placement this window changed. An uncertain reply
        # permits a read-back, never another mutation.
        if _placement(t, restoring=True) == "excluded":
            try:
                commit(intent, "before:include", state)
            finally:
                try:
                    cluster.include(SECOND)
                except Exception:
                    require(_placement(t, restoring=True) == "included")
        require(_placement(t, restoring=True) == "included")
        state["placement"] = "included"
        commit(intent, "placement:restored", state)
        print("worker-1 included", flush=True)
    require(inspect(t, source, rolling, state["running"]) == ids)
    t(intent, "inspect")
    commit(intent, "verified", state)


def main():
    args = sys.argv[1:]
    require(args in (["check"], ["start", "--temporary-exclude-worker-1"]))
    provider, layout = begin()
    try:
        t = Trial(provider.client, layout)
        with (
            locked(Path("exercise")) as (source, _),
            locked(Path("incident-measurement/journal")) as (rolling, _),
        ):
            directory = wake_journal(t, source)
            if args == ["check"]:
                inspect(t, source, rolling)
                print("verified stopped pair and retained incident inventory")
            else:
                with locked(directory) as (state, commit):
                    wake(t, source, rolling, state, commit)
                print("two original machines on worker-0, guest health unverified")
    finally:
        provider.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Wake stopped. Check journal, machine phases and worker-1 placement before proceeding.")
