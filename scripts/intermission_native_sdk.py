"""Bounded Virtax 0.1.25 calls for a dedicated, initially empty one-server host."""

import hashlib
import json
import os
import platform
import re
import time
from pathlib import Path
from uuid import uuid4

import virtax

from scripts import intermission_native_guest as guest
from scripts.resident_native import Native, _check_public, deadline, poll, require
from server.native import IMAGE, PYTHON, _ready, _require_local_address, _running
from server.provider import Pending, ReviewRequired

GIB = 1 << 30
ACCOUNTING_GRACE = 4
TAG = "intermission-disposable"
SDK = "0.1.25"
SOURCE = (Path(__file__).resolve().parents[1] / "results/intermission-balanced/guest-v1.py").read_text()
V1_DIGEST = "ec8617006d080dabf6321f6ccc390eda47f8fd7f38b6bc6ba03281a87a0166b6"
PACED_SOURCE = (
    Path(__file__).resolve().parents[1] / "results/intermission-paced/guest-v2.py"
).read_text()
V2_DIGEST = "61c337e00780feea2145c9ab803ab43fff19aa0f533d5cbb223ef42af1520759"
WINDOW_SOURCE = Path(guest.__file__).read_text()
WINDOW_VARIANTS = frozenset({"plain", "near", "edge"})
MARKS = {"meter": 64, "mid": 64, "late": 72, "plain": 84, "near": 82, "edge": 84}
STATUS = "/tmp/intermission/status.json"
MEMORY = (
    "memory_total",
    "memory_given",
    "memory_in_use",
    "memory_reclaimable",
    "memory_put_away",
    "put_away_room",
    "overcommit",
    "pool_free",
    "disk",
    "disk_used",
)


def device_counters(root=Path("/sys/block")):
    """Read Linux whole-device completion counters on the dedicated single-disk worker."""
    devices = [p for p in root.iterdir() if re.fullmatch(r"nvme[0-9]+n[0-9]+", p.name)]
    require(len(devices) == 1, "requires_single_nvme")
    device = devices[0]
    fields = (device / "stat").read_text().split()
    observed = time.monotonic_ns()
    require(len(fields) >= 11 and fields[2].isdigit() and fields[6].isdigit(), "invalid_io_counters")
    return dict(
        device=device.name,
        monotonic_ns=observed,
        read_sectors=int(fields[2]),
        written_sectors=int(fields[6]),
    )


def host_counters():
    """Independent Linux host observations. Kernel memory counters are in KiB."""
    mem = {
        key.rstrip(":"): int(value) * 1024
        for key, value, *_ in (s.split() for s in Path("/proc/meminfo").read_text().splitlines())
    }
    vm = dict(line.split() for line in Path("/proc/vmstat").read_text().splitlines())
    return {
        **{k: mem[k] for k in ("MemTotal", "MemAvailable", "MemFree", "Cached", "SwapFree")},
        **{k: int(vm[k]) for k in ("oom_kill", "pswpin", "pswpout", "pgmajfault")},
    }


def check_host():
    require(platform.system() == "Linux", "requires_linux_one_server")
    require(virtax.__version__ == SDK, "unsupported_sdk")
    match = re.match(r"(\d+)\.(\d+)", platform.release())
    require(match and tuple(map(int, match.groups())) >= (6, 17), "requires_kernel_6_17")
    require(Path("/dev/kvm").is_char_device(), "missing_kvm")
    require(Path("/sys/module/virtax_host").is_dir(), "missing_loaded_host_module")
    require(
        os.environ.get("RELAY_ONE_SERVER_ID")
        and not os.environ.get("RELAY_CLUSTER_ID")
        and re.fullmatch(r"[0-9.]+", os.environ.get("VIRTAX_API", "")),
        "requires_local_one_server_configuration",
    )


class TestHost(Native):
    """Borrow the resident trial's label reconciliation, timed mailbox and exact ID checks."""

    __test__ = False

    def __init__(self, journal):
        check_host()
        require(hashlib.sha256(SOURCE.encode()).hexdigest() == V1_DIGEST, "changed_reference_guest")
        require(0 < len(PACED_SOURCE.encode()) <= 65536 and "\0" not in PACED_SOURCE, "invalid_guest")
        require(hashlib.sha256(PACED_SOURCE.encode()).hexdigest() == V2_DIGEST, "changed_paced_guest")
        _check_public(PACED_SOURCE)
        require(0 < len(WINDOW_SOURCE.encode()) <= 65536 and "\0" not in WINDOW_SOURCE, "invalid_guest")
        _check_public(WINDOW_SOURCE)
        super().__init__(SOURCE, "intermission-" + uuid4().hex, journal)
        self.worker = None
        self.baseline = None
        self.used = set()

    def _exec(self, script, payload=None):
        # Public mailbox only. A fresh OCI process cannot reuse progress from this directory.
        return super()._exec(script.replace("/relay-task/", "/tmp/intermission/"), payload)

    def _fs_target(self):
        vm = _running(self._machine())
        role = self.active["role"]
        urgent = re.fullmatch(
            r"(?:(?:fast|io|pc)(?:0[1-9]|1[0-2])|(?:base|early|direct|both|meter|mid|late|plain|near|edge)0[1-4])-urgent",
            role,
        )
        low = re.fullmatch(r"(?:direct|both|meter|mid|late|plain|near|edge)0[1-4]-low", role)
        require(urgent or low, "wrong_mailbox")
        return vm.id, bool(low)

    def deliver_fs(self, message):
        """Publish one bounded challenge without starting a guest helper."""
        require(
            set(message) == {"trial", "seq", "target", "nonce", "incarnation"}
            and message["trial"] == self.trial
            and type(message["seq"]) is int
            and type(message["target"]) is int
            and all(re.fullmatch("[0-9a-f]{32}", message[k]) for k in ("nonce", "incarnation")),
            "unexpected_challenge",
        )
        data = json.dumps(message, separators=(",", ":"))
        _check_public(data)
        payload = data.encode()
        staged = "/tmp/intermission/." + message["nonce"]
        with deadline(5):
            mid, low = self._fs_target()
            targets = (guest.CUT, guest.CUT, guest.TOTAL) if low else (guest.URGENT,)
            seq = message["seq"]
            require(
                1 <= seq <= len(targets)
                and targets[seq - 1] == message["target"]
                and self.active.get("fs_seq", 0) + 1 == seq
                and self.active.get("fs_incarnation", message["incarnation"]) == message["incarnation"],
                "unexpected_challenge",
            )
            # Once a publish is attempted, observations alone can resolve its outcome.
            self.active.update(fs_seq=seq, fs_incarnation=message["incarnation"])
            fs = self.client.fs
            fs.write(mid, staged, payload, mode=0o600, size=len(payload))
            fs.rename(mid, staged, "/tmp/intermission/input.json", overwrite=False)

    def read_fs(self):
        """Read a single complete atomically published report, never a truncated prefix."""
        path = STATUS
        mid, _ = self._fs_target()
        data = bytearray()
        with self.client.fs.read(mid, path, length=4097) as stream:
            parts = iter(stream)
            entry = next(parts, None)
            require(
                isinstance(entry, virtax.Entry)
                and entry.type == "file"
                and entry.path == path.encode()
                and 0 < entry.size <= 4096,
                "invalid_status_file",
            )
            for part in parts:
                if isinstance(part, virtax.Sent):
                    require(
                        part.sent == len(data) == entry.size and next(parts, None) is None,
                        "partial_status",
                    )
                    break
                require(
                    isinstance(part, virtax.Chunk) and len(data) + len(part.bytes) <= entry.size,
                    "invalid_chunk",
                )
                data.extend(part.bytes)
            else:
                raise ReviewRequired("missing_status_end")
        value = json.loads(data)
        require(isinstance(value, dict) and value.get("trial") == self.trial, "foreign_status")
        return value

    def _check(self, item, resource, obj):
        require(not self.closed and self.items.get(item["role"]) is item, "outside_trial")
        super()._check(item, resource, obj)
        require(obj.labels == item["labels"] and set(obj.tags) == {TAG}, "disposable_tag_mismatch")
        if resource == "machine":
            require(
                obj.shape.cpus == 1 and obj.shape.memory == GIB and obj.shape.kind == "oci",
                "shape_changed",
            )
            require(
                obj.on in (None, self.worker) and not obj.arriving and not obj.moving,
                "placement_changed",
            )
        return obj

    def _adopt(self, item, obj, recovered):
        require(obj.id not in self.used, "allocation_reused")
        adopted = super()._adopt(item, obj, recovered)
        self.used.add(obj.id)
        return adopted

    def snapshot(self, stage, expected=None, before_release=None):
        """Wait for assignment counters without interpreting stale observations as free capacity."""
        start = time.monotonic()
        given = GIB if expected else 0
        while True:
            data = self._sample(stage, expected)
            aligned = data["node"]["memory_given"] == given
            # Assignment, placement and headroom gate admission. Host-wide
            # memory_in_use may stay flat even after the exact lease clears.
            if aligned or time.monotonic() - start >= ACCOUNTING_GRACE or stage == "preflight":
                break
            time.sleep(0.05)
        if before_release:
            delta = {
                k: data["node"][k] - before_release["node"][k] for k in ("memory_given", "memory_in_use")
            }
            delta["MemAvailable"] = data["host"]["MemAvailable"] - before_release["host"]["MemAvailable"]
            corroborated = (
                aligned
                and delta["memory_given"] == -GIB
                and delta["memory_in_use"] < 0
                and delta["MemAvailable"] > 0
            )
            data["release"] = dict(
                delta_bytes=delta,
                observation_ms=(time.monotonic() - start) * 1000,
                physical_memory_evidence="aligned_observations" if corroborated else "inconclusive",
            )
            self._event(
                "release_observations", machine_id=before_release["placed"][0], **data["release"]
            )
        require(aligned, "unconfirmed_worker_allocation")
        return data

    def _sample(self, stage, expected):
        with deadline(15):
            self.provider._verify_topology("inspect", {})
            nodes = self.client.cluster.nodes()
            (worker,) = [w for w in nodes.members if w.kind == "worker"]
            require(
                worker.health == "alive"
                and worker.membership == "serving"
                and worker.placement == "included"
                and not worker.held,
                "worker_not_serving",
            )
            if self.worker is None:
                _require_local_address(worker.at)
                self.worker = worker.name
                self.address = worker.at
            require((self.worker, self.address) == (worker.name, worker.at), "worker_changed")
            vms = self.client.machine.list()
            disks = self.client.disk.list(frozen=False)
            for kind, objects in (("machine", vms), ("disk", disks)):
                own = {x[kind + "_id"]: x for x in self.items.values() if kind + "_id" in x}
                require(
                    len(own) == len(objects) and set(own) == {x.id for x in objects}, "foreign_inventory"
                )
                for obj in objects:
                    self._check(own[obj.id], kind, obj)
            if not self.items:
                require(
                    not self.client.point.list() and not self.client.disk.list(frozen=True),
                    "requires_empty_host",
                )
            placed = [vm.id for vm in vms if vm.on is not None]
            require(placed == ([expected] if expected else []), "unexpected_placement")
            for vm in vms:
                require(
                    vm.phase == vm.wanted
                    and not vm.called_off
                    and vm.phase in (("running",) if vm.on else ("stopped", "hibernated")),
                    "unsettled_machine",
                )
            pool = self.client.cluster.pool()
            available = sum(v.size - v.used for v in pool.volumes) - pool.reserve
            host = host_counters()
            data = dict(
                stage=stage,
                host=host,
                worker_id=worker.name,
                cpus=worker.cpus,
                node={key: getattr(worker, key) for key in MEMORY},
                pool_available_bytes=available,
                placed=placed,
                machines=[dict(machine_id=m.id, phase=m.phase, worker_id=m.on) for m in vms],
            )
            self._event("sample", **data)
            if self.baseline is None:
                self.baseline = host
            require(
                host["oom_kill"] == self.baseline["oom_kill"]
                and host["pswpout"] == self.baseline["pswpout"],
                "memory_pressure",
            )
            require(worker.cpus and worker.cpus >= 2 and host["MemTotal"] >= 6 * GIB, "small_host")
            require(
                all(
                    type(getattr(worker, key)) is int and getattr(worker, key) >= 0
                    for key in ("memory_total", "memory_in_use", "memory_given", "disk", "disk_used")
                ),
                "missing_node_counters",
            )
            reserve = (2 if expected else 3) * GIB
            require(
                host["MemAvailable"] >= reserve
                and worker.memory_total - worker.memory_in_use >= reserve,
                "low_available_ram",
            )
            require(
                available >= 3 * GIB and worker.disk - worker.disk_used >= 3 * GIB, "low_disk_headroom"
            )
            return data

    def _call(self, item, action, perform):
        try:
            return perform()
        except virtax.VirtaxError as exc:
            if isinstance(exc.failure, virtax.NoRoom):
                item["refused"] = True
                self._event("provider_refusal", item, action=action, failure="NoRoom")
            raise

    def disk(self, role, seed=None):
        self.snapshot("before_disk")
        item = self._intent(role)
        if seed is not None:
            _ready(self._get(seed, "disk"))
        create = self.client.disk.copy if seed else self.client.disk.from_image
        self._allocate(
            item,
            "disk",
            lambda: create(seed["disk_id"] if seed else IMAGE, labels=item["labels"], tags=[TAG]),
        )
        disk = poll(lambda: _ready(self._get(item, "disk")), 120)
        self._event(
            "disk_ready",
            item,
            disk_id=disk.id,
            copied_from=seed and seed["disk_id"],
            image=IMAGE,
            architecture=disk.architecture,
        )
        return item

    def boot(self, item, job):
        require(job in ("urgent", "low"), "unexpected_workload")
        paced = re.fullmatch(r"(meter|mid|late|plain|near|edge)0[1-4]-" + job, item["role"])
        args = ["-u", "-c", self.source, self.trial, job]
        if paced:
            item["progress_mark"] = MARKS[paced[1]] if job == "low" else 0
            window = paced[1] in WINDOW_VARIANTS
            item["window"] = window
            args = [
                "-uS" if window else "-u",
                "-c",
                WINDOW_SOURCE if window else PACED_SOURCE,
                self.trial,
                job,
                str(item["progress_mark"]),
            ]
        self.snapshot("before_" + job)
        disk = _ready(self._get(item, "disk"))
        require("machine_id" not in item and "pending" not in item, "duplicate_launch")

        def create():
            item["dispatch_ns"] = time.monotonic_ns()
            return self.client.machine.create(
                virtax.FromOci(disk=disk.id),
                cpus=1,
                memory=GIB,
                command=[PYTHON],
                args=args,
                when_it_ends="stop",
                on=self.worker,
                labels=item["labels"],
                tags=[TAG],
            )

        self._allocate(item, "machine", lambda: self._call(item, "create", create))
        self.active = item
        if paced:
            with deadline(60):
                while True:
                    try:
                        vm = _running(self._machine())
                        break
                    except (Pending, virtax.Unavailable):
                        time.sleep(0.01 if window else 0.02)
        else:
            vm = poll(lambda: _running(self._machine()), 60)
        item["placed_ns"] = time.monotonic_ns()
        self._event(
            "running",
            item,
            machine_id=vm.id,
            worker_id=vm.on,
            dispatch_ns=item["dispatch_ns"],
            placed_ns=item["placed_ns"],
        )
        self.snapshot(job + "_placed", vm.id)
        if paced:
            return self.initial_fs(job, window=window)
        return self.read()

    def initial_fs(self, job, *, window=False):
        """Only an unpublished status file or a transient boot state can be retried."""
        start = time.monotonic()
        with deadline(15):
            while True:
                try:
                    return self.read_fs()
                except virtax.Missing as exc:
                    if not isinstance(exc.failure, virtax.NotFound) or exc.failure.path not in (
                        STATUS.encode(),
                        b"/tmp/intermission",
                    ):
                        raise
                except virtax.Conflict as exc:
                    if not isinstance(exc.failure, virtax.WrongPhase):
                        raise
                except (Pending, virtax.Unavailable):
                    pass
                if window and job == "low":
                    # Reading while the 192 MiB resident input is being generated
                    # competes with the single vCPU. Tighten near first publication.
                    time.sleep(0.12 if time.monotonic() - start < 1.25 else 0.016)
                else:
                    time.sleep(0.04 if job == "low" else 0.01)

    def preserve_base(self, low):
        """Request one owned Point. The original process continues on the same VM."""
        require(
            self.active is low
            and re.fullmatch(
                r"(?:pc(?:0[1-9]|1[0-2])|(?:both|early|mid|late|near|edge)0[1-4])-low", low["role"]
            ),
            "wrong_base",
        )
        with deadline(10):
            vm = _running(self._machine())
            self._get(low, "disk")
        item = self._intent(low["role"].removesuffix("-low") + "-base")
        item["origin"] = vm.id
        point = self._allocate(
            item,
            "point",
            lambda: self.client.machine.capture(vm.id, labels=item["labels"], tags=[TAG], wait=False),
        )
        require(not point.failed and not point.doubtful, "base_unusable")
        self._event(
            "capture_returned",
            item,
            point_id=point.id,
            machine_id=vm.id,
            ready_at_answer=item["ready_at_answer"],
        )
        return item

    def confirm_responsive(self, item, initial, *, direct=False):
        """Capture acceptance does not establish that the mailbox is available yet."""
        phase_conflicts = 0

        def probe():
            nonlocal phase_conflicts
            vm = self._machine()
            require(
                vm.id == item["origin"]
                and vm.wanted == "running"
                and vm.on == self.worker
                and not vm.called_off,
                "base_origin_changed",
            )
            _running(vm)
            try:
                # Same read-only mailbox path as the command helper. Do not repeat a write.
                report = self.read_fs() if direct else self.read()
            except virtax.Conflict as exc:
                if not isinstance(exc.failure, virtax.WrongPhase):
                    raise
                phase_conflicts += 1
                raise Pending("base_inside_unavailable") from None
            require(report == initial, "base_report_changed")
            return report

        if direct:
            with deadline(5):
                while True:
                    try:
                        report = probe()
                        break
                    except (Pending, virtax.Unavailable):
                        time.sleep(0.01)
        else:
            report = poll(probe, 5)
        self._event(
            "base_responsive",
            item,
            machine_id=item["origin"],
            point_id=item["point_id"],
            phase_conflicts=phase_conflicts,
            report=report,
            **({"transport": "sdk_fs"} if direct else {}),
        )

    def observe_base(self, item):
        # This single read is charged to the urgent path, even if still pending.
        with deadline(5):
            point = self._get(item, "point")
        require(
            not point.failed and not point.doubtful and (point.ready or not item["ready_at_answer"]),
            "base_unusable",
        )
        self._event(
            "base_observed", item, point_id=point.id, machine_id=item["origin"], ready=point.ready
        )

    def verify_base(self, item):
        with deadline(10):
            point = _ready(self._get(item, "point"))
            require(len(point.disks) == 1 and point.disks[0].name == "boot", "unexpected_base_layout")
            frozen = point.disks[0].disk
            require(frozen and frozen not in self.used, "base_disk_reused")
            self.used.add(frozen)
            item["frozen"] = frozen
            self._event(
                "base_verified",
                item,
                point_id=point.id,
                machine_id=item["origin"],
                ready=point.ready,
                frozen_boot=frozen,
            )

    def power(self, item, action):
        origin, target = {
            "stop": ("running", "stopped"),
            "start": ("stopped", "running"),
            "hibernate": ("running", "hibernated"),
            "wake": ("hibernated", "running"),
        }[action]
        with deadline(10):
            vm = self._get(item, "machine")
            self._get(item, "disk")
        require(
            vm.phase == vm.wanted == origin and (vm.on == self.worker) == (origin == "running"),
            "power_origin_mismatch",
        )
        self.active = item
        self._event("power_intent", item, action=action, machine_id=vm.id)
        measure = action == "hibernate" and re.fullmatch(
            r"(?:(?:io|pc)(?:0[1-9]|1[0-2])|(?:base|early|direct|both|meter|mid|late|plain|near|edge)0[1-4])-low",
            item["role"],
        )
        io = {"io_before": device_counters()} if measure else {}
        item["transition"] = target
        lost = False
        start = time.monotonic_ns()
        try:
            kwargs = {"force": True} if action == "stop" else {}
            with deadline(15):
                self._call(item, action, lambda: getattr(self.client.machine, action)(vm.id, **kwargs))
        except (virtax.Unavailable, TimeoutError):
            lost = True
        except virtax.VirtaxError:
            del item["transition"]
            raise
        settled = self._observe_power(item)
        end = time.monotonic_ns()
        if measure:
            io["io_after"] = device_counters()
            before, after = io["io_before"], io["io_after"]
            require(
                before["device"] == after["device"]
                and all(after[k] >= before[k] for k in ("read_sectors", "written_sectors")),
                "io_counter_reset",
            )
        self._event(
            "power_verified",
            item,
            action=action,
            machine_id=vm.id,
            phase=settled.phase,
            worker_id=settled.on,
            lost_reply=lost,
            start_ns=start,
            end_ns=end,
            **io,
        )
        return start, end

    def _observe_power(self, item):
        # Poll only reads. Bound the higher cadence to the latency-sensitive
        # interval, then back off for slow or ambiguous transitions.
        fast_until = time.monotonic() + 2.5
        interval = 0.005 if "progress_mark" in item else 0.02
        with deadline(60):
            while True:
                try:
                    return self._settled(item)
                except Pending:
                    time.sleep(interval if time.monotonic() < fast_until else 0.1)
                except virtax.Unavailable:
                    time.sleep(0.1)

    def _settled(self, item):
        vm = self._get(item, "machine")
        target = item["transition"]
        if vm.called_off:
            del item["transition"]
            raise ReviewRequired("transition_called_off")
        if not (
            vm.phase == vm.wanted == target and vm.on == (self.worker if target == "running" else None)
        ):
            raise Pending("power_transition")
        del item["transition"]
        return vm

    def _remove(self, item, kind, missing):
        resource = getattr(self.client, kind)
        key = item[kind + "_id"]
        require(kind + "_delete" not in item, "delete_already_requested")
        self._event("delete_intent", item, resource=kind, resource_id=key)
        item[kind + "_delete"] = True
        lost = False
        try:
            with deadline(10):
                deleted = resource.remove(key)
            if kind == "machine":
                require(deleted.left == (item["disk_id"],), "unexpected_detach")
            else:
                require(deleted == key, "unexpected_disk_removal")
        except (virtax.Unavailable, TimeoutError):
            lost = True

        def absent():
            if self._remaining(item, kind, missing) is not None:
                raise Pending("removal_unconfirmed")

        poll(absent, 10)
        self._event("removed", item, resource=kind, resource_id=key, lost_reply=lost)

    def release(self, item):
        """Unknown operations are observed only. Never repeat a delete after a missing reply."""
        with deadline(45):
            if "pending" in item:
                poll(lambda: self._lookup(item), 5)
            if "transition" in item:
                poll(lambda: self._settled(item), 5)
            if "point_id" in item and self._remaining(item, "point", virtax.NoSuchPoint):
                self._remove(item, "point", virtax.NoSuchPoint)
                if "frozen" in item:

                    def absent():
                        if any(d.id == item["frozen"] for d in self.client.disk.list(frozen=True)):
                            raise Pending("base_disk_still_visible")

                    poll(absent, 10)
            if "machine_id" in item:
                vm = self._remaining(item, "machine", virtax.NoSuchMachine)
                if vm is not None:
                    self._get(item, "disk")
                    if vm.phase == vm.wanted == "running":
                        self.power(item, "stop")
                    vm = self._get(item, "machine")
                    require(
                        vm.phase == vm.wanted
                        and vm.phase in ("hibernated", "stopped")
                        and vm.on is None,
                        "unsafe_release",
                    )
                    self._remove(item, "machine", virtax.NoSuchMachine)
            if "disk_id" in item and self._remaining(item, "disk", virtax.NoSuchDisk):
                free = self.client.disk.list(labels=item["labels"], unused=True, frozen=False)
                require([x.id for x in free] == [item["disk_id"]], "disk_in_use")
                self._check(item, "disk", free[0])
                self._remove(item, "disk", virtax.NoSuchDisk)
            del self.items[item["role"]]

    def close(self):
        if self.closed:
            return
        issues, remaining = [], None
        try:
            for item in reversed(list(self.items.values())):
                try:
                    self.release(item)
                except Exception as exc:
                    issues.append({"role": item["role"], "reason": type(exc).__name__})
            try:
                with deadline(10):
                    remaining = self._inventory()
                if self.used and not self.items:
                    self.snapshot("after_cleanup")
            except Exception as exc:
                issues.append({"role": "inventory", "reason": type(exc).__name__})
        finally:
            self.closed = True
            self.provider.close()
        verified = remaining is not None and not any(remaining.values()) and not issues
        self._event("cleanup", issues=issues, remaining=remaining, verified=verified)
        require(verified, "manual_cleanup_required")
