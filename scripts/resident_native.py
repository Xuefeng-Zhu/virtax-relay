"""Single-server execution for the resident trial. Run on the controller's main thread.

The caller supplies a trusted, self-contained guest program and a durable event
journal. No shell, host environment, model credentials or NIC enter the machine.
"""

import json
import os
import re
import signal
import time
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

import virtax

from server.native import IMAGE, PYTHON, NativeProvider, _boot, _owned, _ready, _running
from server.provider import Pending, ReviewRequired

# A cold OCI boot from a copied Point cannot recover the original guest's page
# cache. Flush the directory entries created by the agent's atomic renames too.
_SYNC = """import os
directory = os.open('/relay-task', os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(directory)
finally:
    os.close(directory)
os.sync()
"""

_READ = """import sys
with open('/relay-task/status.json', 'rb') as f:
    sys.stdout.buffer.write(f.read(262145))
"""

# An atomic no-replace rename on the Linux guest. The same-directory hard-link
# fallback also publishes the entire file atomically and refuses an occupied slot.
_DELIVER = """import ctypes, errno, os, sys, tempfile
from pathlib import Path
data = sys.stdin.buffer.read(4097)
if not 0 < len(data) <= 4096:
    sys.exit(2)
target = Path('/relay-task/input.json')
with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
    f.write(data)
    f.flush()
    os.fsync(f.fileno())
libc = ctypes.CDLL(None, use_errno=True)
try:
    if hasattr(libc, 'renameat2'):
        if libc.renameat2(-100, os.fsencode(f.name), -100, os.fsencode(target), 1):
            sys.exit(17 if ctypes.get_errno() == errno.EEXIST else 2)
    else:
        os.link(f.name, target)
except FileExistsError:
    sys.exit(17)
finally:
    Path(f.name).unlink(missing_ok=True)
"""


def require(ok, reason):
    if not ok:
        raise ReviewRequired(reason)


@contextmanager
def deadline(seconds):
    """Bound the synchronous SDK calls without extending an outer trial alarm."""

    def expired(*_):
        raise TimeoutError("Resident SDK deadline exceeded")

    start = time.monotonic()
    left, repeat = signal.getitimer(signal.ITIMER_REAL)
    if left and left <= seconds:
        yield
        return
    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if left:
            signal.setitimer(signal.ITIMER_REAL, max(0.001, left - (time.monotonic() - start)), repeat)


def poll(observe, seconds=30):
    with deadline(seconds):
        while True:
            try:
                return observe()
            except (Pending, virtax.Unavailable):
                time.sleep(0.1)


def _check_public(data):
    proof = os.environ.get("VIRTAX_API_KEY")
    require(not proof or proof not in data, "Controller proof forbidden in guest data")


class Native:
    def __init__(self, guest_source: str, trial: str, journal):
        require(re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", trial), "Invalid trial ID")
        require(
            0 < len(guest_source.encode()) <= 65536 and "\0" not in guest_source,
            "Invalid resident source",
        )
        _check_public(trial)
        _check_public(guest_source)
        self.source, self.trial, self.journal = guest_source, trial, journal
        self.items = {}
        self.active = None
        self.closed = False
        self.provider = NativeProvider()
        self.client = self.provider.client
        try:
            require(
                self.provider.endpoint.startswith("one-server:") and virtax.__version__ == "0.1.25",
                "Resident trial requires a local one-server installation and SDK 0.1.25",
            )
            with deadline(15):
                self.provider._verify_topology("start", {})
                require(not any(self._inventory().values()), "Trial already has resources")
        except BaseException:
            self.provider.close()
            raise

    def _inventory(self):
        labels = {"relay-run": self.trial}
        return {
            name: [obj.id for obj in getattr(self.client, name).list(labels=labels)]
            for name in ("machine", "disk", "point")
        }

    def _event(self, kind, item=None, **fields):
        if item:
            fields.update(role=item["role"], operation_id=item["labels"]["relay-op"])
        self.journal(dict(kind=kind, trial=self.trial, **fields))

    def _intent(self, role):
        require(not self.closed and role not in self.items, "Trial step already issued")
        labels = {"relay-run": self.trial, "relay-op": "op_" + uuid4().hex, "relay-kind": role}
        item = self.items[role] = dict(role=role, labels=labels)
        return item

    def _check(self, item, resource, obj):
        labels = item["labels"]
        _owned(obj, self.trial, labels["relay-op"])
        require(all(obj.labels.get(k) == v for k, v in labels.items()), "Resource labels changed")
        require(obj.id and obj.id == item.get(resource + "_id", obj.id), "Resource ID changed")
        if resource == "machine":
            require(_boot(obj) == item["disk_id"], "Unexpected boot disk")
        elif resource == "disk":
            require(not obj.frozen, "Expected a writable disk")
        elif resource == "point":
            require(obj.of == item["origin"], "Unexpected Point origin")
        return obj

    def _get(self, item, resource):
        obj = getattr(self.client, resource).get(item[resource + "_id"])
        return self._check(item, resource, obj)

    def _adopt(self, item, obj, recovered):
        resource = item["pending"]
        self._check(item, resource, obj)
        key = resource + "_id"
        require(all(old.get(key) != obj.id for old in self.items.values()), "Reused allocation")
        item[key] = obj.id
        if resource == "point":
            item["ready_at_answer"] = None if recovered else obj.ready
        del item["pending"]
        self._event("allocated", item, resource=resource, recovered=recovered, **{key: obj.id})
        return obj

    def _lookup(self, item):
        resource = item["pending"]
        filters = {"frozen": False} if resource == "disk" else {}
        matches = getattr(self.client, resource).list(labels=item["labels"], **filters)
        if not matches:
            raise Pending("Allocation not yet visible")
        require(len(matches) == 1, "Ambiguous allocation inventory")
        return self._adopt(item, matches[0], True)

    def _allocate(self, item, resource, create):
        self._event("allocation_intent", item, resource=resource)
        item["pending"] = resource
        try:
            with deadline(30):
                obj = create()
        except (virtax.Unavailable, TimeoutError):
            # An empty list is never permission to repeat the write.
            return poll(lambda: self._lookup(item), 10)
        except virtax.VirtaxError as exc:
            # Definitive rejection. A detached disk may still need cleanup.
            del item["pending"]
            raise ReviewRequired(type(exc.failure).__name__) from None
        return self._adopt(item, obj, False)

    def _point(self):
        require("point_id" in self.items.get("capture", {}), "No captured Point")
        item = self.items["capture"]
        point = _ready(self._get(item, "point"))
        require(len(point.disks) == 1 and point.disks[0].name == "boot", "Unexpected Point layout")
        frozen = point.disks[0].disk
        require(frozen and item.setdefault("frozen", frozen) == frozen, "Point boot disk changed")
        return point

    def _start(self, role):
        if role != "launch":
            require("frozen" in self.items.get("capture", {}), "No verified Point")
        item = self._intent(role)
        labels = item["labels"]
        if role == "launch":
            self._allocate(item, "disk", lambda: self.client.disk.from_image(IMAGE, labels=labels))
        else:
            point = poll(self._point)
            labels["relay-point"] = point.id
            frozen = point.disks[0].disk
            self._event("copy_intent", item, point_id=point.id, frozen_boot=frozen)
            self._allocate(item, "disk", lambda: self.client.disk.copy(frozen, labels=labels))
            require(item["disk_id"] != frozen, "Copy returned the frozen disk")
        disk = poll(lambda: _ready(self._get(item, "disk")), 120)
        self._event("disk_ready", item, disk_id=disk.id, ready=disk.ready)
        options = {}
        if role == "restore":
            start = virtax.FromPoint(point=point.id, disk=disk.id)
            self._event("restore_intent", item, disk_id=disk.id, point_id=point.id)
        else:
            start = virtax.FromOci(disk=disk.id)
            options.update(
                command=[PYTHON], args=["-u", "-c", self.source, self.trial], when_it_ends="stop"
            )
            self._event("fresh_launch_intent", item, disk_id=disk.id, image=IMAGE)
        self._allocate(
            item, "machine", lambda: self.client.machine.create(start, labels=labels, **options)
        )
        vm = poll(lambda: _running(self._get(item, "machine")), 90)
        self.active = item
        self._event(
            "machine_ready", item, machine_id=vm.id, disk_id=disk.id, worker_id=vm.on, phase=vm.phase
        )
        return vm.id

    def launch(self):
        return self._start("launch")

    def restore(self):
        return self._start("restore")

    def restart(self):
        return self._start("restart")

    def select(self, machine_id):
        require(machine_id and not self.closed, "No active trial")
        matches = [item for item in self.items.values() if item.get("machine_id") == machine_id]
        require(len(matches) == 1, "Machine does not belong to this trial")
        item = matches[0]
        with deadline(10):
            self._get(item, "machine")
            self._get(item, "disk")
        self.active = item

    def _machine(self):
        require(self.active and not self.closed, "No active resident")
        return self._get(self.active, "machine")

    def capture(self):
        vm = poll(lambda: _running(self._machine()))
        item = self._intent("capture")
        item["origin"] = vm.id
        self._event("capture_intent", item, machine_id=vm.id, worker_id=vm.on)
        with deadline(10):
            code, _ = self._exec(_SYNC)
        require(code == 0, "Guest workspace sync unconfirmed")
        self._event("workspace_synced", item, machine_id=vm.id)
        started = time.monotonic()
        self._allocate(item, "point", lambda: self.client.machine.capture(vm.id, labels=item["labels"]))
        point = poll(self._point, 120)
        self._event(
            "point_ready",
            item,
            point_id=point.id,
            machine_id=vm.id,
            frozen_boot=item["frozen"],
            ready=point.ready,
            ready_at_answer=item["ready_at_answer"],
            request_to_verified_shared_ready_ms=round((time.monotonic() - started) * 1000, 2),
            local_usable_ms=None,
            local_usable_note="SDK exposes no separate local-ready flag",
        )
        return point.id

    def _asleep(self):
        vm = self._machine()
        if vm.called_off and vm.called_off.doing == "hibernation":
            raise ReviewRequired("Hibernation was called off")
        if vm.phase == vm.wanted == "hibernated" and vm.on is None and not vm.arriving and not vm.moving:
            return vm
        raise Pending("Waiting for hibernation")

    def _power(self, action):
        sleeping = action == "hibernate"

        def running():
            vm = self._machine()
            if vm.phase == vm.wanted == "hibernated":
                raise Pending("Waiting for wake")
            return _running(vm)

        vm = poll(running if sleeping else self._asleep)
        self._event(action + "_intent", self.active, machine_id=vm.id, worker_id=vm.on)
        try:
            with deadline(15):
                getattr(self.client.machine, action)(vm.id)
        except (virtax.Unavailable, TimeoutError):
            pass  # Observe the same ID. Never repeat a power request on a lost reply.
        settled = poll(self._asleep if sleeping else running, 90)
        self._event(
            "hibernated" if sleeping else "awake",
            self.active,
            machine_id=settled.id,
            worker_id=settled.on,
            phase=settled.phase,
        )

    def hibernate(self):
        self._power("hibernate")

    def wake(self):
        self._power("wake")

    def _exec(self, script, payload=None):
        vm = _running(self._machine())
        output, code = bytearray(), None
        with self.client.inside.exec(vm.id, [PYTHON, "-c", script], timeout=timedelta(seconds=5)) as cmd:
            if payload is not None:
                cmd.send(virtax.Chunk(bytes=payload))
            cmd.end()
            for event in cmd:
                if isinstance(event, virtax.Output):
                    output.extend(event.bytes)
                    require(len(output) <= 262144, "Oversized resident report")
                elif isinstance(event, virtax.Exited):
                    code = event.code
        return code, output

    def read(self):
        def report():
            code, output = self._exec(_READ)
            if code != 0:
                raise Pending("Resident status unavailable")
            try:
                value = json.loads(output)
            except ValueError:
                raise Pending("Unreadable resident status") from None
            require(isinstance(value, dict) and value.get("trial") == self.trial, "Foreign status")
            return value

        return poll(report, 15)

    def deliver(self, message: dict):
        require(isinstance(message, dict), "Expected a mailbox object")
        require(message.get("trial", self.trial) == self.trial, "Foreign mailbox message")
        data = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        _check_public(data)
        payload = data.encode()
        require(len(payload) <= 4096, "Message exceeds 4 KiB")
        with deadline(10):
            code, _ = self._exec(_DELIVER, payload)
        require(code != 17, "Mailbox already occupied")
        require(code == 0, "Mailbox delivery unconfirmed")

    def _remaining(self, item, resource, missing):
        # After a lost delete reply the object may already be absent. Only an
        # explicit, type-matched absence can advance cleanup to the next ID.
        try:
            return self._get(item, resource)
        except virtax.Missing as error:
            if not isinstance(error.failure, missing):
                raise
            return None

    def _release(self, item):
        if "pending" in item:
            self._lookup(item)
        args = dict(run_id=self.trial, owner_op_id=item["labels"]["relay-op"])
        if "point_id" in item:
            if self._remaining(item, "point", virtax.NoSuchPoint):
                self.provider._destroy(dict(args, point_id=item["point_id"]))
        elif "disk_id" in item:
            vm = "machine_id" in item and self._remaining(item, "machine", virtax.NoSuchMachine)
            disk = self._remaining(item, "disk", virtax.NoSuchDisk)
            if vm:
                require(disk, "Machine lost its tracked boot disk")
                if vm.wanted != vm.phase and vm.wanted != "stopped":
                    raise Pending("Waiting for transition before release")
                self.provider._destroy(dict(args, machine_id=vm.id, disk_id=disk.id))
            elif disk:
                free = self.client.disk.list(labels=item["labels"], unused=True, frozen=False)
                require([obj.id for obj in free] == [disk.id], "Unconfirmed detached disk")
                require(self.client.disk.remove(disk.id) == disk.id, "Unexpected disk removal")
        else:
            return
        self._event("released", item, **{k: v for k, v in item.items() if k.endswith("_id")})

    def close(self):
        if self.closed:
            return
        self.closed = True
        issues, remaining = [], None
        try:
            for role in ("restart", "restore", "launch", "capture"):
                if role in self.items:
                    try:
                        poll(lambda: self._release(self.items[role]), 25)
                    except Exception as exc:
                        issues.append(dict(role=role, error=type(exc).__name__))
            try:
                remaining = poll(self._inventory, 15)
            except Exception as exc:
                issues.append(dict(role="inventory", error=type(exc).__name__))
        finally:
            self.provider.close()
        verified = remaining is not None and not any(remaining.values()) and not issues
        self._event("cleanup", remaining=remaining, issues=issues, verified=verified)
        require(verified, "Resident cleanup requires review")
