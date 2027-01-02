"""Dedicated Northwind EFI lab. Serialize one journal per physical reservation."""

import copy
import re
import secrets
import time
from dataclasses import dataclass, field

import virtax

from .native import _observe, _ready, _running
from .provider import Pending, ReviewRequired

DISKS = {"boot", "postgres", "redis"}
FENCES = {"control", "storage", "routes", "egress", "old_connections", "synthetic_only"}


def require(ok, reason):
    if not ok:
        raise ReviewRequired(reason)


def _host_id(value):
    return value.strip().rstrip(".").casefold() if isinstance(value, str) else ""


def check_target(worker, needs, name):
    """Validate the hardware constraints reported by Virtax 0.1.25."""
    require(
        worker.kind == "worker"
        and worker.name == name
        and worker.health == "alive"
        and worker.membership == "serving"
        and worker.placement == "included"
        and not worker.held
        and worker.has is not None,
        "Restore worker is unavailable",
    )
    arch = needs.architecture
    irq = needs.interrupt_controller
    require(
        worker.has.architecture == arch
        and (
            (arch == "x86-64" and irq is None)
            or (
                arch == "arm64"
                and irq in ("gic-v2", "gic-v3")
                and irq in worker.has.interrupt_controllers
            )
        ),
        "Incompatible restore architecture or interrupt controller",
    )


@dataclass(frozen=True)
class Intent:
    operation_id: str
    environment_id: str
    generation: int
    actor_id: str
    lease: str = field(repr=False)
    source_id: str


@dataclass(frozen=True)
class Placement:
    trial_id: str
    source_id: str
    source_worker: str
    source_host: str
    valid_until: int
    target_worker: str = ""
    target_host: str = ""
    slots: int = 0
    fences: frozenset[str] = frozenset()
    nics: frozenset[str] = frozenset()


def devices(shape):
    require(shape.kind == "efi", "An EFI lab fixture is required")
    disks, nets = {}, {}
    for d in shape.devices:
        require(d.name and d.name not in disks and d.name not in nets, "Ambiguous device")
        if isinstance(d, virtax.BlockDevice):
            disks[d.name] = d.disk
        elif isinstance(d, virtax.NetDevice):
            nets[d.name] = d
        else:
            raise ReviewRequired("Unrecognized device")
    require(set(disks) == DISKS and len(set(disks.values())) == 3, "Expected boot, postgres and redis")
    return disks, nets


class HubVirtax:
    """guard rechecks auth and reservations. journal must commit synchronously or raise."""

    def __init__(self, client, *, state, guard, journal, guest, source_labels=None):
        self.client, self.state = client, state
        self.guard, self.journal, self.guest = guard, journal, guest
        self.source_labels = source_labels or {"hub-role": "northwind-source"}
        state.setdefault("points", {})
        state.setdefault("environments", {})

    def _admit(self, intent, action, *, target=False):
        require(
            all(
                isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value)
                for value in (
                    intent.operation_id,
                    intent.environment_id,
                    intent.actor_id,
                    intent.source_id,
                )
            )
            and type(intent.generation) is int
            and intent.generation > 0
            and intent.lease,
            "Incomplete operation identity",
        )
        p = self.guard(intent, action)
        require(
            isinstance(p, Placement)
            and p.valid_until > time.time()
            and p.source_id == intent.source_id
            and p.trial_id
            and p.source_worker
            and _host_id(p.source_host),
            "Missing current physical placement",
        )
        binding = [p.trial_id, p.source_id, p.source_worker, p.source_host]
        require(self.state.setdefault("binding", binding) == binding, "Source reservation changed")
        if target:
            require(
                p.target_worker
                and p.target_worker != p.source_worker
                and _host_id(p.target_host)
                and _host_id(p.target_host) != _host_id(p.source_host)
                and type(p.slots) is int
                and p.slots >= 1
                and FENCES <= p.fences,
                "Physical isolation or pre-resume fence missing",
            )
            target_binding = [p.target_worker, p.target_host]
            require(self.state.setdefault("target", target_binding) == target_binding, "Target changed")
        return p

    def _write(self, intent, action, call, *, target=False, record=None, on_denied=None, preflight=None):
        self.journal(intent, "before:" + action, self.state)
        try:
            p = self._admit(intent, action, target=target)
            if preflight is not None:
                preflight(p)
        except Exception:
            if on_denied:
                on_denied()
                self.journal(intent, "denied:" + action, self.state)
            raise
        result = call(p)
        if record is not None:
            record(result)
        self.journal(intent, "after:" + action, self.state)
        return result

    def _source(self, p):
        m = self.client.machine.get(p.source_id)
        require(
            m.id == p.source_id
            and m.on == p.source_worker
            and m.labels.get("relay-hub") == p.trial_id
            and all(m.labels.get(key) == value for key, value in self.source_labels.items()),
            "Unexpected source",
        )
        disks, nets = devices(_running(m).shape)
        for disk_id in disks.values():
            self._disk(disk_id, False)
        return m, disks, nets

    def _disk(self, disk_id, frozen):
        disk = self.client.disk.get(disk_id)
        require(disk.id == disk_id and disk.frozen is frozen, "Wrong disk or freeze state")
        return _ready(disk)

    def _safe_point(self, p, row):
        source, disks, nets = self._source(p)
        slot = row["resources"]["point"]
        point = _ready(self.client.point.get(slot["id"]))
        require(
            point.id == slot["id"]
            and point.labels == slot["labels"]
            and point.of == source.id
            and point.shape == source.shape
            and point.needs == source.needs
            and disks == row["disks"],
            "Point source or hardware changed",
        )
        frozen = {device.name: device.disk for device in point.disks}
        require(
            len(point.disks) == 3
            and frozen.keys() == DISKS
            and len(set(frozen.values())) == 3
            and not set(frozen.values()).intersection(disks.values())
            and frozen == row.setdefault("frozen", frozen),
            "Point disk inventory mismatch",
        )
        sizes = {}
        for name, disk_id in frozen.items():
            sizes[name] = self._disk(disk_id, True).size
            require(
                sizes[name] == self._disk(disks[name], False).size,
                "Truncated Point disk",
            )
        require(row.setdefault("sizes", sizes) == sizes, "Point sizes changed")
        return point, nets

    def _allocate(self, intent, row, key, kind, create, *, preflight=None):
        labels = {"relay-hub": self.state["binding"][0], "hub-op": intent.operation_id, "hub-role": key}
        require(not getattr(self.client, kind).list(labels=labels), "Prior allocation needs review")
        slot = {"kind": kind, "labels": labels, "id": None}
        row["resources"][key] = slot

        def record(item):
            require(item.id and item.labels == labels, "Allocation identity mismatch")
            slot["id"] = item.id

        return self._write(
            intent,
            "create-" + key,
            lambda p: create(p, labels),
            target=kind != "point",
            record=record,
            on_denied=lambda: row["resources"].pop(key),
            preflight=preflight,
        )

    def _observe_guest(self, machine_id, challenge):
        data = self.guest(machine_id, "read", challenge)
        require(
            data.keys() == {"memory", "markers", "orders", "cache", "backlog", "value", "sync"}
            and data["markers"].keys() == DISKS
            and len(set(data["markers"].values())) == 3
            and all(re.fullmatch("[a-f0-9]{64}", x) for x in [data["memory"], *data["markers"].values()])
            and data["orders"] in ([1105], [1105, 1106])
            and data["cache"] == "pending"
            and data["backlog"] == data["orders"]
            and data["value"] in ("base", "a", "b")
            and type(data["sync"]) is bool,
            "Invalid EFI guest evidence",
        )
        return data

    def prepare(self, intent, *, advance=False):
        """Two bounded order submissions for the dedicated Northwind acceptance drill only."""
        action = "advance" if advance else "seed"
        result = self._write(intent, action, lambda p: self.guest(self._source(p)[0].id, action, ""))
        require(result == {"ok": True}, "Guest submission was not confirmed")

    def verify_value(self, intent, value, *, write=False):
        p = self._admit(intent, "check-data")
        if intent.environment_id in self.state["environments"]:
            row = self._environment(intent)
            require(row["status"] == "active" and time.time() < row["expires_at"], "Inactive clone")
            m = self._check_clone(self._admit(intent, "check-clone", target=True), row)
            if write:
                require(value in ("a", "b") and not row["cold"], "Invalid test write")
                result = self._write(
                    intent,
                    "write-test",
                    lambda current: self.guest(self._check_clone(current, row).id, "write", value),
                    target=True,
                )
                require(result == {"ok": True}, "Unconfirmed test write")
        else:
            require(not write, "Source test writes forbidden")
            m = self._source(p)[0]
        observed = self._observe_guest(m.id, secrets.token_hex(32))
        require(observed["value"] == value, "Cross-environment write")
        return observed

    def _new(self, intent):
        entries = [*self.state["points"].values(), *self.state["environments"].values()]
        require(all(x["operation_id"] != intent.operation_id for x in entries), "Observe prior intent")
        return {
            "operation_id": intent.operation_id,
            "environment_id": intent.environment_id,
            "generation": intent.generation,
            "resources": {},
            "status": "allocating",
        }

    def _verify_seed(self, before):
        require(before["orders"] == [1105] and before["value"] == "base", "Expected Northwind seed")

    def capture(self, intent, *, before_cut=None):
        p = self._admit(intent, "capture")
        m, disks, _ = self._source(p)
        row = self._new(intent)
        challenge = secrets.token_hex(32)
        before = self._observe_guest(m.id, challenge)
        self._verify_seed(before)
        row.update(
            machine_id=m.id, host_id=p.source_host, disks=disks, evidence=before, challenge=challenge
        )
        self.state["points"][intent.operation_id] = row
        started = time.monotonic_ns()

        def cut(current, labels):
            source = self._source(current)[0]
            if before_cut is not None:
                before_cut()
            return self.client.machine.capture(source.id, labels=labels)

        point = self._allocate(intent, row, "point", "point", cut)
        row.update(point_id=point.id, capture_ms=(time.monotonic_ns() - started) / 1e6)
        _observe(point, self.client.point.get, _ready, timeout=120)
        point, _ = self._safe_point(p, row)
        row.update(made=point.made.isoformat(), shared_ready_ms=(time.monotonic_ns() - started) / 1e6)
        require(self._observe_guest(m.id, challenge) == before, "Source changed during capture")
        row["status"] = "ready"
        self.journal(intent, "shared-ready", self.state)
        return self._receipt(row)

    def _point(self, point_id):
        rows = [r for r in self.state["points"].values() if r.get("point_id") == point_id]
        require(len(rows) == 1 and rows[0]["status"] == "ready", "No retained ready Point")
        return rows[0]

    @staticmethod
    def _receipt(row):
        return copy.deepcopy({k: v for k, v in row.items() if k not in ("resources", "challenge")})

    def _islands(self, row, nets):
        result = []
        require(row["networks"].keys() == nets.keys(), "Incomplete NIC coverage")
        require(len(set(row["networks"].values())) == len(nets), "Reused clone network")
        for name, network_id in row["networks"].items():
            net = self.client.network.get(network_id)
            require(
                net.id == network_id
                and net.labels == row["resources"]["nic-" + name]["labels"]
                and net.extern is None
                and not any(d.network == network_id for d in nets.values())
                and all(m.id == row.get("machine_id") for m in self.client.machine.list(network=net.id)),
                "Network is routed, shared or foreign",
            )
            result.append(virtax.NetDevice(name=name, network=net.id, egress=False))
        return result

    def _original_nics(self, p, row):
        return self._source(p)[2]

    def _probe_pair(self, p, retained, clone):
        challenge = secrets.token_hex(32)
        return (
            challenge,
            self._observe_guest(p.source_id, challenge),
            self._observe_guest(clone, challenge),
        )

    def _verify_source_sync(self, p, retained, challenge):
        require(self._observe_guest(p.source_id, challenge)["sync"], "Source lost protection")

    def _check_clone(self, p, row):
        machine = _running(self.client.machine.get(row["machine_id"]))
        disks, nets = devices(machine.shape)
        require(
            machine.id == row["machine_id"]
            and machine.on == p.target_worker
            and machine.labels == row["resources"]["machine"]["labels"]
            and disks == row["disks"]
            and nets.keys() == row["networks"].keys()
            and nets.keys() == p.nics
            and all(n.egress is False and n.network == row["networks"][name] for name, n in nets.items())
            and not self.client.port.list(machine=machine.id),
            "Clone failed post-placement isolation",
        )
        self._islands(row, self._original_nics(p, row))
        for name, disk_id in disks.items():
            disk = self._disk(disk_id, False)
            require(disk.labels == row["resources"][name]["labels"], "Clone disk ownership changed")
        return machine

    def _restore_isolated(self, intent, point_id, expires_at, *, cold):
        """Restore in quarantine. Only fork() can admit an attested environment."""
        p = self._admit(intent, "fork", target=True)
        retained = self._point(point_id)
        point, nets = self._safe_point(p, retained)
        require(nets.keys() == p.nics, "Unfenced source interface")

        def preflight(current):
            check_target(
                self.client.cluster.node(current.target_worker), point.needs, current.target_worker
            )

        preflight(p)
        envs = self.state["environments"]
        require(intent.environment_id not in envs, "Environment already registered")
        require(type(expires_at) is int and time.time() < expires_at <= p.valid_until, "Invalid expiry")
        require(sum(r["status"] != "released" for r in envs.values()) < p.slots, "No available VM slot")
        row = self._new(intent)
        row.update(
            point_id=point_id,
            expires_at=expires_at,
            cold=cold,
            host_id=p.target_host,
            disks={},
            networks={},
        )
        envs[intent.environment_id] = row
        for name, frozen in retained["frozen"].items():
            disk = self._allocate(
                intent,
                row,
                name,
                "disk",
                lambda _, labels, source=frozen: self.client.disk.copy(source, labels=labels),
            )
            _observe(disk, self.client.disk.get, _ready, timeout=120)
            row["disks"][name] = disk.id
        for name in nets:
            net = self._allocate(
                intent,
                row,
                "nic-" + name,
                "network",
                lambda _, labels: self.client.network.create(labels=labels),
            )
            row["networks"][name] = net.id

        def create(current, labels):
            point, current_nets = self._safe_point(current, retained)
            require(
                current.nics == current_nets.keys() and time.time() < expires_at, "Expired isolation"
            )
            require(
                sum(r["status"] != "released" for r in envs.values()) <= current.slots, "Quota changed"
            )
            disks = row["disks"]
            require(
                len(set(disks.values())) == 3
                and not set(disks.values()).intersection(retained["disks"].values()),
                "Duplicate clone disks",
            )
            for name, disk_id in disks.items():
                disk = self._disk(disk_id, False)
                require(
                    disk.labels == row["resources"][name]["labels"]
                    and disk.size == self._disk(retained["frozen"][name], True).size,
                    "Invalid clone disk",
                )
            extra = [virtax.BlockDevice(name=k, disk=v) for k, v in disks.items() if k != "boot"]
            extra += self._islands(row, current_nets)
            if cold:
                start = virtax.FromEfi(disk=disks["boot"], architecture=point.needs.architecture)
                options = {"cpus": point.shape.cpus, "memory": point.shape.memory}
            else:
                start = virtax.FromPoint(point=point.id, disk=disks["boot"])
                options = {}
            return self.client.machine.create(
                start, on=current.target_worker, devices=extra, labels=labels, **options
            )

        m = self._allocate(intent, row, "machine", "machine", create, preflight=preflight)
        row["machine_id"] = m.id
        last = m

        def restored(vm):
            nonlocal last
            last = vm
            return _running(vm)

        try:
            _observe(m, self.client.machine.get, restored, timeout=90)
        except Pending as exc:
            # Virtax 0.1.25 can retry a restore on the worker. Its free-text
            # reason is a hint only. Do not log the raw message or reissue.
            waiting = getattr(last, "waiting", None)
            if (
                not cold
                and last.id == m.id
                and last.phase == "stopped"
                and last.wanted == "running"
                and isinstance(waiting, str)
                and re.search(r"\bMSR 0x48\b", waiting)
            ):
                row["restore_hint"] = "msr-0x48"
                self.journal(intent, "restore-waiting", self.state)
                raise Pending("Point restore pending. Worker reported MSR 0x48.") from exc
            raise
        self._check_clone(p, row)
        return p, retained, row, m

    def fork(self, intent, point_id, expires_at, *, cold=False):
        p, retained, row, m = self._restore_isolated(intent, point_id, expires_at, cold=cold)
        challenge, original, restored = self._probe_pair(p, retained, m.id)
        self._verify_copy(original, restored, retained, cold)
        if not cold and restored["sync"]:
            self._write(
                intent,
                "detach-sync",
                lambda current: self.guest(self._check_clone(current, row).id, "detach", ""),
                target=True,
            )
            require(not self._observe_guest(m.id, challenge)["sync"], "Clone still requires a receiver")
            self._verify_source_sync(p, retained, challenge)
        require(row["expires_at"] > time.time(), "Expired clone")
        self._check_clone(self._admit(intent, "verify-clone", target=True), row)
        row.update(status="active", evidence=restored, source_evidence=original)
        self.journal(intent, "cold-control" if cold else "fork-verified", self.state)
        return self._receipt(row)

    def _verify_copy(self, original, restored, retained, cold):
        require(
            restored["markers"] == original["markers"] == retained["evidence"]["markers"]
            and restored["orders"] == [1105]
            and original["orders"] == [1105, 1106]
            and restored["value"] == original["value"] == "base"
            and (restored["memory"] == original["memory"]) is (not cold),
            "Disk, memory challenge or source divergence failed",
        )

    def _owned(self, row):
        """Resolve lost replies by exact labels. Absence after a create is ambiguous."""
        resolved = []
        for key, slot in row["resources"].items():
            bucket = getattr(self.client, slot["kind"])
            matches = bucket.list(labels=slot["labels"])
            if not matches and slot.get("deleting"):
                continue
            require(len(matches) == 1, "Missing or duplicate allocation. Do not repeat the create")
            item = matches[0]
            require(item.labels == slot["labels"] and slot["id"] in (None, item.id), "Ownership changed")
            slot["id"] = item.id
            require(item.id != self.state["binding"][1], "Source operation refused")
            resolved.append((key, slot, item))
        return resolved

    def _cleanup(self, intent, row):
        row["status"] = "releasing"
        self.journal(intent, "releasing", self.state)
        owned = self._owned(row)
        for key, slot, item in sorted(owned, key=lambda record: record[0] != "machine"):
            kind = slot["kind"]
            resource = getattr(self.client, kind)
            if kind == "machine":
                disks, nets = devices(item.shape)
                require(
                    disks == row["disks"]
                    and {name: n.network for name, n in nets.items()} == row["networks"]
                    and not self.client.port.list(machine=item.id),
                    "Unexpected clone attachments or public route",
                )
                if item.phase != "stopped" or item.wanted != "stopped":
                    self._write(
                        intent, "stop", lambda _, rid=item.id: self.client.machine.stop(rid, force=True)
                    )

                    def stopped(vm):
                        if vm.phase != "stopped" or vm.wanted != "stopped" or vm.on:
                            raise Pending("Clone is stopping")

                    _observe(item, resource.get, stopped, timeout=30)
            slot["deleting"] = True

            def remove(_, api=resource, allocation=slot, rid=item.id):
                require(api.get(rid).labels == allocation["labels"], "Lost ownership before removal")
                result = api.remove(rid)
                require(getattr(result, "removed", result) == rid, "Unconfirmed removal")

            self._write(intent, "remove-" + key, remove)
        require(not self._owned(row), "Inventory remains after release")
        row["status"] = "released"
        self.journal(intent, "released", self.state)
        return self._receipt(row)

    def _environment(self, intent):
        row = self.state["environments"].get(intent.environment_id)
        require(row and row["generation"] == intent.generation, "Stale or absent environment")
        return row

    def release(self, intent):
        self._admit(intent, "release")
        row = self._environment(intent)
        if row["status"] == "released":
            return self._receipt(row)
        return self._cleanup(intent, row)

    def retire(self, intent, point_id):
        self._admit(intent, "retire")
        require(
            not any(
                row["point_id"] == point_id and row["status"] != "released"
                for row in self.state["environments"].values()
            ),
            "Point has live or uncertain references",
        )
        return self._cleanup(intent, self._point(point_id))

    def reconcile(self, intent):
        """Only reconcile the named generation. A pending create cannot become another create."""
        p = self._admit(intent, "reconcile")
        if intent.environment_id in self.state["environments"]:
            row = self._environment(intent)
            if row["status"] == "active" and row["expires_at"] > time.time():
                self._owned(row)
                self._check_clone(self._admit(intent, "reconcile-active", target=True), row)
                return self._receipt(row)
        else:
            matches = [
                r
                for r in self.state["points"].values()
                if r["environment_id"] == intent.environment_id and r["generation"] == intent.generation
            ]
            require(len(matches) == 1, "Unknown or ambiguous capture generation")
            row = matches[0]
            if row["status"] == "ready":
                self._safe_point(p, row)
                return self._receipt(row)
        if row["status"] == "released":
            require(not self._owned(row), "Released inventory reappeared")
            return self._receipt(row)
        return self._cleanup(intent, row)
