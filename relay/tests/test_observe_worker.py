"""Control reads against the pinned SDK's method signatures. No RPCs or host changes."""

import copy
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock, create_autospec

import pytest
import virtax
from virtax._sync.cluster import Cluster
from virtax._sync.disk import Disks
from virtax._sync.machine import Machines
from virtax._sync.point import Points

from scripts import observe_worker as probe

PROOF = "private-control-proof"
OWNER = {"relay-run": "run_test", "relay-op": "op_launch"}
CAPTURE = {"relay-run": "run_test", "relay-op": "op_capture"}
TARGET = [
    "--run-id",
    "run_test",
    "--owner-op-id",
    "op_launch",
    "--machine-id",
    "mch_test",
    "--disk-id",
    "dsk_test",
    "--worker-id",
    "worker-1",
]
POINT = ["--point-id", "pnt_test", "--point-op-id", "op_capture"]


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setenv("VIRTAX_API_KEY", PROOF)
    vm = NS(
        id="mch_test",
        labels={**OWNER, "private": PROOF},
        shape=NS(devices=(virtax.BlockDevice(name="boot", disk="dsk_test"),)),
        phase="running",
        wanted="running",
        on="worker-1",
        moving=None,
        arriving=None,
        called_off=None,
        waiting=None,
    )
    disk = NS(
        id="dsk_test",
        frozen=False,
        labels=OWNER.copy(),
        ready=True,
        failed=None,
        doubtful=None,
        lost=None,
    )
    point = NS(
        id="pnt_test",
        labels=CAPTURE.copy(),
        of=vm.id,
        disks=(virtax.PointDisk(name="boot", disk="dsk_frozen"),),
        ready=True,
        failed=None,
        doubtful=None,
    )
    worker = NS(
        name="worker-1",
        kind="worker",
        health="alive",
        membership="serving",
        placement="included",
        held=None,
        at=PROOF,
    )
    nodes = NS(leader="c", controls=[NS(name="c")], members=[worker])
    client = NS(
        **{
            name: create_autospec(cls, instance=True, spec_set=True)
            for name, cls in (
                ("cluster", Cluster),
                ("machine", Machines),
                ("disk", Disks),
                ("point", Points),
            )
        }
    )
    client.cluster.nodes.return_value = nodes
    client.machine.get.return_value = vm
    client.machine.list.return_value = [vm]
    client.disk.list.return_value = [disk]
    client.point.get.return_value = point
    client.point.list.return_value = [point]
    provider = NS(client=client, endpoint="cluster:fixture", _verify_topology=Mock(), close=Mock())
    constructor = Mock(return_value=provider)
    monkeypatch.setattr(probe, "NativeProvider", constructor)
    yield NS(
        vm=vm,
        disk=disk,
        worker=worker,
        nodes=nodes,
        point=point,
        client=client,
        provider=provider,
        constructor=constructor,
    )
    for name, service in vars(client).items():
        allowed = {
            "cluster": {"nodes"},
            "machine": {"get", "list"},
            "disk": {"list"},
            "point": {"get", "list"},
        }
        assert all(call[0] in allowed[name] for call in service.method_calls)
    if constructor.called:
        provider.close.assert_called_once_with()


def read(capsys, expected, args=TARGET + POINT):
    assert probe.main(args) == expected
    captured = capsys.readouterr()
    assert PROOF not in captured.out and not captured.err
    report = json.loads(captured.out)
    assert report["safe_to_drain"] is False and report["worker_loss_proven"] is False
    assert report["automatic_recovery"] == "blocked" and report["next_step"]
    return report


def test_exact_read_only_inventory(lab, capsys):
    report = read(capsys, 0)
    assert report["reason"] == "control_reports_alive"
    assert report["assessment"] == "proven_control_report" and report["matching_reads"] == 2
    assert report["evidence"]["point"] == dict(ready=True, failed=False, doubtful=False)
    lab.provider._verify_topology.assert_called_once_with("inspect", {})
    assert lab.client.machine.get.call_count == lab.client.cluster.nodes.call_count == 2
    lab.client.machine.get.assert_called_with("mch_test")
    lab.client.machine.list.assert_called_with(labels=OWNER)
    lab.client.disk.list.assert_called_with(labels=OWNER, frozen=False)
    lab.client.point.list.assert_called_with(labels=CAPTURE)
    lab.client.point.get.assert_called_with("pnt_test")


def test_dead_report_does_not_authorize_failover(lab, capsys):
    lab.worker.health = "dead"
    report = read(capsys, 1, TARGET)
    assert report["reason"] == "control_reports_dead" and report["decision"] == "manual_review"
    assert report["evidence"]["machine_phase"] == "running"
    assert report["evidence"]["point"] is None
    assert not lab.client.point.method_calls


@pytest.mark.parametrize(
    "component,field,value",
    [
        ("vm", "id", "mch_other"),
        ("vm", "labels", dict(OWNER, **{"relay-op": "op_other"})),
        ("disk", "labels", dict(OWNER, **{"relay-run": "run_other"})),
        ("disk", "frozen", True),
        ("disk", "lost", PROOF),
        ("point", "of", "mch_other"),
        ("point", "labels", OWNER),
        ("vm", "on", "worker-0"),
        ("vm", "wanted", "hibernated"),
        ("vm", "moving", "worker-0"),
        ("vm", "arriving", NS(from_="worker-0")),
        ("vm", "called_off", NS(why=PROOF)),
        ("nodes", "leader", None),
        ("nodes", "members", []),
        ("worker", "health", "unspecified"),
    ],
)
def test_ambiguous_identity_or_transition_is_inconclusive(lab, capsys, component, field, value):
    setattr(getattr(lab, component), field, value)
    report = read(capsys, 2)
    assert report["assessment"] == "inconclusive" and "evidence" not in report


def test_duplicate_matching_allocation_blocks_before_health_read(lab, capsys):
    lab.client.machine.list.return_value.append(NS(id="mch_other", labels=OWNER))
    assert read(capsys, 2)["reason"] == "ambiguous_inventory"
    lab.client.cluster.nodes.assert_not_called()


def test_membership_change_between_observations(lab, capsys):
    changed = copy.deepcopy(lab.nodes)
    changed.members[0].health = "dead"
    lab.client.cluster.nodes.side_effect = [lab.nodes, changed]
    assert read(capsys, 2)["reason"] == "observations_changed"


def test_stale_point_listing_is_inconclusive(lab, capsys):
    observed = copy.deepcopy(lab.point)
    observed.ready = False
    lab.client.point.list.return_value = [observed]
    assert read(capsys, 2)["reason"] == "point_changed_during_read"


def test_reject_other_sdk_before_dial(lab, monkeypatch, capsys):
    monkeypatch.setattr(virtax, "__version__", "0.1.24")
    assert read(capsys, 2)["reason"] == "unsupported_sdk"
    lab.constructor.assert_not_called()


@pytest.mark.parametrize("field,value", [("failed", PROOF), ("doubtful", PROOF), ("ready", False)])
def test_unconfirmed_point_blocks(lab, capsys, field, value):
    setattr(lab.point, field, value)
    assert read(capsys, 1)["reason"] == "point_unconfirmed"


def test_worker_restriction_is_independent_of_health(lab, capsys):
    lab.worker.held = PROOF
    assert read(capsys, 1)["reason"] == "worker_restricted"


@pytest.mark.parametrize(
    "error",
    [
        virtax.Missing(virtax.NoSuchMachine("mch_test"), PROOF),
        virtax.Unavailable(virtax.ConnectionLost(), PROOF),
        TimeoutError(PROOF),
    ],
)
def test_control_failure_is_not_worker_death_or_a_proof_leak(lab, capsys, error):
    lab.client.machine.get.side_effect = error
    assert read(capsys, 2)["assessment"] == "inconclusive"


def test_incomplete_point_or_private_input_never_dials(lab, capsys):
    for args in (TARGET + POINT[:2], TARGET[:-1] + [PROOF], TARGET + ["--proof", PROOF]):
        with pytest.raises(SystemExit) as error:
            probe.main(args)
        assert error.value.code == 2 and PROOF not in capsys.readouterr().err
    lab.constructor.assert_not_called()
