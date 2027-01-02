"""Exercise the installed Virtax request encoders with an offline inventory."""

from copy import copy
from dataclasses import replace
from types import SimpleNamespace

import pytest
import virtax
from test_hub_virtax import Lab, disk, machine
from virtax._sync.disk import Disks
from virtax._sync.machine import Machines
from virtax._sync.network import Networks

from scripts.hub_virtax_allocate import allocate
from server.hub.managed_base import ownership
from server.provider import Pending, ReviewRequired


@pytest.fixture
def base():
    lab = Lab()
    c = lab.client
    lab.op = dict(
        id="allocate",
        environment_id="base",
        project_id="project",
        generation=2,
        status="running",
        kind="base_init",
    )
    lab.placement = replace(lab.placement, source_id="", nics=frozenset({"lan"}))
    lab.tags = ownership(lab.op) | {"relay-hub": lab.placement.trial_id}
    lab.boot = c.disk.add(**disk("prepared", lab.tags | {"hub-role": "boot"}))
    lab.boot.size = 8 << 30
    lab.node = c.cluster.node(lab.placement.source_worker)
    c.cluster.node = lambda name: lab.node
    listing = c.machine.list

    def machines(*, disk=None, **kwargs):
        if disk is None:
            return listing(**kwargs)
        return [
            m
            for m in c.machine.items.values()
            if any(getattr(dev, "disk", None) == disk for dev in m.shape.devices)
        ]

    class Intercepted(Exception):
        pass

    def intercept(method, request):
        lab.requests.append(request)
        raise Intercepted

    wire = SimpleNamespace(unary=intercept)
    lab.after = lambda role, item: item

    def create_disk(size, *, labels):
        with pytest.raises(Intercepted):
            Disks(wire).create(size, labels=labels)
        role = labels["hub-role"]
        item = c.disk.add(**disk("new-" + role, labels))
        item.size = size
        return lab.after(role, item)

    def create_network(*, labels):
        with pytest.raises(Intercepted):
            Networks(wire).create(labels=labels)
        return lab.after("lan", c.network.add(id="private", labels=labels, extern=None))

    def create_machine(start, *, on, devices, labels, cpus, memory):
        with pytest.raises(Intercepted):
            Machines(wire).create(
                start,
                on=on,
                devices=devices,
                labels=labels,
                cpus=cpus,
                memory=memory,
            )
        boot = virtax.BlockDevice(name="boot", disk=start.disk)
        vm = c.machine.add(**machine("new-vm", labels, on, [boot, *devices]))
        vm.shape.cpus, vm.shape.memory = cpus, memory
        return lab.after("source", vm)

    c.machine.list, c.machine.create = machines, create_machine
    c.disk.create, c.network.create = create_disk, create_network

    def guard():
        lab.guards.append(len(lab.requests))
        return lab.op

    lab.allocate = lambda **kwargs: allocate(c, lab.op, lab.placement, lab.boot.id, guard, **kwargs)
    return lab


def test_private_efi_and_exclusive_generation(base):
    assert base.allocate(cpus=3, memory=4 << 30) == "new-vm"
    pg, redis, lan, vm = base.requests
    assert pg.size == redis.size == 1 << 30 and not lan.HasField("extern")
    for request, role in zip(base.requests, ("postgres", "redis", "lan", "source"), strict=True):
        assert dict(request.described.labels.labels) == base.tags | {"hub-role": role}
    assert vm.on == base.placement.source_worker
    assert vm.start.efi.disk == "prepared" and vm.start.efi.HasField("architecture")
    assert (vm.start.efi.size.cpus, vm.start.efi.size.memory) == (3, 4 << 30)
    assert {d.block.name: d.block.disk for d in vm.devices if d.HasField("block")} == {
        "postgres": "new-postgres",
        "redis": "new-redis",
    }
    (nic,) = [d.net for d in vm.devices if d.HasField("net")]
    assert (nic.name, nic.network) == ("lan", "private")
    assert nic.egress.WhichOneof("egress") == "everything" and not nic.egress.everything
    assert set(base.guards) == set(range(5))


def test_accepted_resources_can_settle_without_repeating_requests(base):
    def pending_receipt(role, item):
        early = copy(item)
        if role in ("postgres", "redis"):
            early.ready = False
        if role == "source":
            early.phase = "starting"
        return early

    base.after = pending_receipt
    assert base.allocate() == "new-vm"
    assert len(base.requests) == 4


def test_lease_change_after_first_disk_stops_allocation(base):
    def guard():
        return base.op if not base.requests else base.op | {"generation": 3}

    with pytest.raises(ReviewRequired, match="lease"):
        allocate(base.client, base.op, base.placement, base.boot.id, guard)
    assert len(base.requests) == 1


@pytest.mark.parametrize("role", ["postgres", "redis", "lan", "source"])
def test_lost_reply_never_retries_or_adopts_partial_inventory(base, role):
    def lose(current, item):
        if current == role:
            raise TimeoutError
        return item

    base.after = lose
    with pytest.raises(TimeoutError):
        base.allocate()
    count = len(base.requests)
    assert count == ("postgres", "redis", "lan", "source").index(role) + 1
    with pytest.raises(ReviewRequired):
        base.allocate()
    assert len(base.requests) == count
    assert base.client.disk.get("prepared") is base.boot


@pytest.mark.parametrize(
    "fault",
    [
        "held",
        "bound",
        "expired",
        "fences",
        "wrong_network",
        "wrong_arch",
        "wrong_worker",
        "wrong_owner",
        "frozen",
        "shared",
        "lost",
        "pending",
        "duplicate",
        "foreign_lan",
    ],
)
def test_denied_before_any_create(base, fault):
    p, c = base.placement, base.client
    if fault == "held":
        base.op["status"] = "held"
    elif fault == "bound":
        base.placement = replace(p, source_id="existing")
    elif fault == "expired":
        base.placement = replace(p, valid_until=0)
    elif fault == "fences":
        base.placement = replace(p, fences=p.fences - {"egress"})
    elif fault == "wrong_network":
        base.placement = replace(p, nics=frozenset({"lan", "second"}))
    elif fault == "wrong_arch":
        base.node.has = virtax.Has(architecture="arm64", interrupt_controllers=())
    elif fault == "wrong_worker":
        base.node.name = "other"
    elif fault == "wrong_owner":
        base.boot.labels["hub-project"] = "other"
    elif fault == "frozen":
        base.boot.frozen = True
    elif fault == "shared":
        base.source.shape.devices.append(virtax.BlockDevice(name="other", disk=base.boot.id))
    elif fault == "lost":
        base.boot.lost = "old-worker"
    elif fault == "pending":
        base.boot.ready = False
    elif fault == "duplicate":
        c.disk.add(**disk("duplicate", base.boot.labels))
    elif fault == "foreign_lan":
        c.network.add(id="other", labels=base.tags, extern=None)
    with pytest.raises(Pending if fault == "pending" else ReviewRequired):
        base.allocate()
    assert not base.requests


@pytest.mark.parametrize("limit", range(5))
def test_guard_stops_each_write_and_final_return(base, limit):
    def guard():
        if len(base.requests) >= limit:
            raise RuntimeError("expired")

    with pytest.raises(RuntimeError, match="expired"):
        allocate(base.client, base.op, base.placement, base.boot.id, guard)
    assert len(base.requests) == limit


@pytest.mark.parametrize("fault", ["shared", "external", "size", "wrong_host", "egress", "port", "disk"])
def test_readback_rejects_drift_before_returning_a_guest(base, fault):
    def tamper(role, item):
        if role == "lan":
            if fault == "shared":
                base.source.shape.devices.append(virtax.NetDevice(name="other", network=item.id))
            elif fault == "external":
                item.extern = "public"
            elif fault == "size":
                base.client.disk.get("new-postgres").size = 128
        if role == "source":
            if fault == "wrong_host":
                item.on = "unapproved"
            elif fault == "egress":
                item.shape.devices[-1] = replace(item.shape.devices[-1], egress=True)
            elif fault == "port":
                base.client.port.list = lambda machine: ["public"]
            elif fault == "disk":
                base.boot.frozen = True
        return item

    base.after = tamper
    with pytest.raises(ReviewRequired):
        base.allocate()
    assert len(base.requests) == (3 if fault in ("shared", "external", "size") else 4)
