"""Stage a private Development Base on a new disk using one disposable OCI loader."""

import hashlib
import os
import re
import stat
import time
import zlib
from datetime import timedelta
from pathlib import Path

import virtax

from scripts.hub_virtax_allocate import NEEDS, efi_input
from scripts.hub_virtax_boot import BLOCK, IMAGE, SIZE, WRITE
from server.hub.managed_base import ownership
from server.hub_virtax import FENCES, Placement, _host_id, check_target, require
from server.native import _observe, _ready, _running

# A separate reader receives no expected digest. Its result must cover every byte.
READBACK = """import hashlib
from pathlib import Path
assert Path('/sys/block/vda/serial').read_text().strip() == 'boot'
assert Path('/sys/block/vdb/serial').read_text().strip() == 'target'
assert Path('/sys/block/vdb/size').read_text().strip() == '16777216'
assert '/dev/vdb' not in Path('/proc/mounts').read_text()
with open('/dev/vdb', 'rb') as disk:
    print(hashlib.file_digest(disk, 'sha256').hexdigest())
"""


def _verify(source, expected):
    info = os.fstat(source.fileno())
    require(
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == SIZE,
        "Expected a private 8 GiB raw image",
    )
    digest = hashlib.sha256()
    blocks = []
    for _ in range(0, SIZE, BLOCK):
        data = source.read(BLOCK)
        require(len(data) == BLOCK, "Truncated raw image")
        digest.update(data)
        blocks.append(hashlib.sha256(data).hexdigest())
    require(not source.read(1) and digest.hexdigest() == expected, "Unverified raw image")
    source.seek(0)
    return blocks


def upload(client, op, placement, raw, expected_sha256, guard, *, launch=None):
    """Upload a trusted local raw path once under the Base controller's exclusive lease.

    The caller must hold any ambiguous operation. Neither a failed write nor a
    cleanup is replayed. Only a verified, detached boot disk is returned.
    """
    require(
        efi_input(op, launch)
        and op.get("status") == "running"
        and all(
            isinstance(op.get(k), str) and op[k].strip() for k in ("id", "project_id", "environment_id")
        )
        and type(op.get("generation")) is int
        and op["generation"] > 0
        and callable(guard)
        and isinstance(expected_sha256, str)
        and re.fullmatch("[0-9a-f]{64}", expected_sha256),
        "Invalid Base upload",
    )
    require(
        isinstance(placement, Placement)
        and placement.source_id == ""
        and isinstance(placement.trial_id, str)
        and placement.trial_id.strip()
        and isinstance(placement.source_worker, str)
        and placement.source_worker.strip()
        and _host_id(placement.source_host)
        and type(placement.valid_until) is int
        and placement.nics == {"lan"}
        and FENCES <= placement.fences,
        "Missing private Base reservation",
    )
    trial = {"relay-hub": placement.trial_id}
    labels = ownership(op) | trial
    environment = {"hub-environment": op["environment_id"]}
    generation = environment | {"hub-generation": str(op["generation"])}
    binding = {
        key: op.get(key)
        for key in ("id", "kind", "status", "project_id", "environment_id", "generation", "digest")
    }
    disks = {}
    mid = None

    def tags(role):
        return labels | {"hub-role": role}

    def authorize():
        current = guard()
        require(
            current is None
            or current is True
            or (isinstance(current, dict) and all(current.get(k) == v for k, v in binding.items())),
            "Base lease refused or changed",
        )
        require(placement.valid_until > time.time(), "Base reservation expired")

    def inventory(*, stopped=False):
        check_target(client.cluster.node(placement.source_worker), NEEDS, placement.source_worker)
        attached = [mid] if mid else []
        require(
            [m.id for m in client.machine.list(labels=environment)] == attached
            and sorted(d.id for d in client.disk.list(labels=generation)) == sorted(disks.values())
            and not client.network.list(labels=generation),
            "Unexpected Base inventory",
        )
        for role, did in disks.items():
            disk = _ready(client.disk.get(did))
            require(
                disk.id == did
                and disk.labels == tags(role)
                and disk.frozen is False
                and (role != "boot" or disk.size == SIZE)
                and [m.id for m in client.machine.list(disk=did)] == attached,
                "Changed disk ownership or attachment",
            )
        if mid:
            vm = client.machine.get(mid)
            devices = vm.shape.devices
            require(
                vm.id == mid
                and vm.labels == tags("base-uploader")
                and vm.shape.kind == "oci"
                and vm.needs == NEEDS
                and len(devices) == 2
                and all(isinstance(d, virtax.BlockDevice) and d.mount_at is None for d in devices)
                and {d.name: d.disk for d in devices} == {"boot": loader, "target": target}
                and not client.port.list(machine=mid),
                "Changed upload helper or devices",
            )
            if stopped:
                require(vm.phase == vm.wanted == "stopped" and not vm.on, "Helper still active")
            else:
                require(_running(vm).on == placement.source_worker, "Unapproved upload worker")
        authorize()

    def execute(script, digest, *args, payload=None):
        command = ["/usr/local/bin/python", "-I", "-c", script, *args]
        output = bytearray()
        code = None
        inventory()
        with client.inside.exec(mid, command, timeout=timedelta(seconds=240)) as conn:
            if payload is not None:
                authorize()
                conn.send(virtax.Chunk(bytes=payload))
            conn.end()
            for msg in conn:
                require(code is None, "Unexpected message after helper exit")
                if isinstance(msg, virtax.Output):
                    output.extend(msg.bytes)
                    require(len(output) <= 65, "Excessive upload receipt")
                else:
                    require(isinstance(msg, virtax.Exited), "Unexpected upload result")
                    code = msg.code
        require(code == 0 and output == digest.encode() + b"\n", "Unverified EFI transfer")

    def remember(item, role):
        require(
            item.id and item.id not in disks.values() and item.labels == tags(role),
            "Invalid disk allocation receipt",
        )
        disks[role] = item.id
        _observe(item, client.disk.get, _ready, timeout=240)
        return item.id

    authorize()
    path = Path(raw)
    original = path.lstat()
    require(stat.S_ISREG(original.st_mode), "Expected a regular raw image")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as source:
        require(os.path.samestat(original, os.fstat(source.fileno())), "Raw image replaced")
        blocks = _verify(source, expected_sha256)
        require(
            not any(
                api.list(labels=trial)
                for api in (client.disk, client.network, client.machine, client.point)
            ),
            "Base reservation already in use",
        )
        inventory()
        target = remember(client.disk.create(SIZE, labels=tags("boot")), "boot")
        inventory()
        loader = remember(
            client.disk.from_image(
                IMAGE, architecture=NEEDS.architecture, labels=tags("base-uploader-boot")
            ),
            "base-uploader-boot",
        )
        inventory()
        helper = client.machine.create(
            virtax.FromOci(disk=loader),
            on=placement.source_worker,
            labels=tags("base-uploader"),
            command=["/usr/local/bin/python"],
            args=["-c", "import time; time.sleep(7200)"],
            when_it_ends="stop",
            devices=[virtax.BlockDevice(name="target", disk=target)],
        )
        mid = helper.id
        require(mid and helper.labels == tags("base-uploader"), "Invalid upload helper receipt")
        _observe(helper, client.machine.get, _running, timeout=160)
        for index, digest in enumerate(blocks):
            data = source.read(BLOCK)
            require(
                len(data) == BLOCK and hashlib.sha256(data).hexdigest() == digest, "Raw image changed"
            )
            execute(WRITE, digest, str(index * BLOCK), digest, payload=zlib.compress(data, 1))
        require(
            not source.read(1) and os.path.samestat(original, path.lstat()),
            "Raw image replaced",
        )
        execute(READBACK, expected_sha256)

    # No cascading disk removals. Recheck both detached disks before deleting
    # only the immutable ID returned by the pinned helper image request.
    inventory()
    client.machine.stop(mid, force=True, wait=True)
    inventory(stopped=True)
    removed = client.machine.remove(mid)
    require(removed.removed == mid and removed.left == (loader, target), "Ambiguous helper removal")
    mid = None
    inventory()
    require(loader != target and loader == disks["base-uploader-boot"], "Unexpected helper disk")
    require(client.disk.remove(loader) == loader, "Ambiguous helper disk removal")
    del disks["base-uploader-boot"]
    inventory()
    return target
