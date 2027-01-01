"""Transfer a pinned, locally prepared EFI image to a new Virtax block without a public URL."""

import hashlib
import ipaddress
import json
import os
import sys
import zlib
from datetime import timedelta
from pathlib import Path

import virtax

from scripts.hub_virtax_lab import check, require
from server.native import NativeProvider, _observe, _ready, _running
from server.provider import Pending

SIZE = 8 << 30
BLOCK = 32 << 20
IMAGE = "docker.io/library/python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14"

# Executed exclusively in the isolated, NIC-less helper on a newly created secondary disk.
WRITE = """import os,sys,hashlib,zlib
from pathlib import Path
if not __debug__: sys.exit(2)
assert Path('/sys/block/vdb/serial').read_text().strip()=='target'
assert Path('/sys/block/vda/serial').read_text().strip()=='boot'
assert Path('/sys/block/vdb/size').read_text().strip()=='16777216'
assert '/dev/vdb' not in Path('/proc/mounts').read_text()
offset=int(sys.argv[1])
data=zlib.decompress(sys.stdin.buffer.read())
assert len(data)==32<<20 and 0<=offset<= (8<<30)-len(data)
assert hashlib.sha256(data).hexdigest()==sys.argv[2]
with open('/dev/vdb','r+b',buffering=0) as out:
    for i in range(0,len(data),1<<20):
        part=data[i:i+(1<<20)]
        if os.pread(out.fileno(),len(part),offset+i)!=part:
            assert os.pwrite(out.fileno(),part,offset+i)==len(part)
    os.fsync(out.fileno())
    assert hashlib.sha256(os.pread(out.fileno(),len(data),offset)).hexdigest()==sys.argv[2]
print(sys.argv[2])
"""


def read(role):
    return Path(role + ".id").read_text().strip()


def begin():
    os.umask(0o077)
    layout = json.loads(Path("relay-layout.json").read_text())
    check(layout)
    trial = "trial-" + layout["ids"][0]
    os.environ.update(
        VIRTAX_API=layout["addresses"][0],
        VIRTAX_API_KEY=Path(".virtax-state/api-key").read_text().strip(),
        RELAY_CLUSTER_ID=trial,
    )
    provider = NativeProvider()
    provider._verify_topology("inspect", {})
    return provider, layout


class Builder:
    def __init__(self, client, layout):
        self.client = client
        self.layout = layout
        self.docker = layout.get("fixture") == "docker"
        self.trial = ("docker-" if self.docker else "trial-") + layout["ids"][0]

    def verify(self):
        require(self.layout == json.loads(Path("relay-layout.json").read_text()))
        check(self.layout)
        nodes = self.client.cluster.nodes()
        require(len(nodes.members) == 2)
        for node in nodes.members:
            require(node.name in ("worker-0", "worker-1") and node.kind == "worker")
            require(str(node.at) == self.layout["addresses"][1 + int(node.name[-1])])
            require(
                node.health == "alive"
                and node.membership == "serving"
                and node.placement == "included"
                and not node.held
            )

    def labels(self, role):
        return {"relay-hub": self.trial, "hub-role": role}

    def create(self, role, kind, callback):
        labels = self.labels(role)
        bucket = getattr(self.client, kind)
        self.verify()
        require(not bucket.list(labels=labels))
        Path(role + ".intent").touch(exist_ok=False)
        resource = callback(labels)
        require(resource.id and resource.labels == labels)
        Path(role + ".id").write_text(resource.id)
        if kind == "disk":
            return _observe(resource, bucket.get, _ready, timeout=240)
        if kind == "machine":
            return _observe(resource, bucket.get, _running, timeout=160)
        return resource

    def helper(self):
        c = self.client
        require(
            not c.disk.list(labels={"relay-hub": self.trial})
            and not c.machine.list(labels={"relay-hub": self.trial})
        )
        boot = self.create("efi-loader", "disk", lambda labels: c.disk.from_image(IMAGE, labels=labels))
        target = self.create("efi-target", "disk", lambda labels: c.disk.create(SIZE, labels=labels))
        self.create(
            "helper",
            "machine",
            lambda labels: c.machine.create(
                virtax.FromOci(disk=boot.id),
                labels=labels,
                on="worker-0",
                command=["/usr/local/bin/python"],
                args=["-c", "import time; time.sleep(7200)"],
                when_it_ends="stop",
                devices=[virtax.BlockDevice(disk=target.id, name="target")],
            ),
        )
        if self.docker:
            self.network()

    def network(self):
        import secrets

        network = ipaddress.IPv4Network(
            f"10.{110 + secrets.randbelow(14)}.{secrets.randbelow(250)}.0/24"
        )
        require(all(ipaddress.IPv4Address(addr) not in network for addr in self.layout["addresses"]))
        net = self.create(
            "synthetic",
            "network",
            lambda labels: self.client.network.create(range=str(network), labels=labels),
        )
        require(net.extern is None and str(net.range) == str(network))
        addresses = dict(source=str(network[2]), peer=str(network[3]))
        Path("lan.json").write_text(json.dumps(addresses))

    def validate(self):
        self.verify()
        c = self.client
        vm = c.machine.get(read("helper"))
        require(
            vm.labels == self.labels("helper")
            and vm.shape.kind == "oci"
            and not c.port.list(machine=vm.id)
        )
        devices = vm.shape.devices
        require(
            len(devices) == 2
            and all(isinstance(d, virtax.BlockDevice) and d.mount_at is None for d in devices)
        )
        require(
            {d.name: d.disk for d in devices}
            == {"boot": read("efi-loader"), "target": read("efi-target")}
        )
        target = _ready(c.disk.get(read("efi-target")))
        require(target.labels == self.labels("efi-target") and target.size == SIZE and not target.frozen)
        return vm

    def transfer(self):
        machine = _running(self.validate())
        require(machine.on == "worker-0")
        digest = Path("ubuntu.raw.sha256").read_text().split()[0]
        image = Path("ubuntu.raw")
        require(image.stat().st_size == SIZE and not image.is_symlink())
        with image.open("rb") as file:
            require(hashlib.file_digest(file, "sha256").hexdigest() == digest)
        destination = read("efi-target")
        journal = Path("transfer-" + digest + ".jsonl")
        complete = set()
        if journal.exists():
            for line in journal.read_text().splitlines():
                r = json.loads(line)
                require(r["target"] == destination and r["machine"] == machine.id)
                if r["event"] == "after":
                    complete.add(r["offset"])
        with image.open("rb") as file, journal.open("a") as receipt:
            for offset in range(0, SIZE, BLOCK):
                raw = file.read(BLOCK)
                if offset in complete:
                    continue
                sha = hashlib.sha256(raw).hexdigest()

                def record(event):
                    receipt.write(
                        json.dumps(
                            dict(
                                target=destination,
                                machine=machine.id,
                                offset=offset,
                                event=event,
                                sha256=sha,
                            )
                        )
                        + "\n"
                    )
                    receipt.flush()
                    os.fsync(receipt.fileno())

                self.validate()
                record("before")
                output = bytearray()
                code = None
                with self.client.inside.exec(
                    machine.id,
                    ["/usr/local/bin/python", "-c", WRITE, str(offset), sha],
                    timeout=timedelta(seconds=150),
                ) as conn:
                    conn.send(virtax.Chunk(bytes=zlib.compress(raw, 1)))
                    conn.end()
                    for msg in conn:
                        if isinstance(msg, virtax.Output):
                            output.extend(msg.bytes)
                        if isinstance(msg, virtax.Exited):
                            code = msg.code
                require(code == 0 and output.decode().strip() == sha)
                record("after")
                if offset % (512 << 20) == 0:
                    print("verified MiB", (offset + BLOCK) >> 20, flush=True)
        Path("transferred.json").write_text(json.dumps(dict(digest=digest, destination=destination)))
        print("EFI image written, full digest checked")

    def source(self):
        c = self.client
        vm = self.validate()
        receipt = json.loads(Path("transferred.json").read_text())
        require(
            receipt["destination"] == read("efi-target")
            and receipt["digest"] == Path("ubuntu.raw.sha256").read_text().split()[0]
        )
        if vm.phase != "stopped":
            require(_running(vm).on == "worker-0")
            Path("stop-helper.intent").touch(exist_ok=False)
            c.machine.stop(vm.id, force=True)

            def stopped(m):
                if m.phase != "stopped" or m.wanted != "stopped" or m.on:
                    raise Pending("Waiting for image builder")

            _observe(vm, c.machine.get, stopped, timeout=60)
        require(self.validate().phase == "stopped")

        def get_or_create(role, kind, call):
            if not Path(role + ".id").exists():
                return self.create(role, kind, call)
            obj = getattr(c, kind).get(read(role))
            require(obj.labels == self.labels(role))
            return _ready(obj) if kind == "disk" else obj

        boot = get_or_create(
            "system", "disk", lambda labels: c.disk.copy(receipt["destination"], labels=labels)
        )
        extras = []
        for role in ("postgres", "redis"):
            disk = get_or_create(role, "disk", lambda labels: c.disk.create(1 << 30, labels=labels))
            extras.append(virtax.BlockDevice(name=role, disk=disk.id))
        net = get_or_create("synthetic", "network", lambda labels: c.network.create(labels=labels))
        existing = []
        if self.docker and Path("peer.id").exists():
            peer = _running(c.machine.get(read("peer")))
            require(peer.labels==self.labels("peer") and peer.on=="worker-0" and not c.port.list(machine=peer.id))
            existing.append(peer.id)
        require(net.extern is None and [m.id for m in c.machine.list(network=net.id)] == existing)
        addresses = json.loads(Path("lan.json").read_text()) if self.docker else {}
        extras.append(
            virtax.NetDevice(name="lan", network=net.id, address=addresses.get("source"), egress=False)
        )
        machine = self.create(
            "northwind-source",
            "machine",
            lambda labels: c.machine.create(
                virtax.FromEfi(disk=boot.id, architecture="x86-64"),
                on="worker-0",
                cpus=2,
                memory=2 << 30,
                devices=extras,
                labels=labels,
            ),
        )
        require(machine.on == "worker-0" and not c.port.list(machine=machine.id))
        print("EFI source running, three disks, private NIC, no published ports")
        if self.docker and not existing:
            self.peer()

    def peer(self):
        c = self.client
        addresses = json.loads(Path("lan.json").read_text())
        net = c.network.get(read("synthetic"))
        require(net.extern is None and net.labels == self.labels("synthetic"))
        disk = self.create("peer-python", "disk", lambda labels: c.disk.from_image(IMAGE, labels=labels))
        self.create(
            "peer",
            "machine",
            lambda labels: c.machine.create(
                virtax.FromOci(disk=disk.id),
                on="worker-0",
                memory=512 << 20,
                command=["/usr/local/bin/python"],
                args=["-c", Path("fixture/peer.py").read_text()],
                when_it_ends="stop",
                devices=[
                    virtax.NetDevice(name="lan", network=net.id, address=addresses["peer"], egress=False)
                ],
                labels=labels,
            ),
        )


if __name__ == "__main__":
    provider, layout = begin()
    try:
        builder = Builder(provider.client, layout)
        {
            "helper": builder.helper,
            "transfer": builder.transfer,
            "source": builder.source,
            "network": builder.network,
            "peer": builder.peer,
        }[sys.argv[1]]()
    finally:
        provider.close()
