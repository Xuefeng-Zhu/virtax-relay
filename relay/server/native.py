"""Virtax 0.1.25 adapter. Only the controller holds the SDK client and proof."""

import json
import os
import platform
import re
import subprocess
import time
from datetime import timedelta
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

import virtax

from . import workload
from .provider import Pending, ReviewRequired

IMAGE = "docker.io/library/python:3.12-slim"
PYTHON = "/usr/local/bin/python"
SCRIPT = "/opt/relay/workload.py"


def _bootstrap(task="duration") -> str:
    if task not in ("duration", "fee"):
        raise ValueError("Unknown task")
    # /tmp is tmpfs in an OCI machine. Put the artifact on the boot disk.
    source = Path(__file__).with_name("workload.py").read_bytes()
    return f"""import os, pathlib, sys
script = pathlib.Path({SCRIPT!r})
script.parent.mkdir(exist_ok=True)
script.write_bytes({source!r})
os.execv(sys.executable, [sys.executable, str(script), 'serve', '--task', {task!r}])
"""


def _owned(resource, run_id, operation_id=None):
    owner = resource.labels.get("relay-op")
    if (
        resource.labels.get("relay-run") != run_id
        or not owner
        or (operation_id and owner != operation_id)
    ):
        raise ReviewRequired(f"Ownership mismatch for {resource.id}")
    return resource


def _boot(machine):
    devices = machine.shape.devices
    if len(devices) != 1 or not isinstance(devices[0], virtax.BlockDevice) or devices[0].name != "boot":
        raise ReviewRequired(f"Unexpected devices on {machine.id}")
    return devices[0].disk


def _ready(item):
    if item.failed or item.doubtful or getattr(item, "lost", None):
        raise ReviewRequired(f"Unusable or doubtful storage {item.id}")
    if not item.ready:
        raise Pending(f"Waiting for storage {item.id}")
    return item


def _running(machine):
    if machine.wanted != "running" or (machine.called_off and machine.called_off.doing == "start"):
        raise ReviewRequired(f"Start interrupted or superseded for {machine.id}")
    if machine.phase != "running" or not machine.on or machine.arriving or machine.moving:
        raise Pending(f"Waiting for {machine.id} to settle")
    return machine


def _observe(resource, get, verify, timeout=5):
    """Poll by immutable ID briefly so normal starts don't pay a full worker retry."""
    deadline = time.monotonic() + timeout
    interval = 0.025
    while True:
        try:
            return verify(resource)
        except Pending:
            if time.monotonic() >= deadline:
                raise
        time.sleep(interval)
        interval = min(interval * 2, 0.5)
        resource = get(resource.id)


def _ip(*args):
    # Do not pass the controller's credentials to host utilities.
    return json.loads(
        subprocess.run(
            ["ip", "-j", "-4", *args],
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
            timeout=3,
        ).stdout
    )


def _require_local_address(address):
    try:
        ip = IPv4Address(address)
        if str(ip) != address or not any(
            ip in IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ):
            raise ValueError
        assigned = any(
            entry["local"] == address
            for interface in _ip("address", "show")
            for entry in interface["addr_info"]
        )
        (route,) = _ip("route", "get", address)
        if (
            not assigned
            or route["type"] != "local"
            or route["dev"] != "lo"
            or route["dst"] != address
            or "gateway" in route
            or "via" in route
        ):
            raise ValueError
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise ValueError(
            "Local control requires an assigned private IPv4 with a local route on lo"
        ) from None


def _proxy_enabled():
    return any(
        value and name.lower() in {"grpc_proxy", "http_proxy", "https_proxy", "all_proxy"}
        for name, value in os.environ.items()
    )


def configuration():
    api = os.getenv("VIRTAX_API", "")
    host = api.removeprefix("https://")
    single = os.getenv("RELAY_ONE_SERVER_ID")
    cluster = os.getenv("RELAY_CLUSTER_ID")
    if host == api and (single or cluster):
        if single and cluster:
            raise ValueError("Choose either RELAY_ONE_SERVER_ID or RELAY_CLUSTER_ID")
        installation = single or cluster
        proof = os.getenv("VIRTAX_API_KEY", "").strip()
        if (
            not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{7,127}", installation)
            or not proof
            or installation == proof
        ):
            raise ValueError("Local control requires a nonsecret installation ID and VIRTAX_API_KEY")
        if platform.system() != "Linux" or virtax.__version__ != "0.1.25" or _proxy_enabled():
            raise ValueError("Local control requires Linux, Virtax SDK 0.1.25 and no proxy settings")
        _require_local_address(api)
        mode = "one-server" if single else "cluster"
        return f"{mode}:{installation}@{api}"
    if (
        host == api
        or len(host) > 253
        or "." not in host
        or host.split(".")[-1].isdigit()
        or any(
            not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
            for part in host.split(".")
        )
        or not os.getenv("VIRTAX_API_KEY", "").strip()
    ):
        raise ValueError("Native mode requires HTTPS VIRTAX_API (DNS name only) and VIRTAX_API_KEY")
    return api.lower()


def _pin_control(client, address):
    # SDK 0.1.25 follows advertised leaders on open and reconnect. It has no
    # public opt-out. Restrict this client's wire only, including future dials.
    from virtax._dial import dialing

    wire = client._wire
    dial = wire._channel_to

    def pinned(candidate):
        if candidate != address or dialing.port != 7400 or _proxy_enabled():
            raise ReviewRequired("Local control destination changed")
        return dial(candidate)

    wire._find_leader = lambda: None
    wire._channel_to = pinned


class NativeProvider:
    def __init__(self):
        self.endpoint = configuration()
        self._local = self.endpoint.partition("@")[2]
        self.client = virtax.Client(self._local or self.endpoint, proof=os.environ["VIRTAX_API_KEY"])
        if self._local:
            _pin_control(self.client, self._local)

    def _verify_topology(self, kind, args):
        nodes = self.client.cluster.nodes()
        workers = [node.name for node in nodes.members if node.kind == "worker"]
        if len(nodes.controls) != 1 or not nodes.leader or nodes.controls[0].name != nodes.leader:
            raise ReviewRequired("Local control requires a single elected control")
        if self.endpoint.startswith("one-server:"):
            if len(workers) != 1:
                raise ReviewRequired("One-server mode requires one worker")
            if kind == "move":
                raise ReviewRequired("One-server mode cannot move machines")
        elif len(set(workers)) < 2:
            raise ReviewRequired("Local multi-server mode requires at least two workers")
        elif kind == "move" and args.get("worker_id") not in workers:
            raise ReviewRequired("Move target is not a member of this cluster")
        if nodes.controls[0].at != self._local:
            try:
                _require_local_address(nodes.controls[0].at)
            except ValueError:
                raise ReviewRequired("Advertised control is not local to this server") from None

    def close(self):
        self.client.close()

    def apply(self, kind: str, op_id: str, args: dict, *, recover: bool, record=None) -> dict:
        run = args["run_id"]
        if not run or not op_id:
            raise ReviewRequired("Missing run or operation ID")
        labels = {"relay-run": run, "relay-op": op_id, "relay-kind": kind}
        if record is None:

            def record(_observation):
                return None

        try:
            if self._local:
                self._verify_topology(kind, args)
            if kind in ("start", "fork", "restore"):
                return self._create(labels, args, recover, record)
            if kind == "destroy":
                return self._destroy(args)
            if kind == "checkpoint":
                return self._capture(labels, args, recover, record)
            machine = self._machine(args)
            if kind in ("hibernate", "wake"):
                return self._power(machine, kind, args, recover)
            if kind == "move":
                return self._move(machine, args, recover)
            _running(machine)
            if kind == "inspect":
                return {"worker_id": machine.on, "state": self._guest(machine)}
            if kind == "mutate":
                strategy = args["strategy"]
                if strategy.startswith("fee:"):
                    try:
                        workload.validate_fee(strategy[4:])
                    except ValueError:
                        raise ReviewRequired("Invalid fee expression") from None
                elif strategy not in ("baseline", "quick", "robust"):
                    raise ReviewRequired("Unknown strategy")
                state = self._guest(machine, "status" if recover else strategy)
                if state["strategy"] != strategy:
                    raise ReviewRequired(f"Mutation unconfirmed on {machine.id}")
                return {"state": state, "worker_id": machine.on}
            raise ReviewRequired("Unknown native operation")
        except virtax.Unavailable as error:
            # Never expose provider diagnostics, tokens, or arbitrary guest output.
            raise Pending(f"Check {op_id} after {type(error.failure).__name__}") from None
        except virtax.VirtaxError as error:
            raise ReviewRequired(f"Check {op_id} after {type(error.failure).__name__}") from None

    def _machine(self, args):
        machine = _owned(
            self.client.machine.get(args["machine_id"]), args["run_id"], args.get("owner_op_id")
        )
        if machine.id != args["machine_id"] or (
            args.get("disk_id") and _boot(machine) != args["disk_id"]
        ):
            raise ReviewRequired("Unexpected machine or boot disk")
        return machine

    def _create(self, labels, args, recover, record):
        client = self.client
        run, owner = args["run_id"], labels["relay-op"]
        point_id = args.get("point_id")
        if labels["relay-kind"] == "start":
            if "point_id" in args:
                raise ReviewRequired("Cold start cannot take a Point")
        elif not isinstance(point_id, str) or not point_id.strip():
            raise ReviewRequired("Fork and restore require an exact Point ID")
        if point_id:
            labels["relay-point"] = point_id
        machines = client.machine.list(labels=labels)
        disks = client.disk.list(labels=labels, frozen=False)
        if len(machines) > 1 or len(disks) > 1:
            raise ReviewRequired(f"Ambiguous inventory for {owner}")

        # Only a committed, pre-dispatch disk stage proves we have not yet
        # asked for the VM. Missing resources in an inventory never prove it.
        prior = args.get("allocation") or {}
        fresh = not recover and not machines and not disks
        if fresh:
            if point_id:
                point = _ready(_owned(client.point.get(point_id), run, args.get("point_owner")))
                if len(point.disks) != 1 or point.disks[0].name != "boot":
                    raise ReviewRequired(f"Unsupported disk layout for {point.id}")
                disk = client.disk.copy(point.disks[0].disk, labels=labels)
            else:
                disk = client.disk.from_image(IMAGE, labels=labels)
        elif disks:
            disk = disks[0]
        else:
            seen = machines[0].id if machines else "none visible"
            raise Pending(f"Check create {owner} ({seen})")

        _owned(disk, run, owner)
        if disk.frozen or prior.get("disk_id", disk.id) != disk.id:
            raise ReviewRequired(f"Unexpected boot disk for {owner}")
        if fresh:
            record({"disk_id": disk.id, "disk_intent": True})
        elif not machines and not (prior.get("disk_intent") and not prior.get("machine_requested")):
            raise Pending(f"Check create {owner} ({disk.id})")

        def remember(machine):
            _owned(machine, run, owner)
            if _boot(machine) != disk.id:
                raise ReviewRequired(f"Boot mismatch for {machine.id} and {disk.id}")
            record({"machine_id": machine.id, "disk_id": disk.id, "machine_requested": True})

        if machines:
            machine = machines[0]
            remember(machine)
        disk = _observe(disk, client.disk.get, _ready, timeout=0 if recover else 120)
        _owned(disk, run, owner)
        if not machines:
            # This synchronous barrier must commit before we send create.
            record({"disk_id": disk.id, "machine_requested": True})
            try:
                if point_id:
                    start = virtax.FromPoint(point=point_id, disk=disk.id)
                    machine = client.machine.create(start, labels=labels)
                else:
                    machine = client.machine.create(
                        virtax.FromOci(disk=disk.id),
                        labels=labels,
                        command=[PYTHON],
                        args=["-c", _bootstrap(args.get("task", "duration"))],
                        when_it_ends="stop",
                    )
            except virtax.Unavailable:
                raise Pending(f"Check create {owner} with disk {disk.id}") from None
            except virtax.VirtaxError as error:
                raise ReviewRequired(f"{type(error.failure).__name__} with disk {disk.id}") from None
            remember(machine)

        def observe(placed):
            _owned(placed, run, owner)
            if placed.id != machine.id or _boot(placed) != disk.id:
                raise ReviewRequired("Machine changed while waiting for readiness")
            return {
                "machine_id": placed.id,
                "worker_id": placed.on,
                "disk_id": disk.id,
                "architecture": disk.architecture,
                "image": IMAGE if not point_id else None,
                "state": self._guest(_running(placed)),
            }

        return _observe(machine, client.machine.get, observe, timeout=0 if recover else 5)

    def _capture(self, labels, args, recover, record):
        machine_id = args["machine_id"]
        points = self.client.point.list(labels=labels)
        if len(points) > 1:
            raise ReviewRequired(f"Ambiguous capture for {labels['relay-op']}")
        if points:
            point = points[0]
        elif recover:
            raise Pending(f"Check capture {labels['relay-op']} on {machine_id}")
        else:
            _boot(_running(self._machine(args)))
            point = self.client.machine.capture(machine_id, labels=labels)
        _owned(point, args["run_id"], labels["relay-op"])
        if point.of != machine_id:
            raise ReviewRequired(f"Wrong source machine for {point.id}")
        record({"point_id": point.id})
        point = _observe(point, self.client.point.get, _ready, timeout=0 if recover else 5)
        return {"point_id": point.id}

    def _power(self, machine, kind, args, recover):
        run, owner = args["run_id"], args["owner_op_id"]
        mid, disk = args["machine_id"], args["disk_id"]

        def check(item):
            _owned(item, run, owner)
            if item.id != mid or _boot(item) != disk:
                raise ReviewRequired(f"Unexpected machine or boot disk for {mid}")

        def verify(item):
            check(item)
            if kind == "hibernate":
                if item.called_off and item.called_off.doing == "hibernation":
                    raise ReviewRequired(f"Hibernation aborted for {item.id}")
                if (
                    item.wanted == "hibernated"
                    and item.phase == "hibernated"
                    and item.on is None
                    and not item.arriving
                    and not item.moving
                ):
                    return {"phase": "hibernated", "machine_id": item.id, "worker_id": None}
                raise Pending(f"Waiting for hibernation of {item.id}")
            if kind == "wake":
                if item.called_off and item.called_off.doing == "start":
                    raise ReviewRequired(f"Wake aborted for {item.id}")
                if item.wanted == "hibernated" and item.phase == "hibernated":
                    raise Pending(f"Waiting for wake of {mid}")
                _running(item)
                return {
                    "phase": "running",
                    "machine_id": item.id,
                    "worker_id": item.on,
                    "state": self._guest(item),
                }
            raise ReviewRequired(f"Unknown power transition for {item.id}")

        if not owner or not disk:
            raise ReviewRequired("Missing owner or boot disk")
        check(machine)
        if kind not in ("hibernate", "wake"):
            raise ReviewRequired(f"Unknown power transition for {machine.id}")
        if not recover:
            if kind == "hibernate":
                self.client.machine.hibernate(_running(machine))
            else:
                if (
                    machine.phase != "hibernated"
                    or machine.wanted != "hibernated"
                    or machine.on is not None
                    or machine.arriving
                    or machine.moving
                ):
                    raise ReviewRequired("Wake requires a settled hibernated machine")
                self.client.machine.wake(machine)
        if recover:
            return verify(machine)
        return _observe(self.client.machine.get(mid), self.client.machine.get, verify)

    def _move(self, machine, args, recover):
        source, target = args["source_worker_id"], args["worker_id"]
        if not source or not target or source == target:
            raise ReviewRequired("Move requires a distinct source and destination")
        if not recover:
            if _running(machine).on != source:
                raise ReviewRequired(f"Unexpected source for {machine.id}")
            self.client.machine.move(machine, to=target)
        placed = _running(self._machine(args))
        if placed.called_off and placed.called_off.doing == "move":
            if not recover and placed.called_off == machine.called_off:
                raise Pending(f"Waiting for fresh placement for {placed.id}")
            raise ReviewRequired(f"Move called off for {placed.id}")
        if placed.on != target:
            if placed.on != source:
                raise ReviewRequired(f"Move called off or superseded for {placed.id} on {placed.on}")
            raise Pending(f"Awaiting placement for {placed.id}")
        return {
            "machine_id": placed.id,
            "worker_id": placed.on,
            "state": self._guest(placed),
            "safe_to_drain": False,
        }

    def _guest(self, machine, action="status"):
        output = bytearray()
        code = None
        argv = [PYTHON, SCRIPT, action]
        with self.client.inside.exec(machine, argv, timeout=timedelta(seconds=15)) as command:
            command.end()
            for event in command:
                if isinstance(event, virtax.Output):
                    output.extend(event.bytes)
                    if len(output) > 65536:
                        raise ReviewRequired(f"Oversized evidence on {machine.id}")
                elif isinstance(event, virtax.Exited):
                    code = event.code
        if code == workload.INVALID_ARTIFACT:
            raise ReviewRequired(f"Resident rejected the file on {machine.id}")
        if code != 0:
            raise Pending(f"Guest evidence unavailable on {machine.id}")
        try:
            state = json.loads(output)
            # Reject unknown fields and content before returning guest-controlled data.
            if (
                not re.fullmatch("[0-9a-f]{32}", state["marker"])
                or type(state["progress"]) is not int
                or state["progress"] < 1
                or not workload.same_state(state, workload.execute(state["strategy"], state))
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ReviewRequired(f"Invalid guest evidence on {machine.id}") from None
        return state

    def _destroy(self, args):
        client, run, owner = self.client, args["run_id"], args.get("owner_op_id")
        if not owner:
            raise ReviewRequired("Missing resource creation operation ID")
        if args.get("point_id"):
            point_id = args["point_id"]
            try:
                _owned(client.point.get(point_id), run, owner)
                client.point.remove(point_id)
            except virtax.Missing as error:
                if not isinstance(error.failure, virtax.NoSuchPoint):
                    raise
            return {}
        machine_id, disk_id = args["machine_id"], args.get("disk_id")
        if not disk_id:
            raise ReviewRequired(f"Need exact boot disk ID for {machine_id}")
        try:
            machine = _owned(client.machine.get(machine_id), run, owner)
        except virtax.Missing as error:
            if not isinstance(error.failure, virtax.NoSuchMachine):
                raise
            machine = None
        try:
            disk = _owned(client.disk.get(disk_id), run, owner)
        except virtax.Missing as error:
            if machine is None and isinstance(error.failure, virtax.NoSuchDisk):
                return {}
            raise
        if disk.frozen:
            raise ReviewRequired(f"Refusing frozen disk {disk_id}")
        if machine:
            if _boot(machine) != disk_id:
                raise ReviewRequired(f"Ownership mismatch for {machine_id} and {disk_id}")
            if machine.moving or machine.arriving:
                raise ReviewRequired(f"Refusing cleanup during move of {machine_id}")
            if machine.phase != machine.wanted and machine.wanted != "stopped":
                raise ReviewRequired("Refusing cleanup during a machine transition")
            # The 0.1.25 test control retains the last worker on Stop.
            # Both phase and wanted must agree before removal.
            if machine.phase == "hibernated" and (
                machine.phase != machine.wanted or machine.on is not None
            ):
                raise ReviewRequired("Machine still has a placement or transition")
            if machine.phase not in ("stopped", "hibernated"):
                if machine.wanted != "stopped":
                    client.machine.stop(machine_id, force=True)
                settled = self._machine(args)
                if (
                    settled.phase != "stopped"
                    or settled.wanted != "stopped"
                    or settled.arriving
                    or settled.moving
                ):
                    raise Pending(f"Waiting for stop of {machine_id}")
            removed = client.machine.remove(machine_id)
            if removed.left != (disk_id,):
                raise ReviewRequired(f"Unexpected detached disks for {machine_id}")
        client.disk.remove(disk_id)
        return {}
