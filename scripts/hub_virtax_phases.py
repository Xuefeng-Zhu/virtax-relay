"""Bounded synthetic request isolation drill on the original, idle two-worker lab.

Invoke as exercise or cleanup BATCH in the private Docker fixture directory.
Never adopts the original disks, networks or machines. Each new resource has
a durable intent and an exact owner label before any potentially lost reply.
"""

import ipaddress
import json
import re
import secrets
import sys
import time
from datetime import timedelta
from pathlib import Path

import virtax

from scripts.hub_virtax import locked
from scripts.hub_virtax_boot import IMAGE, begin
from scripts.hub_virtax_resume import identify, incident_points, stopped
from scripts.hub_virtax_rolling import MIN_FREE, pool
from scripts.hub_virtax_trial import Trial
from server.hub_virtax import require
from server.native import _observe, _ready, _running

STAGES = ("before", "waiting", "after")
PROBES = ("connection", "retry", "cron")
SOURCE, TARGET = "worker-0", "worker-1"
# The idle lab has two 512 MiB actors, one retained cut at a time and
# one clone. Reserve another 3 GiB per worker above the untouched floor.
# The independent EFI rolling writer has its own high-water mark.
DRILL_HEADROOM = MIN_FREE + (3 << 30)
ROOT = Path("incident-measurement/requests")
PROGRAM = Path(__file__).with_name("hub_virtax_phase_guest.py")
ACCESS = """
from pathlib import Path
import sys, time
p=Path("/tmp/phase") / sys.argv[1]
if sys.argv[1] in ("send","permit","probe"):
    p.touch(exist_ok=False)
else:
    end=time.monotonic()+15
    while True:
        if p.exists():
            value=p.read_text()
            if len(sys.argv)==2 or value==sys.argv[2]:
                print(value,end="")
                break
        if time.monotonic()>end:
            sys.exit(1)
        time.sleep(.05)
"""


def access(c, vm, key, expect=None):
    require(
        key in ("ready", "stage", "nonce", "receipts", "result", "send", "permit", "probe"),
        "Unknown file",
    )
    args = ["/usr/local/bin/python", "-c", ACCESS, key]
    if expect is not None:
        args.append(expect)
    data, code = bytearray(), None
    with c.inside.exec(vm.id, args, timeout=timedelta(seconds=20)) as stream:
        stream.end()
        for msg in stream:
            if isinstance(msg, virtax.Output):
                data.extend(msg.bytes)
                require(len(data) <= 2048, "Excess guest data")
            if isinstance(msg, virtax.Exited):
                code = msg.code
    require(code == 0, f"Failed to observe {key}")
    value = data.decode()
    require(expect is None or value == expect, "Wrong stage")
    return value


def verified_result(value, stage, nonce, positive):
    row = json.loads(value)
    require(
        stage in STAGES
        and re.fullmatch("[0-9a-f]{64}", nonce)
        and row == dict(stage=stage, nonce=nonce, **dict.fromkeys(PROBES, positive))
        and all(row[k] is positive for k in PROBES),
        "Process, phase or connectivity mismatch",
    )
    return row


def witness(c, vm, samples):
    raw = access(c, vm, "receipts")
    require(
        [json.loads(line) for line in raw.splitlines()] == [dict(sample=s) for s in samples],
        "Unexpected witness deliveries",
    )


class Session:
    def __init__(self, t, state, commit):
        self.t, self.c, self.state, self.commit = t, t.client, state, commit

    def save(self, event):
        self.commit(self.t.intent("request-phases"), event, self.state)

    def observers(self):
        return set()

    def check(self, *, launch=False):
        self.t.verify()
        require(
            self.state["trial"] == self.t.trial
            and self.state["subjects"] == self.t.layout["subjects"]
            and not self.c.port.list(),
            "Changed placement or public port",
        )
        allowed = {
            r["id"] for r in self.state["resources"] if r["kind"] == "machine" and not r["removed"]
        }
        allowed.update(self.observers())
        active = {m.id for m in self.c.machine.list() if not stopped(m) or m.wanted != "stopped"}
        require(active <= allowed and len(active) <= 3, "Unexpected guests")
        if launch:
            require(
                len(active) < 3 and time.time() + 300 < self.t.layout["deadline"],
                "Short reservation or guest limit",
            )
            hosts = pool(self.c)["hosts"]
            require(
                all(hosts[h]["limit"] - hosts[h]["used"] >= DRILL_HEADROOM for h in (SOURCE, TARGET)),
                "Insufficient disk headroom",
            )

    def labels(self, part):
        return {"relay-hub": self.t.trial, "request-trial": self.state["batch"], "part": part}

    def owned(self, row, item):
        require(
            item.id
            and item.id not in self.state["inventory"][row["kind"]]
            and item.labels == self.labels(row["part"])
            and row["id"] in (None, item.id),
            "Original or unowned resource",
        )
        return item

    def new(self, kind, part, create):
        self.check(launch=True)
        labels = self.labels(part)
        api = getattr(self.c, kind)
        require(not api.list(labels=labels), "Repeated allocation")
        row = dict(kind=kind, part=part, id=None, removed=False)
        self.state["resources"].append(row)
        self.save("allocate:" + part)
        item = self.owned(row, create(labels))
        row["id"] = item.id
        self.save("allocated:" + part)
        if kind == "network":
            require(item.extern is None, "Network has external access")
            return item
        ready = _observe(item, api.get, _running if kind == "machine" else _ready, timeout=90)
        return self.owned(row, ready)

    def release(self, start=0):
        for row in reversed(self.state["resources"][start:]):
            if row["removed"]:
                continue
            api = getattr(self.c, row["kind"])
            matches = api.list(labels=self.labels(row["part"]))
            if row["id"] is None and len(matches) == 1:
                row["id"] = self.owned(row, matches[0]).id
                self.save("reconciled:" + row["part"])
            self.check()
            if not matches and row.get("removing"):
                require(row["id"] not in [x.id for x in api.list()], "Changed ownership")
            else:
                require(len(matches) == 1, "Review uncertain request resource")
                item = self.owned(row, matches[0])
                row["id"] = item.id
                if row["kind"] == "machine" and (not stopped(item) or item.wanted != "stopped"):
                    self.save("stop:" + row["part"])
                    self.c.machine.stop(item.id, force=True, wait=True)
                    settled = self.owned(row, api.get(item.id))
                    require(stopped(settled) and settled.wanted == "stopped", "Guest not stopped")
                row["removing"] = True
                self.save("remove:" + row["part"])
                self.owned(row, api.get(item.id))
                api.remove(item.id)
                require(not api.list(labels=self.labels(row["part"])), "Removal incomplete")
            row["removed"] = True
            self.save("removed:" + row["part"])

    def network(self, net, expected):
        current = self.c.network.get(net.id)
        require(
            current.labels == net.labels
            and current.extern is None
            and {m.id for m in self.c.machine.list(network=net.id)} == expected,
            "Network drift",
        )

    def launch(self, name, disk, net, expected, *, point=None, address=None, peer=None):
        require(not disk.frozen, "Unexpected frozen boot disk")
        if point:
            start = virtax.FromPoint(point=point.id, disk=disk.id)
            options = {}
            host = TARGET
        else:
            start = virtax.FromOci(disk=disk.id)
            host = SOURCE
            options = dict(
                memory=512 << 20,
                command=["/usr/local/bin/python"],
                args=["-c", PROGRAM.read_text(), name, peer, self.state["batch"]],
                when_it_ends="stop",
            )

        def create(labels):
            self.network(net, expected)
            return self.c.machine.create(
                start,
                on=host,
                labels=labels,
                devices=[virtax.NetDevice(name="lan", network=net.id, address=address, egress=False)],
                **options,
            )

        vm = self.new("machine", name, create)
        self.network(net, expected | {vm.id})
        by = {d.name: d for d in vm.shape.devices}
        require(
            vm.on == host
            and vm.shape.kind == "oci"
            and len(vm.shape.devices) == 2
            and set(by) == {"lan", "boot"}
            and by["lan"].egress is False
            and by["lan"].network == net.id
            and by["boot"].disk == disk.id
            and (not address or address == by["lan"].address)
            and not self.c.port.list(),
            "Unexpected guest layout",
        )
        return vm

    def run(self):
        netrange = ipaddress.IPv4Network(
            f"10.{110 + secrets.randbelow(14)}.{secrets.randbelow(250)}.0/24"
        )
        require(
            all(
                not netrange.overlaps(ipaddress.IPv4Network(str(net.range)))
                for net in self.c.network.list()
            ),
            "Overlapping subnet",
        )
        net = self.new(
            "network", "actors", lambda labels: self.c.network.create(range=str(netrange), labels=labels)
        )
        require(
            net.id not in self.state["inventory"]["network"] and str(net.range) == str(netrange),
            "Wrong subnet",
        )

        def actor(name, index, expected):
            disk = self.new(
                "disk", name + "-boot", lambda labels: self.c.disk.from_image(IMAGE, labels=labels)
            )
            return self.launch(
                name, disk, net, expected, address=str(netrange[index]), peer=str(netrange[3])
            )

        peer = actor("witness", 3, set())
        access(self.c, peer, "ready", "ready")
        source = actor("source", 2, {peer.id})
        access(self.c, source, "stage", "before")
        nonce = access(self.c, source, "nonce")
        require(re.fullmatch("[a-f0-9]{64}", nonce), "Missing process identity")
        for stage in STAGES:
            if stage == "waiting":
                access(self.c, source, "send")
            if stage == "after":
                access(self.c, peer, "permit")
            access(self.c, source, "stage", stage)
            expected = [] if stage == "before" else ["request"]
            witness(self.c, peer, expected)
            self.network(net, {peer.id, source.id})
            offset = len(self.state["resources"])
            before = self.t.inventory()
            start = time.monotonic()
            point = self.new(
                "point", stage + "-cut", lambda labels: self.c.machine.capture(source.id, labels=labels)
            )
            require(
                point.of == source.id and len(point.disks) == 1 and point.disks[0].name == "boot",
                "Wrong capture",
            )
            frozen = _ready(self.c.disk.get(point.disks[0].disk))
            require(frozen.frozen and frozen.id not in before["disk"], "Unexpected frozen disk")
            copy = self.new(
                "disk", stage + "-boot", lambda labels: self.c.disk.copy(frozen.id, labels=labels)
            )
            isolated = self.new(
                "network", stage + "-net", lambda labels: self.c.network.create(labels=labels)
            )
            require(isolated.id != net.id, "Reused witness network")
            clone = self.launch(stage, copy, isolated, set(), point=point)
            access(self.c, clone, "stage", stage)
            elapsed = round(time.monotonic() - start, 3)
            access(self.c, clone, "probe")
            result = verified_result(access(self.c, clone, "result"), stage, nonce, False)
            self.network(isolated, {clone.id})
            self.release(offset)
            require(self.t.inventory() == before, "Inventory drift after probe")
            access(self.c, source, "stage", stage)
            witness(self.c, peer, expected)
            result.update(
                point_id=point.id,
                clone_id=clone.id,
                source=SOURCE,
                clone=TARGET,
                cut_to_read_seconds=elapsed,
                witness_count=len(expected),
            )
            self.state["results"].append(result)
            self.save("checked:" + stage)
            print(json.dumps(result, sort_keys=True), flush=True)
        access(self.c, source, "probe")
        verified_result(access(self.c, source, "result"), "after", nonce, True)
        witness(self.c, peer, ["request", *PROBES])
        self.state["controls"] = list(PROBES)
        self.save("source-controls")
        print("One request and three positive controls, zero clone deliveries", flush=True)


def exercise(t, source, rolling, state, commit, batch, cleanup):
    require(t.docker and re.fullmatch("[0-9a-f]{24}", batch), "Expected Docker lab")
    session = Session(t, state, commit)
    if cleanup:
        require(state["batch"] == batch and not state.get("closed"), "Wrong or closed journal")
    else:
        require(not state and time.time() + 600 < t.layout["deadline"], "Reservation unavailable")
        incident_points(t.client, t, source, rolling)
        for m in t.client.machine.list():
            identify(t, t.layout, m)
            require(stopped(m) and m.wanted == "stopped", "Lab must be idle")
        require(
            all(node["available_kib"] >= 4 * 1024**2 for node in t.fingerprints[1:]), "Memory pressure"
        )
        state.update(
            trial=t.trial,
            subjects=t.layout["subjects"],
            batch=batch,
            inventory=t.inventory(),
            resources=[],
            results=[],
        )
        session.save("begin")
    try:
        if not cleanup:
            session.run()
    finally:
        session.release()
        require(t.inventory() == state["inventory"], "Lab inventory drift")
        incident_points(t.client, t, source, rolling)
        state["closed"] = True
        session.save("closed")
        print("Original inventory restored", flush=True)


def main():
    args = sys.argv[1:]
    cleanup = len(args) == 2 and args[0] == "cleanup"
    require(cleanup or args == ["exercise"], "Expected exercise or cleanup BATCH")
    batch = args[1] if cleanup else secrets.token_hex(12)
    require(re.fullmatch("[0-9a-f]{24}", batch), "Bad batch")
    path = ROOT / batch
    require((path / "ledger.json").is_file() if cleanup else not path.exists(), "Check journal")
    provider, layout = begin()
    try:
        t = Trial(provider.client, layout)
        with (
            locked(Path("exercise")) as (source, _),
            locked(Path("incident-measurement/journal")) as (rolling, _),
            locked(path) as (state, commit),
        ):
            print("Request batch", batch, flush=True)
            exercise(t, source, rolling, state, commit, batch, cleanup)
    finally:
        provider.close()


if __name__ == "__main__":
    main()
