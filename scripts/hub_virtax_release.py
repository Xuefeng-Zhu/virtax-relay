"""Owner-operated Northwind EFI trial. One approved private release, no production credentials.

The trusted placement provider supplies the physical reservation and pre-resume fences.
The worker never posts orders. Only the explicit lab operator can exercise the fixture.
"""

from time import monotonic
from types import SimpleNamespace

from scripts.hub_virtax_base_guest import release_lab
from scripts.hub_virtax_managed import Guest, scope
from server.hub import monitor, operations
from server.hub.catalog import environment, service
from server.hub.identity import digest, grant, require
from server.hub.lifecycle import epoch
from server.hub.managed_base import private_inventory
from server.hub.points import Points
from server.hub.runtime import Hosting, Journal, _manifest, check_allocation
from server.hub.virtax import Runtime, capture_history
from server.provider import Pending


def _sample(host, *, allow_empty=False):
    """Only accept complete, settled lab cases. No provider-supplied severity or scope."""
    release = host.spec["release"]
    result = host.call("lab-diagnose")
    require(isinstance(result, dict))
    if allow_empty and result == dict(
        revision_id=release["id"], api_image=release["services"]["api"]["image"], orders=[]
    ):
        return None
    ids, clock, ttl = (result.get(k) for k in ("orders", "clock_ms", "ttl_ms"))
    require(
        ids in ([1105], [1105, 1106, 1107])
        and all(type(i) is int for i in ids)
        and isinstance(ttl, dict)
        and ttl.keys() == {"status", "dead"}
        and all(type(v) is int and -1 <= v < 1 << 63 for v in ttl.values())
        and type(clock) is int
        and 0 < clock < 1 << 63
    )
    data = dict(
        postgres={str(i): "incompatible" for i in ids},
        redis={str(i): "pending" for i in ids},
        pending=ids,
        clock_ms=clock,
        ttl_ms=ttl,
    )
    expected = dict(
        data, orders=ids, revision_id=release["id"], api_image=release["services"]["api"]["image"]
    )
    require(digest(result) == digest(expected), 409, "sample", "Unexpected order observation")
    return dict(data, revision=release["id"])


class ReleaseLab(Points):
    """Bind Hosting, the order collector and the Points worker to the same release."""

    def __init__(self, platform, machine_id, spec, owner, service_id):
        require(release_lab(spec) and machine_id)
        super().__init__(platform.database, platform, self)
        self.source = Guest(platform.client, machine_id, spec)
        self.owner, self.service_id = owner, service_id
        pid, eid, generation = self.source.scope
        self.launch = dict(
            kind="deploy",
            id=spec["operation"],
            project_id=pid,
            environment_id=eid,
            generation=generation,
        )
        self.rid = "rev_" + digest([pid, digest(spec["release"])])

    def drivers(self):
        def attach(target, operation):
            require(target == self.source.scope and operation == self.launch["id"])
            return self.source

        return dict(
            deploy=Hosting(self.database, attach, inventory=self._inventory),
            capture=self,
            investigate=self,
        )

    def _inventory(self, op, mid):
        require(
            all(op[k] == v for k, v in self.launch.items())
            and mid == self.source.machine_id
            and digest(self.source.spec) == self.source.binding
        )
        placement, private = private_inventory(self.platform, op, mid)
        require(placement.nics == {"lan"})
        actual = self.platform.hosting_inventory(op, mid)
        require(private == dict(actual, hardware=private["hardware"]))
        return actual

    def _writer(self, db):
        pid, eid, generation = self.source.scope
        access = grant(db, self.owner, pid, "owner")
        gate = epoch(db, pid, "capture")
        env = environment(db, pid, lock=True)
        require(
            env["id"] == eid
            and env["status"] == "ready"
            and env["generation"] == generation
            and env["revision_id"] == self.rid
            and service(db, pid, self.service_id)["name"] == "api"
            and _manifest(db, pid, self.rid) == self.source.spec["release"]
        )
        allocation = require(env["observed"].get("allocation"))
        check_allocation(db, self.launch, allocation, fresh=False)
        return access, gate, allocation

    def _read_source(self, *, allow_empty=False):
        with self.database.connect() as db, db.transaction():
            binding = self._writer(db)
        allocation = binding[2]
        require(self._inventory(self.launch, self.source.machine_id) == allocation)
        sample = _sample(self.source, allow_empty=allow_empty)
        require(self._inventory(self.launch, self.source.machine_id) == allocation)
        return binding, sample

    def _key(self, order):
        return "efi-" + digest([self.source.binding, self.service_id, order])

    def watch(self, stop, *, timeout=300):
        """Poll the single-case guest on a collector worker, independently of recovery."""
        end = monotonic() + timeout
        while not stop.is_set() and monotonic() < end:
            try:
                iid = self.observe()
            except (Pending, TimeoutError):
                # No usable sample yet. Only reads may repeat.
                iid = None
            if iid:
                with self.database.connect() as db:
                    active = db.execute(
                        """SELECT 1 FROM hub_incident WHERE id=%s AND project_id=%s
                           AND status<>'closed' AND severity IN ('P0','P1')""",
                        (iid, self.launch["project_id"]),
                    ).fetchone()
                if active:
                    return iid
            stop.wait(1)
        if not stop.is_set():
            raise TimeoutError("No severe order incident observed")
        return None

    def _episode(self, db, iid, sample):
        pid, eid, generation = self.source.scope
        row = require(
            db.execute(
                """SELECT internal FROM hub_incident WHERE id=%s AND project_id=%s AND environment_id=%s
               AND service_id=%s AND incident_version=%s AND status<>'closed' FOR SHARE""",
                (iid, pid, eid, self.service_id, self.rid),
            ).fetchone()
        )["internal"]
        require(
            row["kind"] == "missing_order"
            and row["production_generation"] == generation
            and sample["pending"]
            and sample["revision"] == self.source.spec["release"]["id"]
            and all(self._key(i) in row["events"] for i in sample["pending"]),
            409,
            "episode",
            "Unrelated incident or order observation",
        )

    def observe(self):
        """One terminal dead letter per order. Re-reading cannot inflate severity."""
        binding, sample = self._read_source(allow_empty=True)
        pid, eid, generation = self.source.scope
        with self.database.connect() as db, db.transaction():
            require(binding == self._writer(db))
            if sample is None:
                return None
            now = monitor._seconds(db)
            incidents = set()
            for order in sample["pending"]:
                key = self._key(order)
                prior = db.execute(
                    "SELECT incident_id FROM hub_observation WHERE project_id=%s AND event_id=%s",
                    (pid, key),
                ).fetchone()
                if prior:
                    incidents.add(prior["incident_id"])
                    continue
                signal = dict(
                    project_id=pid,
                    environment_id=eid,
                    service_id=self.service_id,
                    deployment_id=self.rid,
                    generation=generation,
                    id=key,
                    at=now,
                    kind="missing_order",
                    object_id=str(order),
                )
                incidents.add(operations.observe(db, pid, signal))
            require(len(incidents) == 1)
            return incidents.pop()

    def apply(self, op, guard):
        require(op["project_id"] == self.launch["project_id"] and op["actor_id"] == self.owner)
        if op["kind"] == "capture":
            require(scope(op) == self.source.scope and op["intent"]["revision_id"] == self.rid)
            iid = require(op["intent"].get("incident_id"))
            guard()
            binding, sample = self._read_source()
            with self.database.connect() as db, db.transaction():
                require(binding == self._writer(db))
                self._episode(db, iid, sample)
            journal = Journal(self.database, op, "release-sample/" + op["id"], guard)
            require(journal.version is None)
            journal(
                SimpleNamespace(operation_id=op["id"]),
                "release.sample",
                dict(incident_id=iid, binding=self.source.binding, sample=sample),
            )
        else:
            self._sealed(op)
        return super().apply(op, guard)

    def _sealed(self, op):
        """Reject another launch or an unrelated Point before allocating a clone."""
        require(op["kind"] == "investigate" and digest(self.source.spec) == self.source.binding)
        info = op["intent"]
        with self.database.connect() as db, db.transaction():
            _, snap = self._context(db, op)
            capture, _, prior = capture_history(db, snap)
            require(
                scope(snap) == self.source.scope
                and snap["revision_id"] == self.rid
                and prior["machine_id"] == self.source.machine_id
                and prior["evidence"]["sync"] is False
            )
            row = require(
                db.execute(
                    """SELECT j.state FROM hub_external_state j JOIN hub_investigation_pin p
                   ON p.point_id=%s AND p.owner_id=%s AND p.kind='additional'
                   WHERE j.project_id=%s AND j.scope=%s FOR SHARE OF j""",
                    (
                        info["point_id"],
                        info["incident_id"],
                        op["project_id"],
                        "release-sample/" + capture,
                    ),
                ).fetchone()
            )["state"]
            require(row["binding"] == self.source.binding and row["incident_id"] == info["incident_id"])
            self._episode(db, info["incident_id"], row["sample"])
            return row["sample"], prior

    def lookup(self, op):
        """A lost investigation reply permits reinspection of the existing clone only."""
        require(op["project_id"] == self.launch["project_id"] and op["actor_id"] == self.owner)
        if op["kind"] == "capture":
            require(scope(op) == self.source.scope and op["intent"]["revision_id"] == self.rid)
            return super().lookup(op)
        self._sealed(op)
        env, _ = self._read(op)
        result = self.platform.lookup(op)
        if result is None:
            return None
        clone = self._machine(op, env, result)
        return self._finish(op, env, clone, self.diagnose(op, clone, lambda: None))

    def diagnose(self, op, clone, guard):
        """Compare independent console readings and SDK identities with the sealed cut."""
        info = op["intent"]
        guard()
        require(op["kind"] == "investigate" and clone != self.source.machine_id)
        runtime, intent, _ = self.platform._bind(op, guard)
        sample, retained = self._sealed(op)
        require(runtime._point(info["point_id"]) == retained)
        row = runtime.state["environments"][op["environment_id"]]

        def verify():
            p = runtime._admit(intent, "readback", target=True)
            runtime._safe_point(p, retained)
            runtime._check_clone(p, row)
            require(self.platform._machine(op, row)["machine_id"] == clone)
            return p

        placement = verify()
        guest = Guest(self.platform.client, clone, self.source.spec)
        copy = _sample(guest)
        identity = Runtime._identity(self.platform.guest(clone, "read", retained["challenge"]))
        require(identity == retained["evidence"] and placement == verify())
        require(self._sealed(op) == (sample, retained))
        before = dict(
            sample,
            point_id=info["point_id"],
            memory=retained["evidence"]["memory"],
            disks=retained["evidence"]["markers"],
            protected=True,
            verified=True,
            ready=True,
            connections=[],
        )
        after = dict(
            copy,
            point_id=info["point_id"],
            machine_id=clone,
            memory=identity["memory"],
            disks=identity["markers"],
            isolated=True,
            egress_denied=True,
            diagnostics=True,
            source_readonly=True,
            production_credentials_blocked=True,
            blocked_connections=[],
        )
        node = dict(
            id=placement.target_worker,
            host=placement.target_host,
            pool="development",
            isolated=True,
            production=False,
        )
        return before, after, node
