"""Short paired latency exercise on a new private, WAL-protected Northwind fixture.

Run as 'sample', 'paired' (two HTTP paths), 'guarded' or 'cleanup BATCH' from the EFI
builder directory. Use 'solo', 'split' or 'triple' for a remote peer with one, two
or three writer vCPUs respectively. Writer memory stays fixed at 2 GiB.
Never resume the retained incident source or retire its cuts.
"""

import hashlib
import ipaddress
import json
import re
import secrets
import sys
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import virtax

from scripts.hub_virtax import console, locked
from scripts.hub_virtax_boot import IMAGE, begin
from scripts.hub_virtax_development import Development, reserve
from scripts.hub_virtax_peer_http import check_pair
from scripts.hub_virtax_receiver import protected_receiver, web
from scripts.hub_virtax_rolling import HEALTHY, run, write
from scripts.hub_virtax_trial import Trial
from scripts.hub_virtax_wake import inspect
from scripts.resident_native import deadline
from server.hub_virtax import HubVirtax, Placement, devices, require
from server.native import _running

ROOT = Path("incident-measurement/protected")
NODE = "worker-1"
REMOTE_WRITERS = {"solo": 1, "split": 2, "triple": 3}

# Only the pinned, clean Northwind template checked by Development.bind.
# ext4 /opt/northwind/lan.json, 50 bytes, one extent. The detached copy is
# unmounted. No changes to the filesystem layout, inode, or other blocks.
LAN_SHA = "a284706036bdc99f53d5193b5c36baff9401189aa4132ea8e0a440b14d3a27cd"
CONFIGURE = r"""
import hashlib, json, os, sys
from pathlib import Path
if not __debug__: sys.exit(2)
assert Path('/sys/block/vda/serial').read_text().strip()=='boot'
assert Path('/sys/block/vdb/serial').read_text().strip()=='new-system'
assert Path('/sys/block/vdb/size').read_text().strip()=='16777216'
assert '/dev/vdb' not in Path('/proc/mounts').read_text()
offset=1190133760+565254*4096
new=sys.argv[1].encode()
assert len(new)==50 and set(json.loads(new))=={'source','peer'}
with open('/dev/vdb','r+b',buffering=0) as f:
    old=os.pread(f.fileno(),4096,offset)
    assert len(old)==4096 and hashlib.sha256(old[:50]).hexdigest()==sys.argv[2]
    block=new+old[50:]
    assert os.pwrite(f.fileno(),block,offset)==4096
    os.fsync(f.fileno())
    assert os.pread(f.fileno(),4096,offset)==block
print(hashlib.sha256(new).hexdigest())
"""


def fresh_lan(original, occupied, addresses):
    check_pair(original["source"], original["peer"])
    old = ipaddress.ip_network(original["source"] + "/24", strict=False)
    for shift in range(1, 14):
        second = (old[0].packed[1] - 110 + shift) % 14 + 110
        network = ipaddress.ip_network(f"10.{second}.{old[0].packed[2]}.0/24")
        if any(network.overlaps(subnet) for subnet in occupied):
            continue
        if any(ipaddress.ip_address(x) in network for x in addresses):
            continue
        return network, dict(source=str(network[2]), peer=str(network[3]))
    raise ValueError("No free private guest subnet")


def lsn(value):
    require(
        isinstance(value, str) and re.fullmatch(r"[0-9A-F]{1,8}/[0-9A-F]{1,8}", value),
        "Invalid WAL position",
    )
    high, low = value.split("/")
    return (int(high, 16) << 32) | int(low, 16)


def confirmed(row):
    require(row["policy"] is True and row["sync"] is True, "Protection lost")
    return lsn(row["through"])


def protect(lab, alive):
    def dispatch(action):
        alive()
        return console(lab.client, lab.source_id, action, "")

    until = time.monotonic() + 45
    while True:
        stream = dispatch("replication")
        require(stream["policy"] is False and stream["sync"] is False, "Existing protection")
        if stream["through"]:
            initial = lsn(stream["through"])
            break
        require(time.monotonic() < until, "Receiver did not report a flush position")
        time.sleep(0.5)
    before = dispatch("protect")
    start = confirmed(before)
    require(start >= initial, "Receiver moved backwards")
    require(dispatch("advance") == {"ok": True}, "Missing order receipt")
    after = dispatch("replication")
    require(confirmed(after) > start, "No WAL progress")
    return dict(before=before, after=after)


class Protected(Development):
    docker = True

    def __init__(self, t, state, commit, *, split=False, solo=False, triple=False):
        super().__init__(t, state, commit)
        require(not (solo and triple), "Conflicting writer sizes")
        require(split or not (solo or triple), "Resized writer requires a separate observer")
        self.source_cpus = 1 if solo else 3 if triple else 2
        self.trial = "measure-" + state["batch"]
        self.layout = t.layout
        self.peer_node = "worker-0" if split else NODE
        self.peer_host = self.layout["subjects"][1 if split else 2]
        require(not split or self.peer_host != self.layout["subjects"][2], "Shared worker host")

    def measurement_profile(self):
        return dict(
            writer_cpus=self.source_cpus,
            writer_bytes=self.source_memory,
            peer_worker=self.peer_node,
            peer_host=self.peer_host,
        )

    def new_lan(self):
        data = Path("lan.json").read_bytes()
        require(hashlib.sha256(data).hexdigest() == LAN_SHA, "Wrong image LAN")
        ranges = [ipaddress.ip_network(str(n.range)) for n in self.c.network.list()]
        subnet, lan = fresh_lan(json.loads(data), ranges, self.layout["addresses"])
        check_pair(lan["source"], lan["peer"])
        self.state["lan"] = lan
        net = self.new(
            "network", "private", lambda labels: self.c.network.create(range=str(subnet), labels=labels)
        )
        require(str(net.range) == str(subnet), "Guest subnet changed")
        self.configure_copy(json.dumps(lan))
        self.net = net
        return net, self.nic("source")

    def configure_copy(self, new):
        require(len(new.encode()) == 50, "Different configuration size")
        (row,) = [r for r in self.state["resources"] if r["part"] == "system"]
        target = self.owned(row, self.c.disk.get(row["id"]))
        require(not target.frozen and target.size == 8 << 30, "Unexpected copy")
        start = len(self.state["resources"])
        boot = self.new(
            "disk", "configurator", lambda labels: self.c.disk.from_image(IMAGE, labels=labels)
        )
        vm = self.new(
            "machine",
            "configurator-vm",
            lambda labels: self.c.machine.create(
                virtax.FromOci(disk=boot.id),
                on=NODE,
                memory=512 << 20,
                command=["/usr/local/bin/python"],
                args=["-c", "import time; time.sleep(300)"],
                when_it_ends="stop",
                devices=[virtax.BlockDevice(disk=target.id, name="new-system")],
                labels=labels,
            ),
        )
        self.check()
        require(
            vm.on == NODE
            and vm.shape.kind == "oci"
            and len(vm.shape.devices) == 2
            and all(isinstance(d, virtax.BlockDevice) and d.mount_at is None for d in vm.shape.devices)
            and {d.name: d.disk for d in vm.shape.devices} == {"boot": boot.id, "new-system": target.id},
            "Configurator must have only its boot disk and detached copy",
        )
        output = bytearray()
        code = None
        self.save("before-configure-copy")
        with self.c.inside.exec(
            vm.id,
            ["/usr/local/bin/python", "-I", "-c", CONFIGURE, new, LAN_SHA],
            timeout=timedelta(seconds=30),
        ) as conn:
            conn.end()
            for msg in conn:
                if isinstance(msg, virtax.Output):
                    output.extend(msg.bytes)
                    require(len(output) < 4096, "Unexpected output")
                if isinstance(msg, virtax.Exited):
                    code = msg.code
        digest = hashlib.sha256(new.encode()).hexdigest()
        require(code == 0 and output.decode().strip() == digest, "No verified configuration receipt")
        self.state["lan_digest"] = digest
        self.save("configured-copy")
        self.release(start)

    def nic(self, role):
        return virtax.NetDevice(
            name="lan", network=self.net.id, address=self.state["lan"][role], egress=False
        )

    def start_peer(self):
        self.source_id = self.source.id
        disk = self.new("disk", "python", lambda labels: self.c.disk.from_image(IMAGE, labels=labels))

        def launch(labels):
            self.network(self.net, {self.source_id})
            require(not disk.frozen, "Frozen observer boot disk")
            return self.c.machine.create(
                virtax.FromOci(disk=disk.id),
                on=self.peer_node,
                memory=512 << 20,
                command=["/usr/local/bin/python"],
                args=["-c", "import time; time.sleep(1800)"],
                when_it_ends="stop",
                devices=[self.nic("peer")],
                labels=labels,
            )

        peer = self.new("machine", "peer", launch)
        self.observer = SimpleNamespace(peer_id=peer.id, **self.state["lan"])
        self(self.intent("peer-http"), "inspect")

    def intent(self, env):
        return replace(self.t.intent(env), source_id=self.source_id)

    def __call__(self, intent, action):
        self.check()
        require(
            action in {"start", "inspect", "capture", "create-point", "retire", "remove-point"}
            and intent.actor_id == "northwind-lab"
            and intent.generation == self.t.generation
            and intent.lease == self.t.lease
            and intent.source_id == self.source_id
            and time.time() < self.layout["deadline"],
            "Outside measurement reservation",
        )
        ids = {r["part"]: r["id"] for r in self.state["resources"] if not r["removed"]}
        require(
            ids["source"] == self.source_id
            and ids["peer"] == self.observer.peer_id
            and self.peer_host == self.layout["subjects"][2 if self.peer_node == NODE else 1]
            and ids["private"] == self.net.id
            and self.net.labels == self.labels("private")
            and self.state["lan"] == dict(source=self.observer.source, peer=self.observer.peer),
            "Observer binding drift",
        )
        self.network(self.net, {ids["source"], ids["peer"]})
        for role in ("source", "peer"):
            m = _running(self.c.machine.get(ids[role]))
            (nic,) = [d for d in m.shape.devices if isinstance(d, virtax.NetDevice)]
            require(
                m.id == ids[role]
                and m.on == (NODE if role == "source" else self.peer_node)
                and m.labels == self.labels(role)
                and nic.name == "lan"
                and nic.network == self.net.id
                and nic.address == self.state["lan"][role]
                and nic.egress is False,
                "Host or NIC drift",
            )
            if role == "source":
                disks, _ = devices(m.shape)
                require(
                    m.inside is None
                    and m.shape.cpus == self.source_cpus
                    and m.shape.memory == self.source_memory
                    and disks
                    == {"boot": ids["system"], "postgres": ids["postgres"], "redis": ids["redis"]},
                    "Source shape or disk drift",
                )
            else:
                require(
                    m.shape.kind == "oci"
                    and [d.disk for d in m.shape.devices if isinstance(d, virtax.BlockDevice)]
                    == [ids["python"]],
                    "Unexpected observer disk",
                )
        return Placement(
            self.trial,
            self.source_id,
            NODE,
            self.layout["subjects"][2],
            self.layout["deadline"],
            nics=frozenset({"lan"}),
        )

    def journal(self, intent, event, state):
        require(state is self.state["runtime"], "Unbound runtime")
        if event == "before:create-point":
            self.state["events"].append(dict(event=event, operation_id=intent.operation_id))
        self.commit(intent, event, self.state)

    def measure(self, root, trial):
        require(
            (trial in REMOTE_WRITERS) == (self.peer_node != NODE)
            and self.source_cpus == REMOTE_WRITERS.get(trial, 2)
            and self.source_memory == 2 << 30,
            "Unexpected trial profile",
        )
        owner = self.t.intent("protected-source").operation_id
        self.state["events"].append(dict(event="base-dispatch", operation_id=owner))
        self.bind(owner)
        self.start_peer()
        adapter = HubVirtax(
            self.c,
            state=self.state.setdefault("runtime", {}),
            guard=self,
            journal=self.journal,
            guest=self.guest,
            source_labels=self.labels("source"),
        )
        proof = adapter._observe_guest(self.source_id, secrets.token_hex(32))
        adapter._verify_seed(proof)
        require(not proof["sync"], "Unexpected WAL policy")
        print("Private source and peer ready", flush=True)
        with protected_receiver(self, root) as alive:
            self.save("before-protect")
            stream = protect(self, alive)
            self.state["replication"] = stream
            self.save("synchronous-order")
            require(web(self)["orders"] == HEALTHY, "Unstable writer")
            print("WAL protected, both orders visible", flush=True)
            summaries = {}
            guard = None
            for mode in ("baseline", "rolling"):
                alive()
                self(self.intent("admission"), "inspect")
                require(time.time() + 300 < self.layout["deadline"], "Insufficient runway")
                if trial == "guarded" and mode == "rolling":
                    from scripts.hub_rolling_guard import RollingGuard

                    guard = RollingGuard(
                        json.loads((root / "baseline/run.json").read_text())["requests"]
                    )
                summaries[mode] = run(
                    self,
                    root,
                    mode,
                    60,
                    5,
                    source_worker=NODE,
                    adapter=adapter,
                    peer_http=trial == "paired",
                    guard=guard,
                )
                alive()
                print(mode, summaries[mode]["requests"], summaries[mode]["points"], flush=True)
            final = console(self.client, self.source_id, "replication", "")
            require(confirmed(final) >= confirmed(stream["after"]), "WAL continuity lost")
            wal = sum(p.stat().st_size for p in (root / "wal").iterdir() if p.is_file())
            require(wal > 0, "No independent WAL")
            write(
                root / "summary.json",
                dict(
                    Q02="unverified",
                    trial=trial,
                    **self.measurement_profile(),
                    runs=summaries,
                    replication=stream,
                    final=final,
                    wal_bytes=wal,
                ),
            )


def main():
    args = sys.argv[1:]
    cleanup = len(args) == 2 and args[0] == "cleanup" and re.fullmatch("[0-9a-f]{24}", args[1])
    require(
        cleanup or (len(args) == 1 and args[0] in ("sample", "paired", "guarded", *REMOTE_WRITERS)),
        "Expected sample, paired, guarded, split, solo, triple or cleanup BATCH",
    )
    batch = args[1] if cleanup else secrets.token_hex(12)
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
            print("Protected batch", batch, flush=True)
            reserve(t, source, rolling, state, commit, root, args[0], NODE)
            lab = Protected(
                t,
                state,
                commit,
                split=args[0] in REMOTE_WRITERS,
                solo=args[0] == "solo",
                triple=args[0] == "triple",
            )
            try:
                if not cleanup:
                    with deadline(720):
                        lab.measure(root, args[0])
            finally:
                lab.finish()
                inspect(t, source, rolling)
    finally:
        provider.close()


if __name__ == "__main__":
    main()
