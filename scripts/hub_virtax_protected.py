"""Short paired latency exercise on a new private, WAL-protected Northwind fixture.

Run as 'sample', 'paired' (two HTTP paths) or 'cleanup BATCH' from the EFI
builder directory. Never resume the retained incident source or retire its cuts.
"""

import ipaddress
import json
import re
import secrets
import sys
import time
from dataclasses import replace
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

    def __init__(self, t, state, commit):
        super().__init__(t, state, commit)
        self.trial = "measure-" + state["batch"]
        self.layout = t.layout

    def new_lan(self):
        # The pinned EFI fixture binds to a fixed address and trusts exactly
        # one peer /32. Reuse the numbers only, on a separate private network.
        lan = json.loads(Path("lan.json").read_text())
        check_pair(lan["source"], lan["peer"])
        subnet = ipaddress.ip_network(lan["source"] + "/24", strict=False)
        require(
            all(ipaddress.ip_address(x) not in subnet for x in self.layout["addresses"]),
            "Management network overlap",
        )
        self.state["lan"] = lan
        net = self.new(
            "network", "private", lambda labels: self.c.network.create(range=str(subnet), labels=labels)
        )
        require(str(net.range) == str(subnet), "Guest subnet changed")
        self.net = net
        return net, self.nic("source")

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
                on=NODE,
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
                and m.on == NODE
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
                    and disks
                    == {"boot": ids["system"], "postgres": ids["postgres"], "redis": ids["redis"]},
                    "Source disk drift",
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

    def measure(self, root, paired):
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
            for mode in ("baseline", "rolling"):
                alive()
                self(self.intent("admission"), "inspect")
                require(time.time() + 300 < self.layout["deadline"], "Insufficient runway")
                summaries[mode] = run(
                    self, root, mode, 60, 5, source_worker=NODE, adapter=adapter, peer_http=paired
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
                    runs=summaries,
                    replication=stream,
                    final=final,
                    wal_bytes=wal,
                ),
            )


def main():
    args = sys.argv[1:]
    cleanup = len(args) == 2 and args[0] == "cleanup" and re.fullmatch("[0-9a-f]{24}", args[1])
    require(cleanup or args in (["sample"], ["paired"]), "Expected sample, paired or cleanup BATCH")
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
            lab = Protected(t, state, commit)
            try:
                if not cleanup:
                    with deadline(720):
                        lab.measure(root, args[0] == "paired")
            finally:
                lab.finish()
                inspect(t, source, rolling)
    finally:
        provider.close()


if __name__ == "__main__":
    main()
