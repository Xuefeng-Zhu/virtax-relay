"""Offline SDK requests. The helper programs are data, never executed on the test host."""

import hashlib
import random
import zlib
from dataclasses import replace
from types import SimpleNamespace

import pytest
import virtax
from test_hub_virtax import disk, machine
from test_hub_virtax_allocate import base as base
from virtax._sync.disk import Disks
from virtax._sync.inside import Inside
from virtax._sync.machine import Machines

from scripts import hub_virtax_base_upload as upload
from scripts.hub_virtax_allocate import allocate
from server.provider import ReviewRequired

TARGET = "new-boot"
LOADER = "new-loader"
MID = "upload-vm"
DATA = b"ABCD" + bytes(4) + b"WXYZ"
EVENTS = ["boot", "loader", "helper", "write-0", "write-4", "write-8", "hash", "stop", "remove", "free"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Stream:
    """Receive actual SDK-encoded stdin pieces and return receipts for an in-memory disk."""

    def __init__(self, lab, command):
        self.lab = lab
        self.command = command
        self.chunks = bytearray()
        self.events = iter(())

    def send(self, request):
        assert len(request.typed.bytes) <= 1 << 20
        self.chunks.extend(request.typed.bytes)

    def end(self):
        lab = self.lab
        script, *args = self.command[3:]
        assert self.command[:3] == ["/usr/local/bin/python", "-I", "-c"]
        if script == upload.WRITE:
            offset, expected = args
            data = zlib.decompress(self.chunks)
            assert sha(data) == expected and len(data) == upload.BLOCK
            i = int(offset)
            lab.contents[i : i + len(data)] = data
            lab.event("write-" + offset)
            digest = sha(lab.contents[i : i + len(data)])
        else:
            assert script == upload.READBACK and not args and not self.chunks
            lab.event("hash")
            digest = sha(lab.contents)
        self.events = iter(
            [
                virtax.Output(bytes=digest[:16].encode()),
                virtax.Output(bytes=digest[16:].encode() + b"\n"),
                virtax.Exited(code=lab.exit_code),
            ]
        )

    def __next__(self):
        return next(self.events)

    def close(self):
        pass


@pytest.fixture
def stage(base, tmp_path, monkeypatch):
    monkeypatch.setattr(upload, "BLOCK", 4)
    monkeypatch.setattr(upload, "SIZE", len(DATA))
    c = base.client
    c.disk.items.pop(base.boot.id)
    base.placement = replace(base.placement, trial_id="new-reservation")
    base.tags["relay-hub"] = base.placement.trial_id
    base.raw = tmp_path / "boot.raw"
    base.raw.write_bytes(DATA)
    base.contents = bytearray(len(DATA))
    base.exit_code = 0
    base.hook = lambda name: None
    base.efi = c.machine.create
    base.history = []

    def event(name):
        base.history.append(name)
        base.hook(name)

    def after(role, item):
        event(role)
        return item

    class Intercepted(Exception):
        pass

    def unary(method, request):
        base.requests.append(request)
        raise Intercepted

    def duplex(method, request, read):
        assert request.start.machine == MID
        return Stream(base, list(request.start.exec.command))

    wire = SimpleNamespace(unary=unary, duplex=duplex)

    def from_image(image, **kwargs):
        with pytest.raises(Intercepted):
            Disks(wire).from_image(image, **kwargs)
        return after("loader", c.disk.add(**disk(LOADER, kwargs["labels"])))

    def create(start, **kwargs):
        with pytest.raises(Intercepted):
            Machines(wire).create(start, **kwargs)
        boot = virtax.BlockDevice(name="boot", disk=start.disk)
        vm = c.machine.add(**machine(MID, kwargs["labels"], kwargs["on"], [boot, *kwargs["devices"]]))
        vm.shape.kind = "oci"
        return after("helper", vm)

    def stop(mid, *, force, wait):
        assert force and wait and mid == MID
        vm = c.machine.get(mid)
        vm.phase = vm.wanted = "stopped"
        vm.on = None
        event("stop")

    def remove(mid):
        assert mid == MID and c.machine.get(mid).phase == "stopped"
        del c.machine.items[mid]
        event("remove")
        return virtax.RemovedMachine(removed=mid, left=(LOADER, TARGET))

    def free(did):
        assert did == LOADER and not c.machine.list(disk=did)
        del c.disk.items[did]
        event("free")
        return did

    def guard():
        base.guards.append(len(base.history))
        return base.op

    base.event, base.after = event, after
    c.disk.from_image, c.disk.remove = from_image, free
    c.machine.create, c.machine.stop, c.machine.remove = create, stop, remove
    c.inside = Inside(wire)
    base.run = lambda lease=guard: upload.upload(c, base.op, base.placement, base.raw, sha(DATA), lease)
    return base


def test_verified_disk_is_detached_and_accepted_by_allocator(stage):
    c = stage.client
    assert stage.run() == TARGET
    assert stage.contents == DATA and stage.history == EVENTS
    assert set(stage.guards) == set(range(len(EVENTS) + 1))
    target, loader, helper = stage.requests
    assert target.size == len(DATA) and loader.image == upload.IMAGE and loader.HasField("architecture")
    assert helper.on == stage.placement.source_worker and helper.start.oci.disk == LOADER
    (device,) = helper.devices
    assert device.block.name == "target" and device.block.disk == TARGET
    assert not c.machine.list(disk=TARGET) and MID not in c.machine.items
    assert LOADER not in c.disk.items and c.machine.get("src") is stage.source
    assert c.disk.get(TARGET).labels == stage.tags | {"hub-role": "boot"}
    c.machine.create = stage.efi
    assert allocate(c, stage.op, stage.placement, TARGET, lambda: stage.op) == "new-vm"


@pytest.mark.parametrize(
    "fault", ["short", "digest", "link", "symlink", "held", "expired", "legacy", "other", "worker"]
)
def test_preflight_never_launches_on_bad_input(stage, fault):
    if fault == "short":
        stage.raw.write_bytes(DATA[:-1])
    elif fault == "digest":
        stage.raw.write_bytes(bytes(len(DATA)))
    elif fault == "link":
        stage.raw.with_suffix(".alias").hardlink_to(stage.raw)
    elif fault == "symlink":
        original = stage.raw.rename(stage.raw.with_suffix(".original"))
        stage.raw.symlink_to(original)
    elif fault == "held":
        stage.op["status"] = "held"
    elif fault == "expired":
        stage.placement = replace(stage.placement, valid_until=0)
    elif fault == "legacy":
        stage.placement = replace(stage.placement, trial_id="lab")
    elif fault == "other":
        stage.client.disk.add(**disk("other", stage.tags | {"relay-hub": "other"}))
    elif fault == "worker":
        stage.node.held = "maintenance"
    with pytest.raises(ReviewRequired):
        stage.run()
    assert not stage.requests


def test_large_incompressible_block_uses_sdk_framing(stage, monkeypatch):
    data = random.Random(0).randbytes(2 << 20)
    monkeypatch.setattr(upload, "BLOCK", len(data))
    monkeypatch.setattr(upload, "SIZE", len(data))
    stage.raw.write_bytes(data)
    stage.contents = bytearray(len(data))
    assert (
        upload.upload(stage.client, stage.op, stage.placement, stage.raw, sha(data), lambda: None)
        == TARGET
    )
    assert stage.contents == data and stage.history.count("write-0") == 1


def test_loader_can_never_alias_target(stage):
    stage.client.disk.from_image = lambda image, **kw: SimpleNamespace(id=TARGET, labels=kw["labels"])
    with pytest.raises(ReviewRequired, match="disk allocation"):
        stage.run()
    assert TARGET in stage.client.disk.items and stage.history == ["boot"]


@pytest.mark.parametrize("action", EVENTS)
def test_lost_ack_is_held_without_cleanup_or_replay(stage, action):
    def lose(event):
        if event == action:
            raise TimeoutError

    stage.hook = lose
    with pytest.raises(TimeoutError):
        stage.run()
    with pytest.raises(ReviewRequired):
        stage.run()
    assert stage.history == EVENTS[: EVENTS.index(action) + 1]
    assert TARGET in stage.client.disk.items


@pytest.mark.parametrize("limit", range(len(EVENTS) + 1))
def test_guard_before_each_dispatch_and_release(stage, limit):
    def lease():
        if len(stage.history) >= limit:
            return False

    with pytest.raises(ReviewRequired, match="lease"):
        stage.run(lease)
    assert stage.history == EVENTS[:limit]
    assert not limit or TARGET in stage.client.disk.items


@pytest.mark.parametrize(
    "fault",
    ["lan", "port", "shared", "swap", "worker", "image", "block", "exit", "hash", "relabel", "reuse"],
)
def test_unverified_writes_and_unsafe_cleanup_are_refused(stage, fault):
    c = stage.client

    def change(event):
        if event == "helper":
            vm = c.machine.get(MID)
            if fault == "lan":
                vm.shape.devices.append(virtax.NetDevice(name="lan", network="other"))
            elif fault == "port":
                c.port.list = lambda machine: ["public"]
            elif fault == "shared":
                stage.source.shape.devices.append(virtax.BlockDevice(name="extra", disk=TARGET))
            elif fault == "swap":
                vm.shape.devices[0] = virtax.BlockDevice(name="boot", disk=TARGET)
            elif fault == "worker":
                vm.on = "other"
            elif fault == "image":
                stage.raw.write_bytes(bytes(len(DATA)))
        if event == "write-0":
            if fault == "block":
                stage.contents[0] ^= 1
            elif fault == "exit":
                stage.exit_code = 1
        if event == "hash" and fault == "hash":
            stage.contents[0] ^= 1
        if event == "stop" and fault == "relabel":
            c.machine.get(MID).labels["hub-op"] = "other"
        if event == "remove" and fault == "reuse":
            stage.source.shape.devices.append(virtax.BlockDevice(name="extra", disk=LOADER))

    stage.hook = change
    with pytest.raises(ReviewRequired):
        stage.run()
    assert TARGET in c.disk.items and LOADER in c.disk.items
    assert ("stop" in stage.history) is (fault in ("relabel", "reuse"))
    assert ("remove" in stage.history) is (fault == "reuse")
