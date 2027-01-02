"""Allocate a private EFI Base or approved synthetic launch from a verified boot disk."""

import time

import virtax

from server.hub.managed_base import ownership
from server.hub_virtax import FENCES, Placement, _host_id, check_target, devices, require
from server.native import _observe, _ready, _running

NEEDS = virtax.Needs(architecture="x86-64", interrupt_controller=None)
DATA_BYTES = 1 << 30


def efi_input(op, launch):
    """Keep ordinary deploy and upgrade operations out of the private EFI lab."""
    if launch is None:
        return op.get("kind") in ("base_init", "base")
    from scripts.hub_virtax_base_guest import release_lab
    from server.hub.identity import digest

    binding = op.get("intent", {}).get("binding", {})
    return (
        op.get("kind") == "deploy"
        and isinstance(launch, dict)
        and release_lab(launch)
        and launch["operation"] == op["id"]
        and launch["scope"] == [op["project_id"], op["environment_id"], op["generation"]]
        and binding.get("launch")
        and binding["from_version"] is None
        and binding["environment_id"] == op["environment_id"]
        and binding["generation"] == op["generation"]
        and binding["revision_digest"] == digest(launch["release"])
        and binding["revision_id"] == "rev_" + digest([op["project_id"], binding["revision_digest"]])
    )


def allocate(client, op, placement, boot_id, guard, *, cpus=2, memory=2 << 30, launch=None):
    """Call once under ManagedBase's journal. Bind source_id to the returned ID for inspection.

    The caller reserves a nonproduction worker and stages the boot volume. An ambiguous
    write propagates to the journal owner. Never retry, adopt or delete a partial set here.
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
        and isinstance(boot_id, str)
        and boot_id.strip()
        and type(cpus) is int
        and 0 < cpus < 1 << 32
        and type(memory) is int
        and 0 < memory < 1 << 64,
        "Invalid Base allocation",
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
    labels = ownership(op) | {"relay-hub": placement.trial_id}
    environment = {"hub-environment": op["environment_id"]}
    generation = environment | {"hub-generation": str(op["generation"])}
    binding = {
        k: op.get(k)
        for k in ("id", "project_id", "environment_id", "generation", "kind", "status", "digest")
    }
    disks = {"boot": boot_id}
    lan = None

    def authorize():
        current = guard()
        # Runner.guard returns its current operation. A provider may also wrap
        # the lease check in a callback that raises on denial and returns None.
        require(
            current is None
            or current is True
            or (isinstance(current, dict) and all(current.get(k) == v for k, v in binding.items())),
            "Base lease refused or changed",
        )
        require(placement.valid_until > time.time(), "Base reservation expired")

    def tags(role):
        return labels | {"hub-role": role}

    def inventory(mid=None):
        """Recheck the entire set before the next write and after the VM starts."""
        check_target(client.cluster.node(placement.source_worker), NEEDS, placement.source_worker)
        attached = [mid] if mid else []
        require(
            [m.id for m in client.machine.list(labels=environment)] == attached,
            "Unexpected Base machine",
        )
        require(
            len(set(disks.values())) == len(disks)
            and sorted(d.id for d in client.disk.list(labels=generation)) == sorted(disks.values()),
            "Unexpected Base disk inventory",
        )
        for role, did in disks.items():
            disk = _ready(client.disk.get(did))
            require(
                disk.id == did
                and disk.frozen is False
                and (role == "boot" or disk.size == DATA_BYTES)
                and tags(role).items() <= disk.labels.items()
                and [m.id for m in client.machine.list(disk=did)] == attached,
                "Base disk ownership or attachment changed",
            )
        require(
            [n.id for n in client.network.list(labels=generation)] == ([lan] if lan else []),
            "Unexpected Base network",
        )
        if lan:
            net = client.network.get(lan)
            require(
                net.id == lan
                and net.extern is None
                and tags("lan").items() <= net.labels.items()
                and [m.id for m in client.machine.list(network=lan)] == attached,
                "Base LAN is not private",
            )
        authorize()

    authorize()
    for role in ("postgres", "redis"):
        inventory()
        disk = client.disk.create(DATA_BYTES, labels=tags(role))
        require(disk.id and disk.labels == tags(role), "Unexpected disk receipt")
        disks[role] = disk.id
        _observe(disk, client.disk.get, _ready, timeout=90)
    inventory()
    net = client.network.create(labels=tags("lan"))
    require(net.id and net.labels == tags("lan") and net.extern is None, "Unexpected LAN receipt")
    lan = net.id
    extra = [virtax.BlockDevice(name=role, disk=disks[role]) for role in ("postgres", "redis")]
    extra.append(virtax.NetDevice(name="lan", network=lan, egress=False))
    inventory()
    machine = client.machine.create(
        virtax.FromEfi(disk=boot_id, architecture=NEEDS.architecture),
        on=placement.source_worker,
        cpus=cpus,
        memory=memory,
        devices=extra,
        labels=tags("source"),
    )
    mid = machine.id
    require(mid and machine.labels == tags("source"), "Unexpected Base machine receipt")
    _observe(machine, client.machine.get, _running, timeout=90)
    vm = _running(client.machine.get(mid))
    actual, nets = devices(vm.shape)
    require(
        vm.id == mid
        and vm.on == placement.source_worker
        and vm.labels == tags("source")
        and vm.needs == NEEDS
        and vm.shape.cpus == cpus
        and vm.shape.memory == memory
        and actual == disks
        and nets.keys() == {"lan"}
        and nets["lan"].network == lan
        and nets["lan"].egress is False
        and not client.port.list(machine=mid),
        "Unexpected live Base machine",
    )
    inventory(mid)
    return mid
