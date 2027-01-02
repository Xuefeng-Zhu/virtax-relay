"""Start a bound Development Base with one private Virtax VM per generation.

ProjectBuilder supplies the verified release. Only Publisher may capture a Point.
The worker's provider supplies allocate(op, release, guard) -> machine_id, a
read-only attach(op, release, machine_id) -> HostManager runtime, and seed(host,
release, guard). Its trusted read_development(host, release) must independently
verify the dataset and credentials. Allocation and seeding must use the operation's
lease before each mutation. No guest gets control-plane credentials.
"""

import secrets
import time

from ..hub_build import revision
from ..hub_host import HostIntent, HostManager
from ..hub_virtax import DISKS, FENCES, Placement, devices
from ..native import _ready, _running
from . import capacity, sources
from .catalog import environment
from .identity import require
from .runtime import Journal, _deployed, check_allocation
from .virtax import Runtime


def ownership(op):
    """Apply to every writable disk, private network and machine at creation."""
    return {
        "hub-project": op["project_id"],
        "hub-environment": op["environment_id"],
        "hub-generation": str(op["generation"]),
        "hub-op": op["id"],
    }


def check_separation(placement, observed):
    """Enforce separation on both physical hosts and the cluster's worker names."""
    for field, value in (("host", placement.source_host), ("worker", placement.source_worker)):
        require(
            capacity._host(value)
            and capacity._host(value)
            not in {
                capacity._host(observed.get(field)),
                capacity._host(observed.get("allocation", {}).get(field)),
            },
            409,
            "placement",
            "Production host or worker cannot run a Development Base",
        )


def private_inventory(platform, op, mid):
    """Inspect a dedicated EFI guest, including exclusive disk and NIC attachment."""
    p = platform.placement(op, mid, "inspect")
    require(
        isinstance(p, Placement)
        and p.source_id == mid
        and p.trial_id
        and p.source_worker
        and capacity._host(p.source_host)
        and p.valid_until > time.time()
        and FENCES <= p.fences,
        409,
        "placement",
        "Missing private development reservation",
    )
    client = platform.client
    labels = ownership(op) | {"relay-hub": p.trial_id}
    machine = _running(client.machine.get(mid))
    require(
        machine.id == mid
        and machine.on == p.source_worker
        and machine.labels.get("hub-role") == "source"
        and labels.items() <= machine.labels.items()
        and [m.id for m in client.machine.list(labels={"hub-environment": op["environment_id"]})]
        == [mid]
        and not client.port.list(machine=mid),
        409,
        "ownership",
        "Expected one private Base VM",
    )
    disks, nets = devices(machine.shape)
    for role, did in disks.items():
        disk = _ready(client.disk.get(did))
        require(
            disk.id == did
            and disk.frozen is False
            and disk.labels.get("hub-role") == role
            and labels.items() <= disk.labels.items()
            and [m.id for m in client.machine.list(disk=did)] == [mid],
            409,
            "ownership",
            "Base disk ownership or attachment changed",
        )
    require(nets and nets.keys() == p.nics, 409, "network", "Unapproved Base network")
    for nic in nets.values():
        net = client.network.get(nic.network)
        require(
            nic.egress is False
            and net.id == nic.network
            and net.extern is None
            and labels.items() <= net.labels.items()
            and [m.id for m in client.machine.list(network=nic.network)] == [mid],
            409,
            "network",
            "Base network is not isolated",
        )
    require(p.valid_until > time.time(), 409, "placement", "Private reservation expired")
    return p, dict(
        vm=mid,
        launch_id=op["id"],
        host=p.source_host,
        worker=p.source_worker,
        reservation=p.trial_id,
        disks=disks,
        hardware=Runtime._hardware(machine, nets),
    )


def _allocation(platform, op, mid):
    p, allocation = private_inventory(platform, op, mid)
    with platform.database.connect() as db:
        check_allocation(db, op, allocation, fresh=True)
        observed = environment(db, op["project_id"])["observed"]
        check_separation(p, observed)
    require(p.valid_until > time.time(), 409, "placement", "Base reservation expired")
    return allocation


class ManagedBase:
    def __init__(self, platform, provider, *, seed_id, initialize_disks=None):
        require(isinstance(seed_id, str) and seed_id)
        require(initialize_disks is None or callable(initialize_disks))
        self.initialize_disks = initialize_disks
        self.platform, self.provider, self.seed_id = platform, provider, seed_id
        self.registry = sources.Registry(platform.database)

    def start(self, op, release, guard):
        require(callable(guard))

        def active():
            current = guard()
            require(current is not False, 409, "lease", "Base lease refused")
            return current

        return self._run(op, release, active)

    def lookup(self, op, release):
        return self._run(op, release, None)

    def _identity(self, mid, challenge):
        evidence = Runtime._identity(self.platform.guest(mid, "read", challenge))
        require(not evidence["sync"], 409, "isolation", "Base still has a synchronous receiver")
        return evidence

    def _run(self, op, release, guard):
        require(
            op["kind"] in ("base_init", "base")
            and op["intent"].get("base_inputs")
            and op["status"] == ("running" if guard else "held")
            and release == revision(release["services"]),
            409,
            "scope",
            "A bound Base operation is required",
        )
        self.registry(op)
        database = self.platform.database
        pid, eid, gen, oid = op["project_id"], op["environment_id"], op["generation"], op["id"]
        with database.connect() as db:
            env = environment(db, pid, eid)
            require(env["kind"] == "development_base" and env["status"] == "queued")
        plan = Journal(database, op, "base-build/" + oid, None).state
        require(
            plan.get("operation_id") == oid
            and plan.get("digest") == op["digest"]
            and plan.get("generation") == gen
            and plan.get("release") == release,
            409,
            "revision",
            "Unverified Base build",
        )
        journal = Journal(database, op, f"hosting/{eid}/{gen}", guard)
        state = journal.state
        intent = HostIntent(oid, pid, eid, gen, op["actor_id"], "guarded")
        binding = dict(operation=oid, digest=op["digest"], release=release["id"], seed=self.seed_id)
        if guard:
            require(journal.version is None, 409, "dispatched", "Base already dispatched")
            state["binding"] = binding
            journal(intent, "base.allocating", state)
            guard()
            mid = self.provider.allocate(op, release, guard)
            guard()
            state["allocation"] = _allocation(self.platform, op, mid)
        else:
            # There cannot be a sealed Point before the final verification.
            if state.get("verified") is not True:
                return None
            require(state["binding"] == binding and state["revision"] == release)
            mid = state["allocation"]["vm"]

        def permitted(*_):
            require(
                _allocation(self.platform, op, mid) == state["allocation"],
                409,
                "ownership",
                "Base allocation changed",
            )
            if guard:
                guard()
            else:
                self.registry(op)
            return True

        if guard:
            state["challenge"] = secrets.token_hex(32)
            expected = None
            if self.initialize_disks is not None:
                # Only a newly allocated, exclusively owned VM may receive fresh markers.
                expected = {role: secrets.token_hex(32) for role in DISKS}
                journal(intent, "base.preparing", state)
                permitted()
                self.initialize_disks(self.platform.client, mid, dict(expected))
                permitted()
            state["identity"] = self._identity(mid, state["challenge"])
            if expected is not None:
                require(
                    state["identity"]["markers"] == expected,
                    409,
                    "identity",
                    "Base disk initialization was not confirmed",
                )
            journal(intent, "base.allocated", state)
        permitted()
        runtime = self.provider.attach(op, release, mid)
        require(runtime.machine_id == mid and runtime.scope == (pid, eid, gen))
        host = HostManager(runtime, state=state, journal=journal, guard=permitted, verify=_deployed)
        if guard:
            host.ensure(intent, release)
            journal(intent, "base.seeding", state)
            permitted()
            self.provider.seed(runtime, release, permitted)
        actual = host.inspect(intent)
        proof = self.provider.read_development(runtime, release)
        require(
            isinstance(proof, dict)
            and proof.get("machine_id") == mid
            and proof.get("revision_id") == release["id"]
            and proof.get("seed") == self.seed_id
            and proof.get("synthetic_only") is True
            and proof.get("production_access") is False
            and proof.get("control_access") is False,
            409,
            "seed",
            "Unverified development data or access",
        )
        require(
            self._identity(mid, state["challenge"]) == state["identity"],
            409,
            "identity",
            "Base memory or disk markers changed",
        )
        permitted()
        if guard:
            state["verified"] = True
            journal(intent, "base.verified", state)
        return actual | dict(
            operation_id=oid,
            machine_id=mid,
            isolated=True,
            synthetic_only=proof["synthetic_only"],
            production_access=proof["production_access"],
        )
