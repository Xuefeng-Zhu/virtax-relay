"""Offline placement probes. SDK records, no cloud calls, disk allocation or database."""

import json
import time
from dataclasses import fields, replace
from types import SimpleNamespace as Obj
from uuid import uuid4

import pytest
import virtax
from test_hub_virtax import Lab, intent, machine

from scripts import hub_virtax_reservation as r
from server.hub import capacity
from server.hub.virtax import Runtime
from server.hub_virtax import DISKS, FENCES, Placement
from server.provider import Pending, ReviewRequired


def _member(cls, **kw):
    return cls(**(dict.fromkeys(f.name for f in fields(cls)) | kw))


def storage(one=4, two=4, reserve=10):
    shares = tuple(
        virtax.PoolHandedTo(node=k, handed=20 << 30, used=n << 30) for k, n in zip(r.WORKERS, (one, two))
    )
    volume = virtax.PoolVolumeSeen(
        volume="lab", size=40 << 30, used=(one + two) << 30, handed=40 << 30, by=shares
    )
    return virtax.PoolAnswer(volumes=(volume,), reserve=reserve << 30)


@pytest.fixture
def lab():
    now = int(time.time())
    hosts = {
        k: r.AzureHost(
            "westus2",
            str(i + 1),
            f"10.0.0.{i + 1}",
            r._digest(k),
            r._digest(k + "boot"),
            r._digest(k + "cpu"),
        )
        for i, k in enumerate(r.NAMES)
    }
    source, target = (hosts[k] for k in r.WORKERS)
    launch = dict(kind="deploy", id="launch", project_id="prj", environment_id="prod", generation=1)
    p = Placement(
        "lab",
        "",
        "worker-0",
        source.identity_sha256,
        now + 300,
        "worker-1",
        target.identity_sha256,
        1,
        frozenset(FENCES),
        frozenset({"lan"}),
    )
    sample = r.Sample(now, now + 300, hosts.copy(), dict.fromkeys(hosts, 6 << 20))
    proof = r.Evidence(("prj", "prod", 1, "launch"), p, (source, target), sample)
    ctl = _member(virtax.Control, name="ctl-0", at=hosts["ctl-0"].address)
    workers = tuple(
        _member(
            virtax.Worker,
            name=k,
            at=hosts[k].address,
            health="alive",
            membership="serving",
            placement="included",
            cpus=4,
            memory_total=16 << 30,
            memory_in_use=10 << 30,
            memory_given=2 << 30,
            has=virtax.Has(architecture="x86-64", interrupt_controllers=()),
        )
        for k in r.WORKERS
    )
    data = Obj(
        nodes=virtax.NodesAnswer(leader=ctl.name, controls=(ctl,), members=workers),
        pool=storage(),
        machines=[],
        ports=[],
        evidence=proof,
        external=None,
    )
    client = Obj(
        cluster=Obj(nodes=lambda: data.nodes, pool=lambda: data.pool),
        machine=Obj(list=lambda: data.machines),
        port=Obj(list=lambda: data.ports),
        network=Obj(get=lambda key: Obj(id=key, extern=data.external)),
    )
    data.p, data.launch, data.client, data.hosts = p, launch, client, hosts
    data.capture = dict(launch, kind="capture", id="cut")
    data.fork = dict(
        launch,
        kind="investigate",
        id="case",
        environment_id="copy",
        intent=dict(production_host=p.source_host, target_host=p.target_host, node_id=p.target_worker),
    )
    data.reader = r.AzureReservation(client, launch, p, hosts, lambda: data.evidence)
    data.machines.append(guest(data))
    return data


def guest(lab, clone=False):
    role = "machine" if clone else "source"
    labels = {"relay-hub": "lab", "hub-op": "case"} if clone else lab.reader.labels
    worker = "worker-1" if clone else "worker-0"
    block = [virtax.BlockDevice(name=k, disk=role + k) for k in DISKS]
    nic = virtax.NetDevice(name="lan", network=role + "-lan", egress=False)
    return Obj(**machine(role, labels | {"hub-role": role}, worker, [*block, nic]))


def test_sdk_point_and_clone_use_checked_direction(lab):
    """Run real operation guards up to the SDK transport boundary."""
    fake = Lab()
    client = fake.client
    client.cluster.nodes = lab.client.cluster.nodes
    client.cluster.pool = lab.client.cluster.pool
    client.port.list = lambda machine=None: []
    filtered = client.machine.list
    client.machine.list = lambda **kwargs: (
        filtered(**kwargs) if kwargs else list(client.machine.items.values())
    )
    src = fake.source
    src.on = lab.p.source_worker
    src.labels = lab.reader.labels | {"hub-role": "source"}
    client.network.add(id="private", extern=None, labels=lab.reader.labels | {"hub-role": "lan"})
    src.shape.devices[:] = [d for d in src.shape.devices if d.name in DISKS] + [
        virtax.NetDevice(name="lan", network="private", egress=False)
    ]
    reservation = r.AzureReservation(client, lab.launch, lab.p, lab.hosts, lambda: lab.evidence)
    jobs = dict(cut=lab.capture, case=lab.fork)
    runtime = Runtime(
        client,
        state={},
        source_labels=src.labels,
        journal=fake.journal,
        guest=lambda *args: dict(fake.guest(*args), sync=False),
        guard=lambda i, action: reservation(jobs[i.operation_id], i.source_id, action),
    )
    cut = runtime.capture(replace(intent("prod"), operation_id="cut"))
    copy = runtime.fork(
        replace(intent("copy"), operation_id="case"), cut["point_id"], lab.p.valid_until - 10
    )
    assert copy["status"] == "active" and copy["host_id"] == lab.p.target_host
    assert len(fake.requests) == 1 and fake.requests[0].on == "worker-1"
    assert reservation.nodes("prj") == []


def test_stable_lease_through_upload_launch_capture_and_full_target_lookup(lab):
    read = lab.reader
    src = lab.machines.pop()
    assert read.nodes("prj") == []
    assert read(lab.launch, "", "allocate") == lab.p
    helper = Obj(**machine("helper", read.labels | {"hub-role": "base-uploader"}, "worker-0", []))
    helper.shape.kind = "oci"
    lab.machines.append(helper)
    assert read(lab.launch, "", "allocate") == lab.p
    helper.phase = helper.wanted = "stopped"
    helper.on = None
    assert read(lab.launch, "", "allocate") == lab.p
    lab.machines.append(src)
    assert read(lab.launch, "", "allocate") == lab.p
    bound = replace(lab.p, source_id=src.id)
    for verb in ("inspect", "hosting"):
        assert read(lab.launch, src.id, verb) == bound
    health = {k: v for k, v in lab.capture.items() if k != "id"}
    assert read(health, src.id, "hosting") == bound
    for verb in ("capture", "create-point", "readback"):
        assert read(lab.capture, src.id, verb) == bound
    assert read.nodes("other") == []
    (node,) = capacity.eligible(read.nodes("prj"), [lab.p.source_host], int(time.time()))
    assert node["free"] == 1 and node["id"] == "worker-1" and node["host"] == lab.p.target_host
    assert node["valid_until"] == lab.p.valid_until > lab.evidence.sample.observed_at + 10
    for verb in (
        "reserve",
        "fork",
        "create-postgres",
        "create-boot",
        "create-redis",
        "create-nic-lan",
        "create-machine",
    ):
        assert read(lab.fork, src.id, verb) == bound
    lab.machines.append(guest(lab, clone=True))
    assert read.nodes("prj") == []
    with pytest.raises(ReviewRequired):
        read(lab.fork, src.id, "create-machine")
    lab.pool = storage(two=18)
    assert read(lab.fork, src.id, "verify-clone") == read(lab.fork, src.id, "readback") == bound
    with pytest.raises(ReviewRequired):
        read(dict(lab.fork, id="different"), src.id, "readback")
    copy = lab.machines[-1]
    copy.shape.devices[-1] = src.shape.devices[-1]
    with pytest.raises(ReviewRequired, match="Shared"):
        read(lab.fork, src.id, "readback")


@pytest.mark.parametrize(
    "change",
    [
        dict(source_id="already-bound"),
        dict(slots=True),
        dict(nics=frozenset({"wan"})),
        dict(valid_until=0),
        dict(target_worker="worker-0"),
        dict(target_host="bad"),
        dict(fences=frozenset(FENCES - {"storage"})),
    ],
)
def test_missing_reservations(lab, change):
    with pytest.raises(ReviewRequired):
        r.AzureReservation(
            lab.client, lab.launch, replace(lab.p, **change), lab.hosts, lambda: lab.evidence
        )


@pytest.mark.parametrize(
    "change",
    [
        dict(id="different"),
        dict(project_id="other"),
        dict(kind="base"),
        dict(environment_id="qa"),
        dict(generation=2),
        dict(generation=True),
    ],
)
def test_other_operations_never_own_launch(lab, change):
    with pytest.raises(ReviewRequired):
        lab.reader(dict(lab.launch, **change), "", "allocate")


@pytest.mark.parametrize(
    "fault",
    [
        "permit",
        "proof",
        "direction",
        "expired",
        "future",
        "scope",
        "boot",
        "cpu",
        "shorter",
        "controller",
        "aliased",
        "public",
        "external",
        "nic",
        "moving",
        "pending",
        "misplaced",
        "contended",
        "machine",
        "memory",
        "partial",
    ],
)
def test_live_observations_change_before_dispatch(lab, fault):
    lab.reader(lab.fork, "source", "reserve")
    e = lab.evidence
    sample = e.sample
    vm = lab.machines[0]
    if fault == "permit":
        lab.evidence = replace(e, placement=replace(lab.p, fences=frozenset()))
    elif fault == "proof":
        lab.evidence = None
    elif fault == "direction":
        lab.evidence = replace(e, tested_pair=e.tested_pair[::-1])
    elif fault in ("expired", "future", "shorter"):
        changes = {
            "expired": dict(observed_at=sample.observed_at - 11),
            "future": dict(observed_at=sample.observed_at + 60),
            "shorter": dict(deadline=sample.deadline - 1),
        }
        lab.evidence = replace(e, sample=replace(sample, **changes[fault]))
    elif fault == "scope":
        lab.evidence = replace(e, scope=("prj", "prod", True, "launch"))
    elif fault in ("boot", "cpu"):
        sample.hosts["worker-1"] = replace(e.tested_pair[1], **{fault + "_sha256": r._digest("changed")})
    elif fault == "controller":
        lab.nodes = replace(lab.nodes, leader=None)
    elif fault == "aliased":
        lab.nodes = replace(lab.nodes, members=lab.nodes.members + (lab.nodes.members[1],))
    elif fault == "public":
        lab.ports.append("public")
    elif fault == "external":
        lab.external = "external"
    elif fault == "nic":
        vm.shape.devices[-1] = replace(vm.shape.devices[-1], egress=True)
    elif fault == "moving":
        vm.arriving = "worker-1"
    elif fault == "pending":
        other = guest(lab, True)
        other.phase = "stopped"
        lab.machines.append(other)
    elif fault == "misplaced":
        vm.on = "worker-1"
    elif fault == "contended":
        lab.machines.append(guest(lab, True))
    elif fault == "machine":
        vm.labels["hub-op"] = "different"
    elif fault == "memory":
        sample.available_kib["worker-1"] -= 1
    elif fault == "partial":
        lab.pool = replace(lab.pool, volumes=())
    with pytest.raises((ReviewRequired, Pending)):
        lab.reader(lab.fork, "source", "create-machine")
    assert lab.reader.nodes("prj") == []


@pytest.mark.parametrize(
    "change",
    [
        dict(placement="excluded"),
        dict(health="dead"),
        dict(held="memory"),
        dict(cpus=True),
        dict(memory_given=(10 << 30) + 1),
        dict(memory_in_use=None),
        dict(at="10.0.0.4"),
        dict(has=virtax.Has(architecture="arm64", interrupt_controllers=())),
    ],
)
def test_live_worker_has_enough_resources(lab, change):
    source, target = lab.nodes.members
    lab.nodes = replace(lab.nodes, members=(replace(target, **change), source))
    with pytest.raises(ReviewRequired):
        lab.reader(lab.fork, "source", "fork")
    assert lab.reader.nodes("prj") == []


@pytest.mark.parametrize("change", [dict(zone="1"), dict(region="different"), dict(address="10.64.0.1")])
def test_reject_unisolated_host_mapping(lab, change):
    hosts = dict(lab.hosts)
    hosts["worker-0"] = replace(hosts["worker-0"], **change)
    with pytest.raises(ReviewRequired):
        r.AzureReservation(lab.client, lab.launch, lab.p, hosts, lambda: lab.evidence)


def test_expiry_while_reading_sdk_inventory(lab, monkeypatch):
    then = lab.evidence.sample.observed_at
    clock = [then]
    monkeypatch.setattr(r.time, "time", lambda: clock[0])

    def delayed_pool():
        clock[0] += 11
        return lab.pool

    lab.client.cluster.pool = delayed_pool
    with pytest.raises(ReviewRequired, match="Expired"):
        lab.reader(lab.fork, "source", "create-machine")


def test_source_and_target_storage_rechecked_independently(lab):
    lab.reader(lab.capture, "source", "capture")
    lab.pool = storage(one=5)
    with pytest.raises(ReviewRequired):
        lab.reader(lab.capture, "source", "create-point")
    lab.reader(lab.fork, "source", "reserve")
    lab.pool = storage(two=5)
    with pytest.raises(ReviewRequired):
        lab.reader(lab.fork, "source", "create-boot")


def test_private_host_probe_checks_azure_dmi_boot_and_ssh_address(tmp_path, monkeypatch):
    dmies = [str(uuid4()) for _ in r.NAMES]
    boots = [str(uuid4()) for _ in r.NAMES]
    addresses = ["10.1.2." + str(i + 1) for i in range(3)]
    layout = dict(
        devices=["eth0"] * 3,
        subjects=list(map(r._digest, dmies)),
        addresses=addresses,
        ids=[str(uuid4()) for _ in r.NAMES],
        deadline=int(time.time()) + 60,
    )
    placement = {
        f"relay{i}": dict(region="westus2", zone=str(i + 1), vm_id_sha256=layout["subjects"][i])
        for i in range(3)
    }
    (tmp_path / "relay-layout.json").write_text(json.dumps(layout))
    (tmp_path / "placement.json").write_text(json.dumps(placement))

    def probe(args, *, text, env, timeout):
        assert (
            args[0] == str(tmp_path / "bin" / "ssh") and text and timeout < 10 and set(env) == {"PATH"}
        )
        i = int(args[1][-1])
        return (
            f"10.0.0.1 123 {addresses[i]} 22\n{dmies[i].upper()}\n{boots[i]}\nMemAvailable:   7340032 kB\n"
            "vendor_id : GenuineIntel\nmodel name : Test\nflags : x y\n"
        )

    monkeypatch.setattr(r.subprocess, "check_output", probe)
    sample = r.read_hosts(tmp_path)
    assert sample.hosts["worker-0"].boot_sha256 == r._digest(boots[1])
    assert sample.available_kib["worker-1"] == 7340032
    old = dmies[2]
    dmies[2] = str(uuid4())
    with pytest.raises(ReviewRequired):
        r.read_hosts(tmp_path)
    dmies[2] = old
    addresses[1] = addresses[2]
    with pytest.raises(ReviewRequired):
        r.read_hosts(tmp_path)
