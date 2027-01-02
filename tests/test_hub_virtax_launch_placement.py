"""From an approved launch through the actual placement callbacks to a held reply.

The PostgreSQL ledger is real. The Azure permit, cluster inventory, guest replies
and tiny image are controlled. SDK encoding stops at the test transport.
"""

from dataclasses import replace
from time import time
from types import SimpleNamespace

import pytest
import virtax
from test_hub_capture_health import window
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_launch import invoke as invoke
from test_hub_release_lab import batch, fixture_console, tools
from test_hub_virtax_allocate import base as base
from test_hub_virtax_base_upload import DATA, EVENTS, MID
from test_hub_virtax_base_upload import stage as stage
from test_hub_virtax_launch import VM, WRITES, assert_held
from test_hub_virtax_launch import trial as trial
from test_hub_virtax_reservation import _member
from test_hub_virtax_reservation import lab as lab
from test_hub_workspace_points import Inventory
from virtax._sync.port import Ports

from scripts import hub_virtax_managed
from scripts.hub_capture_health import SnapshotHealth
from scripts.hub_virtax_reservation import AzureReservation
from server.hub import monitor
from server.hub.identity import grant
from server.hub.lifecycle import enable
from server.hub.worker import Worker
from server.hub_virtax import devices


def _placed(vm):
    shape = virtax.Shape(
        kind=vm.shape.kind,
        memory=vm.shape.memory,
        cpus=vm.shape.cpus,
        devices=tuple(vm.shape.devices),
        most=None,
    )
    return _member(virtax.Placed, **(vars(vm) | {"shape": shape}))


@pytest.fixture
def installed(trial, lab):
    """Add cluster-wide reads and a stopped historical machine to the upload fixture."""
    c, op = trial.client, trial.op
    trial.source.wanted = trial.source.phase = "stopped"
    trial.source.on = None
    listing = c.machine.list
    c.machine.list = lambda **kw: listing(**kw) if kw else [_placed(m) for m in c.machine.items.values()]
    c.port = Ports(SimpleNamespace(unary=lambda method, request: SimpleNamespace(ports=lab.ports)))
    c.cluster.nodes = lab.client.cluster.nodes
    c.cluster.node = lambda name: next(m for m in c.cluster.nodes().members if m.name == name)
    c.cluster.pool = lab.client.cluster.pool
    p = replace(lab.p, trial_id=trial.placement.trial_id)
    scope = op["project_id"], op["environment_id"], op["generation"], op["id"]
    lab.evidence = replace(lab.evidence, scope=scope, placement=p)
    trail = []

    def proof():
        trail.append(
            (
                len(trial.history),
                tuple((vm.shape.kind, vm.phase) for vm in c.machine.list() if vm.id in {MID, VM}),
            )
        )
        return replace(lab.evidence, sample=replace(lab.evidence.sample, observed_at=int(time())))

    def attach(launcher):
        reader = AzureReservation(c, op, p, lab.hosts, proof)
        launcher.platform.placement = reader
        return reader

    attach(trial.launcher)
    return attach, trail


def _points(trial):
    """Switch this same inventory from EFI installation to the SDK Point fixture."""
    c = trial.client
    sdk = Inventory()
    network = sdk.client.network.create
    sdk.client, sdk.guests = c, trial.guests

    def capture(source, labels):
        assert source == VM
        cut = sdk.capture(source, labels)
        disks, _ = devices(c.machine.get(source).shape)
        for d in cut.disks:
            c.disk.get(d.disk).size = c.disk.get(disks[d.name]).size
        return cut

    def copy(source, labels):
        disk = sdk.copy(source, labels)
        disk.size = c.disk.get(source).size
        return disk

    c.machine.capture, c.disk.copy = capture, copy
    c.network.create, c.machine.create = network, sdk.create
    return sdk


def _capture(hub, release, owner, allocation):
    pid = hub.pid
    scope = dict(
        project_id=pid,
        environment_id=hub.eid,
        generation=1,
        revision_id=release.rid,
        **{k: allocation[k] for k in ("host", "worker", "vm")},
    )
    observation = dict(window(), scope=scope, observed_at=int(time()), segment_available=False)
    reader = SnapshotHealth(
        hub.database,
        hub.owner,
        release.platform,
        lambda _: observation,
        reserve_bytes=1 << 30,
        capture_bound_bytes=3 << 30,
    )
    vetoed = reader(pid)
    assert vetoed["available_bytes"] == 16 << 30 and vetoed["reserve_bytes"] == 10 << 30
    with hub.database.connect() as db, db.transaction():
        decision = monitor.captures(db, owner, health=vetoed)
        assert decision["capture"] is None and decision["pause_reason"] == "no_segment"
    observation.update(segment_available=True, observed_at=int(time()))
    health = reader(pid)
    with hub.database.connect() as db, db.transaction():
        return monitor.captures(db, owner, health=health)["operation_id"]


def test_launch_restore_and_worker_restart_on_the_reserved_pair(hub, trial, lab, installed, monkeypatch):
    attach, trail = installed
    trial.lost = True
    oid = trial.op["id"]
    assert trial.worker.tick(oid)["status"] == "held"
    assert_held(hub, trial, WRITES)
    assert trial.contents == DATA
    assert {step for step, _ in trail} == set(range(len(WRITES) + 1))
    assert {vms for _, vms in trail} == {
        (),
        (("oci", "running"),),
        (("oci", "stopped"),),
        (("efi", "running"),),
    }
    assert trial.requests[2].on == trial.requests[-1].on == lab.p.source_worker
    restart = trial.restart()
    reader = attach(restart)
    receipt = Worker(hub.database, "restart", {"deploy": restart}).reconcile(hub.pid, oid)
    assert receipt["allocation"]["host"] == lab.p.source_host
    assert receipt["allocation"]["vm"] == VM
    with hub.database.connect() as db, db.transaction():
        owner = grant(db, hub.owner, hub.pid, "owner")
        enable(db, owner, "investigation", True, "private lab")
    release = restart.open()
    assert release.observe() is None
    sdk = _points(trial)
    monkeypatch.setattr(
        hub_virtax_managed,
        "console",
        fixture_console(release, lambda _: batch(release, [1105, 1106, 1107])),
    )
    iid = release.observe()
    assert iid
    worker = Worker(hub.database, "incident", release.drivers())
    capture = _capture(hub, release, owner, receipt["allocation"])
    assert worker.tick(capture)["status"] == "completed"
    nodes = reader.nodes(hub.pid)
    assert len(nodes) == 1 and nodes[0]["id"] == lab.p.target_worker
    with hub.database.connect() as db, db.transaction():
        fork = monitor.respond(db, owner, iid, nodes=nodes)["investigate"]
    apply = release.apply

    def lost(op, guard):
        apply(op, guard)
        raise TimeoutError

    monkeypatch.setattr(release, "apply", lost)
    assert worker.tick(fork)["status"] == "held"
    assert reader.nodes(hub.pid) == []
    replacement = trial.restart()
    attach(replacement)
    inspector = Worker(hub.database, "inspect", replacement.open().drivers())
    result = inspector.reconcile(hub.pid, fork)
    tools(hub, iid, dict(status="completed", receipt=result))
    assert len(sdk.cuts) == len(sdk.requests) == 1
    assert sdk.requests[0].on == lab.p.target_worker
    assert len(trial.requests) == 7 and trial.history == WRITES


def test_changed_cpu_direction_stops_the_next_upload_block(hub, trial, lab, installed):
    hook = trial.hook

    def drift(event):
        hook(event)
        if event == "write-0":
            lab.evidence = replace(lab.evidence, tested_pair=lab.evidence.tested_pair[::-1])

    trial.hook = drift
    assert trial.worker.tick(trial.op["id"])["status"] == "held"
    assert_held(hub, trial, EVENTS[: EVENTS.index("write-0") + 1])
    assert VM not in trial.client.machine.items and not trial.calls
