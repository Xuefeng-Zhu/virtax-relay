"""Offline adapter tests use the installed 0.1.25 request encoder and an in-memory inventory."""

import copy
import hashlib
import json
import time
from dataclasses import replace
from types import SimpleNamespace as Obj
from uuid import uuid4

import pytest
import virtax
from virtax._sync.machine import Machines

from scripts import hub_virtax as cli
from scripts import hub_virtax_guest as guest
from server import native
from server.hub_virtax import DISKS, FENCES, HubVirtax, Intent, Placement
from server.provider import Pending, ReviewRequired


class Inventory:
    def __init__(self):
        self.items = {}

    def add(self, **attrs):
        item = Obj(**attrs)
        self.items[item.id] = item
        return item

    def get(self, key):
        return self.items[key]

    def list(self, labels=None, network=None):
        if network is not None:
            return [
                m
                for m in self.items.values()
                if any(getattr(d, "network", None) == network for d in m.shape.devices)
            ]
        return [v for v in self.items.values() if v.labels.items() >= labels.items()]

    def remove(self, key):
        return self.items.pop(key).id


def disk(name, labels=None, frozen=False):
    return dict(
        id=name,
        frozen=frozen,
        ready=True,
        failed=None,
        doubtful=None,
        lost=None,
        size=1024,
        labels=labels or {},
    )


def machine(key, labels, on, devices):
    return dict(
        id=key,
        labels=labels,
        on=on,
        phase="running",
        wanted="running",
        moving=None,
        called_off=None,
        arriving=None,
        shape=Obj(kind="efi", cpus=2, memory=2 << 30, devices=devices),
        needs=virtax.Needs(architecture="x86-64", interrupt_controller=None),
    )


def intent(env="source"):
    return Intent("op_" + uuid4().hex, env, 1, "actor", "ephemeral-lease", "src")


class Lab:
    def __init__(self):
        self.expires = int(time.time()) + 600
        self.placement = Placement(
            "lab",
            "src",
            "primary",
            "host-one",
            self.expires,
            "dev",
            "host-two",
            2,
            frozenset(FENCES),
            frozenset({"old", "management"}),
        )
        self.client = Obj(
            cluster=Obj(
                node=lambda name: Obj(
                    name=name,
                    kind="worker",
                    health="alive",
                    membership="serving",
                    placement="included",
                    held=None,
                    has=virtax.Has(architecture="x86-64", interrupt_controllers=()),
                )
            ),
            machine=Inventory(),
            point=Inventory(),
            disk=Inventory(),
            network=Inventory(),
            port=Obj(list=lambda machine: []),
        )
        self.client.network.create = lambda labels: self.client.network.add(
            id="net-" + uuid4().hex, extern=None, labels=labels
        )
        self.client.disk.copy = self.copy
        self.client.machine.capture = self.capture
        self.client.machine.create = self.create
        self.client.machine.stop = self.stop
        self.client.point.remove = self.remove_point
        devices = []
        for name in sorted(DISKS):
            self.client.disk.add(**disk("disk-" + name))
            devices.append(virtax.BlockDevice(name=name, disk="disk-" + name))
        devices.extend(
            virtax.NetDevice(name=n, network="source-net", egress=True) for n in self.placement.nics
        )
        labels = {"relay-hub": "lab", "hub-role": "northwind-source"}
        self.source = self.client.machine.add(**machine("src", labels, "primary", devices))
        self.guests = {"src": dict(orders=[1105], value="base", sync=True, memory="resident")}
        self.events, self.guards, self.requests = [], [], []
        self.api = HubVirtax(
            self.client, state={}, guard=self.guard, journal=self.journal, guest=self.guest
        )

    def guard(self, op, action):
        assert op.lease == "ephemeral-lease"
        self.guards.append((op.operation_id, action))
        return self.placement

    def journal(self, op, event, state):
        # JSON round trip also catches non-serializable SDK objects and accidental lease persistence.
        data = json.dumps(state)
        assert op.lease not in data
        self.events.append((op.operation_id, event, json.loads(data)))

    def copy(self, source, labels):
        assert self.client.disk.get(source).frozen
        assert source == "frozen-" + labels["hub-role"]
        return self.client.disk.add(**disk("copy-" + uuid4().hex, labels))

    def capture(self, source, labels):
        assert source == self.source.id and self.source.phase == "running"
        frozen = []
        for name in ("redis", "boot", "postgres"):
            item = self.client.disk.add(**disk("frozen-" + name, frozen=True))
            frozen.append(Obj(name=name, disk=item.id))
        return self.client.point.add(
            id="point",
            of=source,
            labels=labels,
            failed=None,
            doubtful=None,
            ready=True,
            made=Obj(isoformat=lambda: "2027-01-01T00:00:00Z"),
            disks=frozen,
            shape=copy.deepcopy(self.source.shape),
            needs=self.source.needs,
        )

    def remove_point(self, key):
        for item in self.client.point.get(key).disks:
            self.client.disk.remove(item.disk)
        return self.client.point.items.pop(key).id

    def create(self, start, *, on, devices, labels, **options):
        # Use the real SDK down to its transport boundary. No network or SDK client is opened.
        class Sent(Exception):
            pass

        def intercept(method, request):
            self.requests.append(request)
            raise Sent

        with pytest.raises(Sent):
            Machines(Obj(unary=intercept)).create(
                start, on=on, devices=devices, labels=labels, **options
            )
        mid = "clone-" + uuid4().hex
        boot = virtax.BlockDevice(name="boot", disk=start.disk)
        self.guests[mid] = dict(
            orders=[1105],
            value="base",
            sync=True,
            memory="cold" if isinstance(start, virtax.FromEfi) else "resident",
        )
        return self.client.machine.add(**machine(mid, labels, on, [boot, *devices]))

    def stop(self, key, force):
        assert force and key != "src"
        target = self.client.machine.get(key)
        target.phase = target.wanted = "stopped"
        target.on = None

    def guest(self, key, action, arg):
        data = self.guests[key]
        if action == "read":
            return dict(
                markers={name: hashlib.sha256(name.encode()).hexdigest() for name in DISKS},
                memory=hashlib.sha256((arg + data["memory"]).encode()).hexdigest(),
                cache="pending",
                backlog=list(data["orders"]),
                orders=list(data["orders"]),
                value=data["value"],
                sync=data["sync"],
            )
        if action == "seed":
            assert key == "src"
        elif action == "advance":
            assert key == "src"
            data["orders"].append(1106)
        elif action == "detach":
            assert key != "src"
            data["sync"] = False
        elif action == "write":
            assert not data["sync"]
            data["value"] = arg
        else:
            raise AssertionError
        return {"ok": True}

    def prepare(self):
        row = self.api.capture(intent())
        self.api.prepare(intent(), advance=True)
        return row

    def fork(self, key):
        return self.api.fork(intent(key), "point", self.expires)


def test_efi_drill_wire_and_end_inventory():
    lab = Lab()
    permit = type(
        "Permit", (), {"intent": staticmethod(intent), "__call__": lambda _, *args: lab.guard(*args)}
    )
    result = cli.run(lab.api, permit(), "exercise")
    assert result["independent_side_effect_review"] == "unverified"
    cold, a, b = lab.requests
    assert cold.start.efi.HasField("architecture") and cold.start.efi.disk
    for req in (a, b):
        assert req.on == "dev" and req.start.point.point == "point"
        assert req.start.point.disk.startswith("copy-")
        blocks = {device.block.name for device in req.devices if device.HasField("block")}
        assert blocks == {"postgres", "redis"}
        nets = [dev.net for dev in req.devices if dev.HasField("net")]
        assert {n.name for n in nets} == {"old", "management"}
        assert len({n.network for n in nets}) == 2
        assert all(
            n.egress.WhichOneof("egress") == "everything" and not n.egress.everything for n in nets
        )
    assert not lab.client.network.items and not lab.client.point.items
    assert set(lab.client.disk.items) == {"disk-" + name for name in DISKS}
    assert list(lab.client.machine.items) == ["src"] and lab.source.phase == "running"
    assert lab.guests["src"]["sync"] and lab.guests["src"]["orders"] == [1105, 1106]
    before = [(oid, event[7:]) for oid, event, _ in lab.events if event.startswith("before:")]
    after = [(oid, event[6:]) for oid, event, _ in lab.events if event.startswith("after:")]
    assert before == after and set(before) <= set(lab.guards)


@pytest.mark.parametrize("fault", ["lost", "doubtful", "failed", "missing", "wrong-source", "duplicate"])
def test_invalid_point_is_never_used(fault):
    lab = Lab()
    row = lab.prepare()
    assert row["shared_ready_ms"] >= row["capture_ms"] >= 0
    point = lab.client.point.get("point")
    if fault == "missing":
        point.disks.pop()
    elif fault == "wrong-source":
        point.of = "different"
    elif fault == "duplicate":
        point.disks[-1] = point.disks[0]
    else:
        setattr(lab.client.disk.get("frozen-redis"), fault, "abnormal")
    with pytest.raises(ReviewRequired):
        lab.fork("a")
    assert not lab.requests and len(lab.client.disk.items) == 6


@pytest.mark.parametrize(
    "fault", ["alias", "uncovered", "expired", "control", "storage", "routes", "egress"]
)
def test_refuse_unsafe_placement_before_allocation(fault):
    lab = Lab()
    lab.prepare()
    p = lab.placement
    options = {
        "alias": {"target_host": p.source_host},
        "uncovered": {"nics": frozenset({"old"})},
        "expired": {"valid_until": 100},
    }
    lab.placement = replace(p, **options.get(fault, {"fences": p.fences - {fault}}))
    with pytest.raises(ReviewRequired):
        lab.fork("a")
    assert not lab.requests and len(lab.client.disk.items) == 6


def test_unconfirmed_copy_after_crash_is_reconciled_by_label_without_second_create():
    lab = Lab()
    lab.prepare()

    def lost(*args, **kw):
        lab.copy(*args, **kw)
        raise TimeoutError

    lab.client.disk.copy = lost
    with pytest.raises(TimeoutError):
        lab.fork("a")
    lab.api.state = lab.events[-1][2]
    with pytest.raises(ReviewRequired):
        lab.fork("a")
    with pytest.raises(ReviewRequired, match="references"):
        lab.api.retire(intent(), "point")
    assert lab.api.reconcile(intent("a"))["status"] == "released"
    assert len(lab.client.disk.items) == 6 and not lab.requests


@pytest.mark.parametrize(
    "waiting,cold,hint",
    [
        ("private-detail: this host does not take the machine's MSR 0x48; retrying", False, True),
        ("private-detail: MSR 0x480", False, False),
        ("private-detail: MSR 0x48", True, False),
        (None, False, False),
    ],
)
def test_restore_timeout_keeps_only_known_hint_and_never_reissues(monkeypatch, waiting, cold, hint):
    lab = Lab()
    lab.prepare()

    def starting(*args, **kwargs):
        vm = lab.create(*args, **kwargs)
        vm.phase = "stopped"
        vm.waiting = waiting
        initial = copy.copy(vm)
        initial.waiting = None
        # Permit one poll, then time out on the second observation.
        ticks = iter([0, 1, 91])
        clock.setattr(native, "time", Obj(monotonic=ticks.__next__, sleep=lambda _: None))
        return initial

    lab.client.machine.create = starting
    with monkeypatch.context() as clock, pytest.raises(Pending) as pending:
        lab.api.fork(intent("a"), "point", lab.expires, cold=cold)
    assert ("MSR 0x48" in str(pending.value)) is hint
    assert "private-detail" not in str(pending.value) + json.dumps(lab.events)
    lab.api.state = lab.events[-1][2]
    row = lab.api.state["environments"]["a"]
    assert row["status"] == "allocating"
    assert row.get("restore_hint") == ("msr-0x48" if hint else None)
    assert (lab.events[-1][1] == "restore-waiting") is hint
    with pytest.raises(ReviewRequired, match="registered"):
        lab.fork("a")
    assert len(lab.requests) == 1
    assert lab.api.reconcile(intent("a"))["status"] == "released"
    assert list(lab.client.machine.items) == ["src"]


def test_missing_receipt_and_empty_inventory_do_not_authorize_reissue_or_point_release():
    lab = Lab()
    lab.prepare()

    def missing(*args, **kw):
        raise TimeoutError

    lab.client.disk.copy = missing
    with pytest.raises(TimeoutError):
        lab.fork("a")
    with pytest.raises(ReviewRequired, match="Missing"):
        lab.api.reconcile(intent("a"))
    with pytest.raises(ReviewRequired, match="references"):
        lab.api.retire(intent(), "point")


def test_quota_expiry_stale_generation_and_partial_removal(monkeypatch):
    lab = Lab()
    lab.prepare()
    lab.fork("a")
    lab.fork("b")
    with pytest.raises(ReviewRequired, match="slot"):
        lab.fork("c")
    with pytest.raises(ReviewRequired, match="Stale"):
        lab.api.release(replace(intent("a"), generation=2))
    remove = lab.client.disk.remove

    def lost(key):
        remove(key)
        raise TimeoutError

    lab.client.disk.remove = lost
    with pytest.raises(TimeoutError):
        lab.api.release(intent("a"))
    lab.client.disk.remove = remove
    assert lab.api.reconcile(intent("a"))["status"] == "released"
    assert lab.api.reconcile(intent("b"))["status"] == "active"
    lab.placement = replace(lab.placement, valid_until=lab.expires + 60)
    monkeypatch.setattr(time, "time", lambda: lab.expires)
    assert lab.api.reconcile(intent("b"))["status"] == "released"
    assert lab.api.retire(intent(), "point")["status"] == "released"


def test_journal_durable_and_locked(tmp_path):
    with cli.locked(tmp_path) as (state, commit):
        state["pending"] = 1
        commit(intent(), "before:create", state)
        with pytest.raises(BlockingIOError), cli.locked(tmp_path):
            pass
    with cli.locked(tmp_path) as (state, _):
        assert state == {"pending": 1}
    assert "ephemeral-lease" not in (tmp_path / "ledger.json").read_text()


def test_console_matches_only_the_requested_nonce_and_handles_split_reads():
    class Port:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def send(self, chunk):
            req = json.loads(chunk.bytes.strip()[len(guest.PREFIX) :])
            assert req["action"] == "read"
            self.reply = guest.PREFIX + json.dumps({"nonce": req["nonce"], "data": "yes"}).encode()

        def __iter__(self):
            yield virtax.Chunk(bytes=b'Linux boot\nrelay-lab-v1 {"nonce":"other"}\n')
            yield virtax.Chunk(bytes=self.reply[:4])
            yield virtax.Chunk(bytes=self.reply[4:] + b"\n")

    client = Obj(machine=Obj(console=lambda _: Port()))
    assert cli.console(client, "m", "read", "nonce") == "yes"


def test_revocation_before_create_persists_partial_disks_for_release():
    lab = Lab()
    lab.prepare()

    def deny_machine(op, action):
        if action == "create-machine":
            raise ReviewRequired("Lease revoked")
        return lab.guard(op, action)

    lab.api.guard = deny_machine
    with pytest.raises(ReviewRequired, match="Lease revoked"):
        lab.fork("a")
    assert not lab.requests and lab.events[-1][1] == "denied:create-machine"
    assert lab.api.reconcile(intent("a"))["status"] == "released"
    assert not lab.client.network.items and len(lab.client.disk.items) == 6


@pytest.mark.parametrize("key,bad", [("memory", "x"), ("orders", [1105, 1106]), ("value", "b")])
def test_reject_cold_boot_or_wrong_guest_before_sync_change(key, bad):
    lab = Lab()
    lab.prepare()

    def altered(machine, action, arg):
        if machine != "src":
            lab.guests[machine][key] = bad
        return lab.guest(machine, action, arg)

    lab.api.guest = altered
    with pytest.raises(ReviewRequired):
        lab.fork("a")
    assert not any(action == "detach-sync" for _, action in lab.guards)
    lab.api.reconcile(intent("a"))
    assert not lab.client.network.items and len(lab.client.disk.items) == 6


def test_real_linux_probe_memory_challenge_and_three_file_markers(tmp_path, monkeypatch):
    # Exercise actual marker I/O and response generation on local files, without attesting three disks.
    roots = {key: tmp_path / key for key in DISKS}
    monkeypatch.setattr(guest, "ROOTS", roots)
    for key, root in roots.items():
        root.mkdir()
        guest.persist(root / "relay-marker", hashlib.sha256(key.encode()).hexdigest())
    guest.persist(roots["boot"] / "value", "base")
    monkeypatch.setattr(
        guest, "sql", lambda query: "1105|incompatible" if "SELECT id,state" in query else "base"
    )
    values = {"GET": "base", "LRANGE": '{"shipment_id":1105}', "HGET": "pending"}
    monkeypatch.setattr(guest, "redis", lambda key, *args: values[key])
    seed = guest.sample(b"resident", "a" * 64)
    cold = guest.sample(b"cold", "a" * 64)
    assert seed["markers"] == cold["markers"] and seed["memory"] != cold["memory"]
    assert guest.sample(b"resident", "b" * 64)["memory"] != seed["memory"]
    with pytest.raises(ValueError):
        guest.hardware()  # all directories are on the same physical volume
