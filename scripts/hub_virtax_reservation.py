"""Read a dedicated, privately approved three-host Azure EFI reservation.

On the private controller, sample read_hosts(root) in an independent loop. Pin
the operator-approved hosts and successful source-to-target restore pair from
that boot. Recheck the permit on every read_evidence() call, including its
scope (project, environment, generation, launch operation), Placement, tested
pair and all external fences. Return Evidence with the latest completed host
sample, keeping its original timestamp. Never mint approval from the sample.

    reservation = AzureReservation(client, launch, placement, hosts, read_evidence)
    platform = Virtax(database, client, reservation, runtime_guest(client))

Here hosts is a mapping from ctl-0, worker-0 and worker-1 to approved AzureHost
records. Return Evidence(scope, permission, tested_pair, latest_sample) where
permission is the current unbound Placement (source_id="") and tested_pair is
the ordered pair of AzureHost records for a successful disposable restore.
ReleaseLauncher checks space before and after upload. The lab uses a 6 GiB
memory margin at dispatch and 6 GiB above the SDK reserve at capture and fork.

Use reservation.nodes as the controller telemetry's nodes callback. Keep the
exclusive operator reservation, ReleaseLauncher lease, SDK timeouts, and an
independent SnapshotHealth storage-engine observer. Worker counters cannot
prove writable segments or replace the operator's isolation checks.
"""

import hashlib
import ipaddress
import json
import re
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from scripts.hub_capture_health import _storage
from scripts.hub_virtax_allocate import NEEDS
from scripts.hub_virtax_lab import PRIVATE, check
from server.hub.managed_base import ownership
from server.hub_virtax import FENCES, Placement, check_target, devices, require
from server.native import _running
from server.provider import Pending, ReviewRequired

CONTROL = "ctl-0"
WORKERS = ("worker-0", "worker-1")
NAMES = (CONTROL, *WORKERS)
FORK = {
    "reserve",
    "fork",
    "create-boot",
    "create-postgres",
    "create-redis",
    "create-nic-lan",
    "create-machine",
}
MAX_AGE = 10
HEADROOM = 6 << 30


@dataclass(frozen=True)
class AzureHost:
    region: str
    zone: str
    address: str
    identity_sha256: str
    boot_sha256: str
    cpu_sha256: str


@dataclass(frozen=True)
class Sample:
    observed_at: int
    deadline: int
    hosts: dict[str, AzureHost]
    available_kib: dict[str, int]


@dataclass(frozen=True)
class Evidence:
    scope: tuple[str, str, int, str]
    placement: Placement
    tested_pair: tuple[AzureHost, AzureHost]
    sample: Sample


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def read_hosts(root):
    """Use the existing lab's pinned SSH wrappers and Azure placement manifest."""
    root = Path(root).resolve()
    observed_at = int(time.time())
    layout = json.loads((root / "relay-layout.json").read_text())
    check(layout)
    placement = json.loads((root / "placement.json").read_text())

    def read(i):
        row = placement[f"relay{i}"]
        # No operator secrets, cloud credentials or guest-supplied data.
        output = subprocess.check_output(
            [
                str(root / "bin" / "ssh"),
                f"relay{i}",
                'echo "$SSH_CONNECTION" && sudo -n cat /sys/class/dmi/id/product_uuid '
                "&& cat /proc/sys/kernel/random/boot_id && grep '^MemAvailable:' /proc/meminfo "
                "&& grep -E '^(vendor_id|model name|microcode|flags)[[:space:]]*:' /proc/cpuinfo",
            ],
            env={"PATH": "/usr/bin:/bin"},
            text=True,
            timeout=8,
        )
        connection, dmi, boot, memory, *cpu = output.splitlines()
        _, _, address, _ = connection.split()
        identity = _digest(str(uuid.UUID(dmi)))
        capacity = re.fullmatch(r"MemAvailable:\s+(\d+) kB", memory)
        require(
            address == layout["addresses"][i]
            and identity == layout["subjects"][i] == row["vm_id_sha256"]
            and uuid.UUID(dmi).int
            and uuid.UUID(boot).int
            and capacity
            and {"model name", "vendor_id", "flags"} <= {line.partition(":")[0].strip() for line in cpu},
            "Unverified Azure host",
        )
        require(type(row["zone"]) in (str, int), "Invalid zone")
        host = AzureHost(
            row["region"],
            str(row["zone"]),
            address,
            identity,
            _digest(str(uuid.UUID(boot))),
            _digest("\n".join(cpu)),
        )
        return host, int(capacity[1])

    with ThreadPoolExecutor(max_workers=3) as pool:
        hosts, memory = zip(*pool.map(read, range(3)), strict=True)
    return Sample(observed_at, layout["deadline"], dict(zip(NAMES, hosts)), dict(zip(NAMES, memory)))


def _name(x):
    return isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", x)


def _valid_host(h):
    try:
        address = ipaddress.IPv4Address(h.address)
    except ipaddress.AddressValueError:
        return False
    return (
        _name(h.region)
        and isinstance(h.zone, str)
        and re.fullmatch("[1-9][0-9]*", h.zone)
        and h.address == str(address)
        and any(address in subnet for subnet in PRIVATE)
        and address not in ipaddress.ip_network("10.64.0.0/10")
        and all(
            isinstance(d, str) and re.fullmatch("[a-f0-9]{64}", d)
            for d in (h.identity_sha256, h.boot_sha256, h.cpu_sha256)
        )
    )


def _valid(p):
    return (
        isinstance(p, Placement)
        and _name(p.trial_id)
        and p.source_id == ""
        and {p.source_worker, p.target_worker} == set(WORKERS)
        and type(p.slots) is int
        and p.slots == 1
        and type(p.valid_until) is int
        and p.valid_until > time.time()
        and isinstance(p.fences, frozenset)
        and FENCES <= p.fences
        and isinstance(p.nics, frozenset)
        and p.nics == {"lan"}
    )


class AzureReservation:
    """One source and one isolated investigation slot for a single launch."""

    def __init__(self, client, launch, placement, hosts, read_evidence):
        pid, eid, gen, oid = (launch[k] for k in ("project_id", "environment_id", "generation", "id"))
        require(
            launch["kind"] == "deploy"
            and all(map(_name, (pid, eid, oid)))
            and type(gen) is int
            and gen > 0
            and _valid(placement)
            and set(hosts) == set(NAMES)
            and all(isinstance(h, AzureHost) and _valid_host(h) for h in hosts.values()),
            "Missing release reservation",
        )
        self.hosts = dict(hosts)
        source, target = (hosts[k] for k in (placement.source_worker, placement.target_worker))
        require(
            len({h.region for h in hosts.values()}) == 1
            and all(
                len({getattr(h, field) for h in hosts.values()}) == 3
                for field in ("identity_sha256", "boot_sha256", "zone", "address")
            )
            and source.identity_sha256 == placement.source_host
            and target.identity_sha256 == placement.target_host,
            "Expected disjoint Azure hosts",
        )
        self.scope = pid, eid, gen, oid
        self.labels = ownership(launch) | {"relay-hub": placement.trial_id}
        self.client, self.p, self.read_evidence = client, placement, read_evidence
        self.pair = source, target

    def _proof(self):
        proof = self.read_evidence()
        require(
            isinstance(proof, Evidence)
            and proof.scope == self.scope
            and type(proof.scope[2]) is int
            and _valid(proof.placement)
            and proof.placement == self.p
            and proof.tested_pair == self.pair
            and isinstance(proof.sample, Sample)
            and proof.sample.hosts == self.hosts
            and type(proof.sample.deadline) is int
            and proof.sample.deadline >= self.p.valid_until,
            "Release permit, restore direction or Azure identities changed",
        )
        return proof.sample

    def _members(self):
        result = self.client.cluster.nodes()
        (control,) = result.controls
        workers = {w.name: w for w in result.members}
        require(
            control.kind == "control"
            and control.name == result.leader == CONTROL
            and not control.held
            and str(control.at) == self.hosts[CONTROL].address
            and len(result.members) == 2
            and set(workers) == set(WORKERS),
            "Unexpected cluster topology",
        )
        for key, worker in workers.items():
            check_target(worker, NEEDS, key)
            require(
                str(worker.at) == self.hosts[key].address
                and type(worker.cpus) is int
                and worker.cpus >= 2,
                "Wrong worker or CPU capacity",
            )
        return workers

    def _capacity(self, worker, sample, *, disk):
        total, used, given = worker.memory_total, worker.memory_in_use, worker.memory_given
        available = sample.available_kib[worker.name]
        require(
            all(type(v) is int and v >= 0 for v in (total, used, given, available))
            and min(total - max(used, given), available * 1024) >= HEADROOM,
            "Worker memory pressure",
        )
        if disk:
            room, reserve = _storage(self.client.cluster.pool(), worker.name)
            require(room - reserve >= HEADROOM, "Insufficient worker storage")

    def _active(self, mid, *, allocating, investigation):
        """Count even pending starts. Stopped, detached inventory may be retained."""
        p = self.p
        require(not self.client.port.list(), "Public port in private lab")
        active = [
            m
            for m in self.client.machine.list()
            if m.phase != "stopped" or m.wanted != "stopped" or m.on or m.moving or m.arriving
        ]
        require(len(active) <= (1 if allocating else 2), "Busy lab")
        source = clone = None
        attached = set()
        for m in active:
            _running(m)
            role = m.labels.get("hub-role")
            if role == "base-uploader":
                require(
                    allocating
                    and m.on == p.source_worker
                    and m.labels == self.labels | {"hub-role": role}
                    and m.shape.kind == "oci"
                    and m.needs == NEEDS,
                    "Unexpected upload helper",
                )
                continue
            disks, nets = devices(m.shape)
            require(
                m.needs == NEEDS
                and m.shape.cpus == 2
                and m.shape.memory == 2 << 30
                and nets.keys() == p.nics
                and nets["lan"].egress is False,
                "Invalid EFI guest",
            )
            lan = self.client.network.get(nets["lan"].network)
            resources = {m.id, lan.id, *disks.values()}
            require(
                lan.id == nets["lan"].network and lan.extern is None and attached.isdisjoint(resources),
                "Shared or routed release inventory",
            )
            attached.update(resources)
            if role == "source":
                require(
                    source is None
                    and m.on == p.source_worker
                    and m.labels == self.labels | {"hub-role": role},
                    "Foreign release",
                )
                source = m.id
            else:
                require(
                    clone is None
                    and m.on == p.target_worker
                    and role == "machine"
                    and m.labels.keys() == {"relay-hub", "hub-role", "hub-op"}
                    and m.labels["relay-hub"] == p.trial_id
                    and m.labels["hub-op"] != self.scope[3]
                    and _name(m.labels.get("hub-op")),
                    "Unexpected target guest",
                )
                clone = m.labels["hub-op"]
        require(allocating or (source and (mid is None or source == mid)), "Changed release VM")
        require(not allocating or not clone, "Busy release reservation")
        require(not investigation or not clone or clone == investigation, "Another investigation")
        return clone

    def _observe(self, mid, action, investigation=None):
        p = self.p
        try:
            sample = self._proof()
            members = self._members()
            clone = self._active(mid, allocating=action == "allocate", investigation=investigation)
            if action in FORK or action == "nodes":
                require(not clone, "Target already occupied")
                self._capacity(members[p.target_worker], sample, disk=True)
            elif action in {"allocate", "capture", "create-point"}:
                self._capacity(members[p.source_worker], sample, disk=action != "allocate")
            now = time.time()
            require(
                type(sample.observed_at) is int
                and 0 <= now - sample.observed_at <= MAX_AGE
                and now < p.valid_until,
                "Expired host evidence",
            )
            # capacity.activate checks this same lease after the clone has booted.
            # Every SDK guard takes a new reading within MAX_AGE during that lease.
            return p.valid_until
        except (
            AttributeError,
            KeyError,
            TypeError,
            ValueError,
            OSError,
            subprocess.SubprocessError,
        ) as exc:
            raise ReviewRequired("Missing or invalid reservation evidence") from exc

    def nodes(self, pid):
        """Report just the vacant target. The Hub subtracts its pending reservations."""
        if pid != self.scope[0]:
            return []
        try:
            end = self._observe(None, "nodes")
        except (Pending, ReviewRequired):
            return []
        return [
            dict(
                id=self.p.target_worker,
                host=self.p.target_host,
                pool="development",
                healthy=True,
                isolated=True,
                production=False,
                valid_until=end,
                free=1,
                tasks=[],
            )
        ]

    def __call__(self, op, mid, action):
        pid, eid, gen, oid = self.scope
        kind = op.get("kind")
        require(
            op.get("project_id") == pid and type(op.get("generation")) is int and op["generation"] > 0,
            "Wrong reservation scope",
        )
        investigation = None
        if kind == "investigate":
            info = op["intent"]
            investigation = op["id"]
            require(
                _name(investigation)
                and _name(op["environment_id"])
                and op["environment_id"] != eid
                and info["production_host"] == self.p.source_host
                and info["target_host"] == self.p.target_host
                and info["node_id"] == self.p.target_worker
                and action in FORK | {"readback", "verify-clone"},
                "Wrong investigation placement",
            )
        else:
            require(
                op.get("environment_id") == eid
                and op["generation"] == gen
                and (
                    (
                        kind == "deploy"
                        and op.get("id") == oid
                        and action in {"allocate", "inspect", "hosting"}
                    )
                    or (
                        kind == "capture"
                        and action in {"hosting", "capture", "create-point", "readback"}
                    )
                ),
                "Wrong release operation",
            )
        require(mid == "" if action == "allocate" else bool(mid), "Missing or unexpected machine")
        self._observe(mid, action, investigation)
        return replace(self.p, source_id=mid)
