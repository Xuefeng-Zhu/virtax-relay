"""Offline admission checks for a new protected source and its private observer."""

import time
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest
import virtax

from scripts.hub_virtax_protected import Protected
from scripts.hub_virtax_rolling import plan
from scripts.hub_virtax_trial import Trial
from server.hub_virtax import HubVirtax, Placement
from server.provider import ReviewRequired
from tests.test_hub_virtax import Inventory, machine


@pytest.fixture
def lab():
    # Keep the real session, network, device and intent checks. No SSH placement reader.
    c = Obj(machine=Inventory(), network=Inventory(), port=Obj(list=Mock(return_value=[])))
    c.machine.list = lambda network=None: Inventory.list(c.machine, {}, network)
    t = Trial.__new__(Trial)
    t.client, t.verify, t.trial = c, Mock(), "docker-fixture"
    t.source_id, t.generation, t.lease = "retained-source", 2, "current"
    t.layout = dict(subjects=["control", "host-a", "host-b"], deadline=int(time.time()) + 600)
    state = dict(
        trial=t.trial,
        subjects=t.layout["subjects"].copy(),
        batch="fresh",
        owner="op_current",
        lan=dict(source="10.110.2.2", peer="10.110.2.3"),
        resources=[
            dict(kind=kind, part=part, id="new-" + part, removed=False)
            for kind, parts in [
                ("network", ["private"]),
                ("machine", ["source", "peer"]),
                ("disk", ["system", "postgres", "redis", "python"]),
            ]
            for part in parts
        ],
    )
    lab = Protected(t, state, Mock())
    lab.source_id = "new-source"
    lab.observer = Obj(peer_id="new-peer", **state["lan"])
    lab.net = deepcopy(c.network.add(id="new-private", labels=lab.labels("private"), extern=None))
    for role, disks in [
        ("source", {"boot": "system", "postgres": "postgres", "redis": "redis"}),
        ("peer", {"boot": "python"}),
    ]:
        devices = [virtax.BlockDevice(name=k, disk="new-" + v) for k, v in disks.items()]
        vm = c.machine.add(
            **machine("new-" + role, lab.labels(role), "worker-1", [*devices, lab.nic(role)]),
            inside=None,
        )
        if role == "peer":
            vm.shape.kind = "oci"
    return lab


def test_split_moves_only_the_observer_and_rechecks_placement(lab):
    split = Protected(lab.t, lab.state, Mock(), split=True)
    split.source_id, split.observer, split.net = lab.source_id, lab.observer, lab.net
    assert split.peer_node == "worker-0" and split.peer_host == "host-a"
    intent = split.intent("sample")
    peer = split.c.machine.get("new-peer")
    with pytest.raises(ReviewRequired, match="Host or NIC drift"):
        split(intent, "inspect")
    peer.on = "worker-0"
    assert split(intent, "capture").source_host == "host-b"
    peer.on = "worker-1"
    with pytest.raises(ReviewRequired, match="Host or NIC drift"):
        split(intent, "create-point")


def test_split_requires_different_physical_hosts(lab):
    lab.layout["subjects"][1] = "host-b"
    with pytest.raises(ReviewRequired, match="Shared worker host"):
        Protected(lab.t, lab.state, Mock(), split=True)


@pytest.mark.parametrize("mode", ["solo", "triple"])
def test_resized_writer_requires_an_independent_observer(lab, mode):
    with pytest.raises(ReviewRequired, match="separate observer"):
        Protected(lab.t, lab.state, Mock(), **{mode: True})


def test_conflicting_writer_sizes_are_rejected(lab):
    with pytest.raises(ReviewRequired, match="Conflicting"):
        Protected(lab.t, lab.state, Mock(), split=True, solo=True, triple=True)


def test_writer_shapes_and_observer_placements_have_distinct_specs(lab):
    manifests = []
    for split, cpus in [(False, 2), (True, 2), (True, 1), (True, 3)]:
        trial = Protected(lab.t, lab.state, Mock(), split=split, solo=cpus == 1, triple=cpus == 3)
        result = plan(trial, "base", "baseline", 60, 5, 0, {"used": 0}, source_worker="worker-1")
        assert result["spec"]["placement"] == dict(
            writer_cpus=cpus,
            writer_bytes=2 << 30,
            peer_worker="worker-0" if split else "worker-1",
            peer_host="host-a" if split else "host-b",
        )
        manifests.append(result["spec_digest"])
    assert len(set(manifests)) == 4


@pytest.mark.parametrize("mode,cpus", [("solo", 1), ("triple", 3)])
@pytest.mark.parametrize("field,changed", [("cpus", 2), ("memory", 1 << 30)])
def test_resized_writer_requires_exact_shape_at_dispatch(lab, mode, cpus, field, changed):
    trial = Protected(lab.t, lab.state, Mock(), split=True, **{mode: True})
    trial.source_id, trial.observer, trial.net = lab.source_id, lab.observer, lab.net
    trial.c.machine.get("new-peer").on = "worker-0"
    shape = trial.c.machine.get("new-source").shape
    shape.cpus = cpus
    intent = trial.intent(mode)
    assert trial(intent, "inspect").source_host == "host-b"
    setattr(shape, field, changed)
    with pytest.raises(ReviewRequired, match="shape"):
        trial(intent, "create-point")


@pytest.mark.parametrize("triple,mode", [(False, "triple"), (True, "split"), (True, "solo")])
def test_mislabeled_profile_is_rejected_before_allocation(lab, triple, mode):
    trial = Protected(lab.t, lab.state, Mock(), split=True, triple=triple)
    trial.bind = Mock()
    with pytest.raises(ReviewRequired, match="Unexpected trial profile"):
        trial.measure(None, mode)
    trial.bind.assert_not_called()


def test_only_fresh_source_can_be_measured(lab):
    intent = lab.intent("sample")
    assert intent.source_id == "new-source" and lab.t.source_id == "retained-source"
    for action in ("start", "inspect", "capture", "create-point", "retire", "remove-point"):
        assert lab(intent, action) == Placement(
            "measure-fresh",
            "new-source",
            "worker-1",
            "host-b",
            lab.layout["deadline"],
            nics=frozenset({"lan"}),
        )
    assert lab.t.verify.call_count == 6


@pytest.mark.parametrize("action", ["create-machine", "fork", "remove-machine", "detach-sync"])
def test_no_clone_or_guest_mutation_authority(lab, action):
    with pytest.raises(ReviewRequired, match="Outside measurement reservation"):
        lab(lab.intent("sample"), action)


@pytest.mark.parametrize(
    "change",
    [
        dict(actor_id="other"),
        dict(generation=1),
        dict(lease="expired"),
        dict(source_id="retained-source"),
    ],
)
def test_outdated_or_foreign_intent(lab, change):
    with pytest.raises(ReviewRequired, match="Outside measurement reservation"):
        lab(replace(lab.intent("sample"), **change), "create-point")


def test_expired_reservation_is_rechecked(lab):
    intent = lab.intent("sample")
    lab(intent, "inspect")
    lab.layout["deadline"] = 0
    with pytest.raises(ReviewRequired, match="Outside measurement reservation"):
        lab(intent, "capture")


@pytest.mark.parametrize("role", ["source", "peer"])
@pytest.mark.parametrize(
    "field,value",
    [("on", "worker-0"), ("labels", {"relay-hub": "old"}), ("id", "retained-guest")],
)
def test_wrong_machine_identity_or_host(lab, role, field, value):
    setattr(lab.c.machine.get("new-" + role), field, value)
    with pytest.raises(ReviewRequired):
        lab(lab.intent("sample"), "capture")


@pytest.mark.parametrize("role", ["source", "peer"])
@pytest.mark.parametrize(
    "change",
    [dict(network="old-private"), dict(address="10.110.9.2"), dict(egress=True), dict(name="wan")],
)
def test_changed_private_nic(lab, role, change):
    devices = lab.c.machine.get("new-" + role).shape.devices
    devices[-1] = replace(devices[-1], **change)
    with pytest.raises(ReviewRequired, match="Network drift|Host or NIC drift"):
        lab(lab.intent("sample"), "create-point")


@pytest.mark.parametrize("role,index", [("source", 0), ("source", 1), ("source", 2), ("peer", 0)])
def test_disk_from_old_fixture_is_not_admitted(lab, role, index):
    devices = lab.c.machine.get("new-" + role).shape.devices
    devices[index] = replace(devices[index], disk="retained-disk")
    with pytest.raises(ReviewRequired, match="disk"):
        lab(lab.intent("sample"), "inspect")


@pytest.mark.parametrize(
    "field,value", [("peer_id", "old-peer"), ("source", "10.110.4.2"), ("peer", "10.110.4.3")]
)
def test_observer_must_still_match_receipts(lab, field, value):
    setattr(lab.observer, field, value)
    with pytest.raises(ReviewRequired, match="Observer binding drift"):
        lab(lab.intent("sample"), "inspect")


@pytest.mark.parametrize("field", ["labels", "extern", "port", "subjects"])
def test_stale_or_exposed_network_reservation(lab, field):
    if field == "port":
        lab.c.port.list.return_value = ["published"]
    elif field == "subjects":
        lab.state["subjects"][2] = "retained-host"
    else:
        setattr(lab.c.network.get(lab.net.id), field, "unexpected")
    with pytest.raises(ReviewRequired):
        lab(lab.intent("sample"), "inspect")


@pytest.mark.parametrize("index", range(4))
def test_stale_runtime_binding_prevents_write(lab, index):
    binding = ["measure-fresh", "new-source", "worker-1", "host-b"]
    binding[index] = "retained"
    adapter = HubVirtax(
        lab.c, state={"binding": binding.copy()}, guard=lab, journal=Mock(), guest=Mock()
    )
    dispatch = Mock()
    with pytest.raises(ReviewRequired, match="Source reservation changed"):
        adapter._write(lab.intent("sample"), "create-point", dispatch)
    dispatch.assert_not_called()
    assert adapter.state["binding"] == binding
