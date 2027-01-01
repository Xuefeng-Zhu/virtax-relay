"""Offline restart checks using the SDK device and arrival types."""

import hashlib
import json
import time
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as Obj
from uuid import uuid4

import pytest
import virtax

from scripts import hub_virtax_wake as wake
from scripts.hub_virtax_boot import Builder
from scripts.hub_virtax_trial import Trial
from tests.test_hub_virtax import Inventory, disk


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    layout = dict(
        fixture="docker",
        ids=[str(uuid4()) for _ in range(3)],
        devices=["eth0"] * 3,
        addresses=[f"10.0.0.{n}" for n in (1, 2, 3)],
        subjects=[str(n) * 64 for n in (1, 2, 3)],
        deadline=int(time.time()) + 1200,
    )
    Path("relay-layout.json").write_text(json.dumps(layout))
    Path("placement.json").write_text("{}")
    Path("transferred.json").write_text("{}")
    Path("fixture").mkdir()
    Path("fixture/peer.py").write_text("pass")
    lan = dict(source="10.110.1.2", peer="10.110.1.3")
    Path("lan.json").write_text(json.dumps(lan))
    workers = [
        Obj(
            name=f"worker-{n}",
            at=layout["addresses"][n + 1],
            kind="worker",
            health="alive",
            membership="serving",
            placement="included",
            held=None,
        )
        for n in (0, 1)
    ]
    calls = []
    ports = []
    ops = Obj(fault=None)

    def place(new):
        def change(node):
            assert node == "worker-1"
            calls.append(new)
            workers[1].placement = new
            if ops.fault == new:
                raise TimeoutError

        return change

    def start(ident, *, wait):
        assert wait and workers[1].placement == "excluded"
        calls.append(ident)
        vm = c.machine.get(ident)
        assert wake.stopped(vm)
        vm.phase = vm.wanted = "running"
        vm.on = "worker-0" if ops.fault != "misplaced" else "worker-1"
        if ops.fault == "after-peer":
            raise TimeoutError
        if ops.fault == "changed":
            ports.append("published")
        return virtax.Arrived(machine=vm)

    c = Obj(
        disk=Inventory(),
        point=Inventory(),
        network=Inventory(),
        port=Obj(list=lambda **kw: ports),
        machine=Inventory(),
        cluster=Obj(
            nodes=lambda: Obj(
                members=workers, controls=[Obj(name="ctl-0", at=layout["addresses"][0])], leader="ctl-0"
            ),
            exclude=place("excluded"),
            include=place("included"),
        ),
    )
    c.machine.start = start
    c.point.list = lambda: Inventory.list(c.point, {})
    c.machine.list = lambda network=None: Inventory.list(c.machine, {}, network)
    t = Trial.__new__(Trial)  # never invoke the SSH placement reader in offline tests
    Builder.__init__(t, c, layout)
    t.source_id, t.placement, t.lease, t.generation, t.reject = "source", {}, "lab", 1, None
    t.attested_sha = hashlib.sha256(b"{}").hexdigest()
    net = c.network.add(id="net", labels=t.labels("synthetic"), range="10.110.1.0/24", extern=None)
    Path("synthetic.id").write_text(net.id)
    disks = {"boot": "system", "postgres": "postgres", "redis": "redis"}
    for name in (*disks.values(), "peer-python"):
        c.disk.add(**disk(name, t.labels(name)))
        Path(f"{name}.id").write_text(name)

    def machine(role, ident, boot, address, extras=()):
        Path(f"{role}.id").write_text(ident)
        peer = role == "peer"
        nic = virtax.NetDevice(name="lan", network="net", address=address, egress=False)
        inside = Obj(command=("/usr/local/bin/python",), args=("-c", "pass"), when_it_ends="stop")
        vm = c.machine.add(
            id=ident,
            labels=t.labels(role),
            wanted="stopped",
            phase="stopped",
            on=None,
            inside=inside if peer else None,
            called_off=None,
            moving=None,
            arriving=None,
            from_=None,
            shape=Obj(
                kind="oci" if peer else "efi",
                cpus=2,
                memory=(512 << 20) if peer else (2 << 30),
                devices=[virtax.BlockDevice(name="boot", disk=boot), *extras, nic],
            ),
        )
        return vm

    peer = machine("peer", "peer", "peer-python", lan["peer"])
    extra = [virtax.BlockDevice(name=name, disk=name) for name in ("postgres", "redis")]
    source = machine("northwind-source", "source", "system", lan["source"], extra)
    Path("helper.id").write_text("helper")
    helper = c.machine.add(
        id="helper",
        labels=t.labels("helper"),
        phase="stopped",
        wanted="stopped",
        on=None,
        shape=Obj(devices=[]),
    )
    journals = []
    for n in (1, 2):
        labels = t.labels("point")
        frozen = {k: c.disk.add(**disk(f"{k}-{n}", frozen=True)).id for k in disks}
        point = c.point.add(
            id=f"p{n}",
            labels=labels,
            of=t.source_id,
            made=datetime.now(timezone.utc) - timedelta(hours=3 - n),
            ready=True,
            failed=None,
            doubtful=None,
            disks=[Obj(name=k, disk=v) for k, v in frozen.items()],
        )
        row = dict(
            point_id=point.id,
            machine_id=t.source_id,
            resources={"point": {"labels": labels}},
            status="ready",
            generation=1,
            host_id=layout["subjects"][1],
            disks=dict(disks),
            frozen=frozen,
        )
        journals.append(
            dict(
                binding=[t.trial, t.source_id, "worker-0", layout["subjects"][1]],
                points={point.id: row},
                environments={},
            )
        )
    journals[0]["stops"] = {"source": "northwind-source", "peer": "peer"}
    return Obj(
        trial=t,
        c=c,
        workers=workers,
        calls=calls,
        ops=ops,
        ports=ports,
        source=source,
        peer=peer,
        helper=helper,
        journals=journals,
        net=net,
    )


def invoke(lab):
    with wake.locked(wake.JOURNAL) as (state, commit):
        wake.wake(lab.trial, *lab.journals, state, commit)
    return json.loads((wake.JOURNAL / "ledger.json").read_text())


def next_window(lab, monkeypatch):
    prior = lab.trial.layout["deadline"]
    monkeypatch.setattr(wake.time, "time", lambda: prior + 1)
    lab.trial.layout["deadline"] = prior + 1800
    Path("relay-layout.json").write_text(json.dumps(lab.trial.layout))
    for vm in (lab.peer, lab.source):
        vm.phase = vm.wanted = "stopped"
        vm.on = None


def test_completed_legacy_restart_preserved_across_nonoverlapping_windows(lab, monkeypatch):
    invoke(lab)
    receipts = {wake.JOURNAL / "ledger.json": (wake.JOURNAL / "ledger.json").read_bytes()}
    for _ in range(2):
        for change in (0, -10, 10):
            lab.trial.layout["deadline"] += change
            with pytest.raises(RuntimeError):
                wake.wake_journal(lab.trial, lab.journals[0])
            lab.trial.layout["deadline"] -= change
        next_window(lab, monkeypatch)
        directory = wake.wake_journal(lab.trial, lab.journals[0])
        assert directory == wake.JOURNAL / str(lab.trial.layout["deadline"])
        with wake.locked(directory) as (state, commit):
            wake.wake(lab.trial, *lab.journals, state, commit)
        assert all(path.read_bytes() == data for path, data in receipts.items())
        receipts[directory / "ledger.json"] = (directory / "ledger.json").read_bytes()
    assert lab.calls == ["excluded", "peer", "source", "included"] * 3


def test_new_deadline_does_not_hide_interrupted_wake(lab, monkeypatch):
    lab.ops.fault = "after-peer"
    with pytest.raises(TimeoutError):
        invoke(lab)
    next_window(lab, monkeypatch)
    with pytest.raises(RuntimeError):
        wake.wake_journal(lab.trial, lab.journals[0])
    assert lab.calls == ["excluded", "peer", "included"]


@pytest.mark.parametrize("fault", [None, "included"])
def test_start_pair_once_then_reinstate_placement(lab, fault):
    lab.ops.fault = fault
    before = deepcopy(lab.journals)
    wake.inspect(lab.trial, *lab.journals)
    assert not lab.calls
    receipt = invoke(lab)
    assert receipt["state"]["placement"] == "included"
    assert receipt["events"][-1]["event"] == "verified"
    assert receipt["state"]["running"] == ["peer", "northwind-source"]
    assert lab.journals == before
    with pytest.raises(RuntimeError):
        invoke(lab)
    assert lab.calls == ["excluded", "peer", "source", "included"]


@pytest.mark.parametrize("fault", ["excluded", "after-peer", "misplaced", "changed"])
def test_ambiguous_start_blocks_source_and_replay(lab, fault):
    lab.ops.fault = fault
    with pytest.raises((TimeoutError, RuntimeError)):
        invoke(lab)
    assert lab.workers[1].placement == "included"
    with pytest.raises(RuntimeError):
        invoke(lab)
    assert lab.calls == (
        ["excluded", "included"] if fault == "excluded" else ["excluded", "peer", "included"]
    )


@pytest.mark.parametrize(
    "fault",
    [
        "wrong-worker",
        "helper-running",
        "peer-start-requested",
        "public-port",
        "private-link",
        "egress",
        "swapped-disks",
        "changed-peer",
        "frozen",
        "generation",
        "missing-stop",
        "held",
        "lost-cut",
        "wrong-device",
        "placement",
        "stale-lease",
    ],
)
def test_refuse_before_any_mutation(lab, fault):
    if fault == "wrong-worker":
        lab.workers[1].at = "10.0.0.9"
    elif fault == "helper-running":
        lab.helper.phase = "running"
    elif fault == "peer-start-requested":
        lab.peer.wanted = "running"
    elif fault == "public-port":
        lab.ports.append("unexpected")
    elif fault == "private-link":
        lab.net.extern = "external"
    elif fault == "egress":
        lab.peer.shape.devices[-1] = replace(lab.peer.shape.devices[-1], egress=True)
    elif fault == "swapped-disks":
        lab.source.shape.devices[0] = virtax.BlockDevice(name="boot", disk="peer-python")
    elif fault == "changed-peer":
        lab.peer.inside.args = ("-c", "modified")
    elif fault == "frozen":
        lab.c.disk.get("postgres").frozen = True
    elif fault == "generation":
        lab.journals[0]["points"]["p1"]["generation"] = 2
    elif fault == "missing-stop":
        del lab.journals[0]["stops"]["source"]
    elif fault == "held":
        lab.workers[0].held = "maintenance"
    elif fault == "lost-cut":
        lab.c.disk.get("boot-2").lost = True
    elif fault == "wrong-device":
        Path("system.id").write_text("not-the-system")
    elif fault == "placement":
        Path("placement.json").write_text('{"changed": true}')
    else:
        lab.trial.layout["deadline"] = int(time.time()) + 10
        Path("relay-layout.json").write_text(json.dumps(lab.trial.layout))
    with pytest.raises((ValueError, RuntimeError, KeyError)):
        invoke(lab)
    assert not lab.calls
