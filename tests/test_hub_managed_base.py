"""Exercise HostManager through ProjectBuilder with PostgreSQL and an offline SDK inventory."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
import virtax
from test_hub_base_inputs import TIP, init
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_project_build import Compiler, configure, dispatch, lose_reply
from test_hub_workspace_points import Inventory

from server.hub import sources
from server.hub.identity import Problem, digest, grant
from server.hub.jobs import operation
from server.hub.managed_base import ManagedBase, ownership
from server.hub.virtax import Virtax
from server.hub_host import HostingError


def bind_offline(lab, op):
    """Model VM-side metadata only. The Docker integration uses separate real service checks."""
    vm = lab.source
    inventory = lab.client.machine
    list_machines = inventory.list

    def by_device(*, disk=None, **kwargs):
        if disk is None:
            return list_machines(**kwargs)
        return [
            m
            for m in inventory.items.values()
            if any(getattr(dev, "disk", None) == disk for dev in m.shape.devices)
        ]

    inventory.list = by_device
    tags = ownership(op) | {"relay-hub": lab.placement.trial_id}
    vm.labels = tags | {"hub-role": "source"}
    for i, dev in enumerate(vm.shape.devices):
        if isinstance(dev, virtax.NetDevice):
            net = lab.client.network.create(labels=tags)
            vm.shape.devices[i] = virtax.NetDevice(name=dev.name, network=net.id, egress=False)
        else:
            lab.client.disk.get(dev.disk).labels = tags | {"hub-role": dev.name}
    lab.guests[vm.id]["sync"] = False
    return vm.id


class Provider:
    def __init__(self, lab, fault):
        self.lab, self.fault = lab, fault
        self.mutations = []
        self.seed_id = None
        self.route = "private"

    def allocate(self, op, release, guard):
        guard()
        self.mutations.append("allocate")
        self.scope = (op["project_id"], op["environment_id"], op["generation"])
        self.machine_id = bind_offline(self.lab, op)
        if self.fault == "lost_allocate":
            raise TimeoutError
        if self.fault == "duplicate":
            self.lab.client.machine.add(id="other", labels=self.lab.source.labels)
        if self.fault == "wrong_disk":
            self.lab.client.disk.get("disk-postgres").labels["hub-generation"] = "old"
        if self.fault == "shared_disk":
            devices = [virtax.BlockDevice(name="foreign", disk="disk-redis")]
            self.lab.client.machine.add(id="other", labels={}, shape=SimpleNamespace(devices=devices))
        if self.fault == "public":
            self.lab.client.port.list = lambda machine: ["public"]
        if self.fault == "unexpected_peer":
            next(iter(self.lab.client.network.items.values())).extern = "peer"
        if self.fault == "expired":
            self.lab.placement = replace(self.lab.placement, valid_until=0)
        return self.machine_id

    def attach(self, op, release, machine_id):
        assert machine_id == self.machine_id
        return self

    def ensure(self, release):
        self.mutations.append("ensure")
        if self.fault == "lost_ensure":
            raise TimeoutError

    def inspect(self, release):
        services = {
            name: dict(ready=True, version=digest(spec), image=spec["image"])
            for name, spec in release["services"].items()
        }
        if self.fault == "wrong_image":
            del services["web"]["image"]
        return dict(ready=True, tls=True, target="private", services=services)

    def read_route(self):
        return self.route

    def target(self, release):
        return "private"

    def seed(self, runtime, release, guard):
        guard()
        self.mutations.append("seed")
        self.seed_id = "northwind"
        if self.fault == "reboot":
            self.lab.guests[self.machine_id]["memory"] = "new"
        if self.fault == "lost_seed":
            raise TimeoutError

    def read_development(self, runtime, release):
        return dict(
            seed=self.seed_id,
            revision_id=release["id"],
            machine_id=self.machine_id,
            synthetic_only=True,
            production_access=self.fault == "inherited",
            control_access=self.fault == "control",
        )


def setup(h, fault, *, initialize_disks=None):
    configure(h)
    lab, compiler = Inventory(), Compiler()
    provider = Provider(lab, fault)

    def read(op, sid):
        return op["intent"]["base_inputs"][sid]["sha"], {"app.py": b"pass"}

    def worker():
        platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
        runtime = ManagedBase(platform, provider, seed_id="northwind", initialize_disks=initialize_disks)
        return dispatch(h, lab, read, compiler, runtime, lambda *_: TIP)

    return init(h), worker, provider


@pytest.mark.parametrize(
    "fault", ["wrong_disk", "partial", "changed", "expired_after", "failed", "lost", "ok"]
)
def test_initialize_efi_only_on_fresh_owned_allocation(hub, monkeypatch, tmp_path, fault):
    from scripts import hub_virtax as cli
    from scripts import hub_virtax_guest as guest

    attempts = []
    oid, worker, provider = setup(hub, fault, initialize_disks=cli.initialize_base_disks)
    lab = provider.lab
    observed = lab.guest
    roots = {name: tmp_path / name for name in guest.ROOTS}
    for path in roots.values():
        path.mkdir()
    monkeypatch.setattr(guest, "ROOTS", roots)

    def console(client, machine, action, values):
        assert client is lab.client and machine == lab.source.id
        assert action == "prepare-base" and provider.mutations == ["allocate"]
        attempts.append(dict(values))
        for name, value in values.items():
            if name != "redis" or fault != "partial":
                guest.persist(roots[name] / "relay-marker", value, exclusive=True)
        if fault in ("lost", "partial"):
            raise TimeoutError
        if fault == "expired_after":
            lab.placement = replace(lab.placement, valid_until=0)
        return {"ok": fault != "failed"}

    def observe(machine, action, arg):
        evidence = observed(machine, action, arg)
        if action == "read" and machine == lab.source.id:
            markers = {
                role: (path / "relay-marker").read_text()
                for role, path in roots.items()
                if (path / "relay-marker").exists()
            }
            if fault == "changed":
                markers["redis"] = "0" * 64
            evidence["markers"] = markers
        return evidence

    monkeypatch.setattr(cli, "console", console)
    monkeypatch.setattr(lab, "guest", observe)
    first, publisher = worker()
    lose_reply(publisher)
    assert first.tick(oid)["status"] == "held"
    assert len(attempts) == int(fault != "wrong_disk")
    replacement, _ = worker()
    receipt = replacement.reconcile(hub.pid, oid)
    if fault in ("lost", "ok"):
        assert receipt["point_id"] in lab.cuts and len(lab.cuts) == 1
        assert provider.mutations == ["allocate", "ensure", "seed"]
    else:
        assert receipt is None and not lab.cuts and provider.mutations == ["allocate"]
    assert len(attempts) == int(fault != "wrong_disk")


@pytest.mark.parametrize(
    ("fault", "actions"),
    [
        ("lost_allocate", 1),
        ("duplicate", 1),
        ("wrong_disk", 1),
        ("shared_disk", 1),
        ("public", 1),
        ("unexpected_peer", 1),
        ("expired", 1),
        ("production", 1),
        ("production_worker", 1),
        ("refused_lease", 1),
        ("lost_ensure", 2),
        ("wrong_image", 2),
        ("lost_seed", 3),
        ("inherited", 3),
        ("control", 3),
        ("reboot", 3),
    ],
)
def test_incomplete_allocation_never_captures_or_replays(hub, monkeypatch, fault, actions):
    oid, worker, provider = setup(hub, fault)
    if fault == "production":
        with hub.database.connect() as db, db.transaction():
            db.execute(
                """UPDATE hub_environment SET observed='{"host":" HOST-ONE. "}'
                WHERE project_id=%s AND kind='production'""",
                (hub.pid,),
            )
    if fault == "production_worker":
        with hub.database.connect() as db, db.transaction():
            db.execute(
                """UPDATE hub_environment SET observed=
                '{"allocation":{"host":"another-name","worker":" PRIMARY. "}}'
                WHERE project_id=%s AND kind='production'""",
                (hub.pid,),
            )
    if fault == "refused_lease":
        start = ManagedBase.start

        def refuse_after_allocation(self, op, release, guard):
            return start(self, op, release, lambda: False if provider.mutations else guard())

        monkeypatch.setattr(ManagedBase, "start", refuse_after_allocation)
    first, _ = worker()
    assert first.tick(oid)["status"] == "held"
    assert provider.mutations == ["allocate", "ensure", "seed"][:actions]
    second, _ = worker()
    assert second.reconcile(hub.pid, oid) is None
    assert len(provider.mutations) == actions
    assert not provider.lab.cuts
    with hub.database.connect() as db:
        assert not db.execute("SELECT 1 FROM hub_base WHERE project_id=%s", (hub.pid,)).fetchone()


@pytest.mark.parametrize(
    "change", ["none", "seed", "route", "image", "memory", "sync", "disk", "revoked", "inherited"]
)
def test_base_recovery_checks_current_scope_without_mutation(hub, change):
    h = hub
    oid, worker, provider = setup(h, None)
    first, publisher = worker()
    lose_reply(publisher)
    assert first.tick(oid)["status"] == "held"
    lab = provider.lab
    assert len(lab.cuts) == 1
    if change == "seed":
        provider.seed_id = "other"
    if change == "inherited":
        provider.fault = "inherited"
    if change == "route":
        provider.route = "unknown"
    if change == "image":
        provider.fault = "wrong_image"
    if change == "memory":
        lab.guests[lab.source.id]["memory"] = "reboot"
    if change == "sync":
        lab.guests[lab.source.id]["sync"] = True
    if change == "disk":
        lab.client.disk.get("disk-redis").labels["hub-op"] = "changed"
    if change == "revoked":
        with h.database.connect() as db, db.transaction():
            sources.decide(db, grant(db, h.owner, h.pid), h.sid, "revoke", 2)

    def journal():
        with h.database.connect() as db:
            return db.execute(
                "SELECT scope,version FROM hub_external_state WHERE project_id=%s ORDER BY scope",
                (h.pid,),
            ).fetchall()

    previous = journal()
    replacement, recovery = worker()
    if change == "none":
        with h.database.connect() as db:
            held = operation(db, h.pid, oid)
        observed = recovery.lookup(held)
        receipt = replacement.reconcile(h.pid, oid)
        assert receipt["point_id"] in lab.cuts and receipt["machine_id"] == lab.source.id
        assert observed == receipt
        # A successful one-time initialization closes the project initialization gate.
        with pytest.raises(Problem, match="initialization is closed"):
            replacement.reconcile(h.pid, oid)
    else:
        with pytest.raises((Problem, HostingError)):
            replacement.reconcile(h.pid, oid)
        with h.database.connect() as db:
            assert not db.execute("SELECT 1 FROM hub_base WHERE project_id=%s", (h.pid,)).fetchone()
    assert journal() == previous
    assert provider.mutations == ["allocate", "ensure", "seed"] and len(lab.cuts) == 1
