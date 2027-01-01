"""Bind a scoped Hub operation to the live Virtax SDK and its independently observed inventory."""

import re
import time
from dataclasses import asdict
from datetime import datetime

from ..hub_virtax import DISKS, HubVirtax, Intent, Placement, devices
from ..native import _ready, _running
from . import capacity, pressure
from .catalog import environment
from .identity import digest, require
from .lifecycle import point
from .runtime import Journal


class Runtime(HubVirtax):
    """A guest attests only volatile identity and disk markers. Application data may keep changing."""

    def _observe_guest(self, machine_id, challenge):
        return self._identity(self.guest(machine_id, "read", challenge))

    @staticmethod
    def _identity(data):
        require(isinstance(data, dict), 409, "identity", "Missing guest evidence")
        markers = data.get("markers")
        require(
            isinstance(markers, dict)
            and markers.keys() == DISKS
            and type(data.get("sync")) is bool
            and all(
                isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v)
                for v in [data.get("memory"), *markers.values()]
            )
            and len(set(markers.values())) == 3,
            409,
            "identity",
            "Invalid guest evidence",
        )
        return {k: data[k] for k in ("memory", "markers", "sync")}

    def _verify_seed(self, before):
        require(before["memory"] and before["markers"])

    @staticmethod
    def _hardware(snap, nets):
        def policy(egress):
            # The SDK returns bool or an ordered tuple of Rule and PortRange
            # dataclasses. Persist a stable comparison without retaining routes.
            if isinstance(egress, tuple):
                return digest([asdict(rule) for rule in egress])
            require(egress is None or type(egress) is bool)
            return egress

        return {
            "memory": snap.shape.memory,
            "cpus": snap.shape.cpus,
            "architecture": snap.needs.architecture,
            **(
                {"interrupt_controller": snap.needs.interrupt_controller}
                if snap.needs.interrupt_controller is not None
                else {}
            ),
            "nics": {name: [dev.network, policy(dev.egress)] for name, dev in nets.items()},
        }

    def _safe_point(self, p, row):
        snap, nets = super()._safe_point(p, row)
        hardware = self._hardware(snap, nets)
        require(row.setdefault("hardware", hardware) == hardware)
        return snap, nets

    def _verify_copy(self, original, restored, retained, cold):
        require(
            not cold
            and original == restored
            and original["markers"] == retained["evidence"]["markers"]
            and restored["sync"] == retained["evidence"]["sync"],
            409,
            "cold",
            "Unverified memory or disk set",
        )


class Detached(Runtime):
    """Restore from a sealed, independently inventoried source."""

    allow_sync = False

    def _safe_point(self, p, row):
        # Without a live source only the original challenge can verify the
        # resumed process. Reject an incomplete seal before copying any disk.
        challenge = row.get("challenge")
        require(
            isinstance(challenge, str) and re.fullmatch("[a-f0-9]{64}", challenge),
            409,
            "challenge",
            "Missing or invalid capture challenge",
        )
        identity = self._identity(row.get("evidence"))
        slot = row["resources"]["point"]
        snap = _ready(self.client.point.get(row["point_id"]))
        disks, nets = devices(snap.shape)
        require(
            snap.id == slot["id"] == row["point_id"]
            and snap.labels == slot["labels"]
            and snap.of == p.source_id == row["machine_id"]
            and snap.made.isoformat() == row["made"]
            and self._hardware(snap, nets) == row["hardware"]
            and disks == row["disks"]
            and (self.allow_sync or identity["sync"] is False)
            and len(snap.disks) == len(DISKS)
            and {d.name: d.disk for d in snap.disks} == row["frozen"]
            and row["frozen"].keys() == DISKS
            and len(set(row["frozen"].values())) == len(DISKS)
            and not set(row["frozen"].values()).intersection(disks.values()),
            409,
            "changed",
            "Retained hardware or disk set changed",
        )
        for name, key in row["frozen"].items():
            require(self._disk(key, True).size == row["sizes"][name])
        return snap, nets

    def _original_nics(self, p, row):
        return self._safe_point(p, self._point(row["point_id"]))[1]

    def _probe_pair(self, p, retained, clone):
        # The nonce lives in the controller journal, outside the captured guest.
        challenge = retained["challenge"]
        return challenge, retained["evidence"], self._observe_guest(clone, challenge)


class IncidentPoint(Detached):
    """The captured writer may already have been replaced. Never contact it."""

    allow_sync = True

    def _verify_source_sync(self, p, retained, challenge):
        # Recheck the immutable cut after detaching the isolated clone.
        # Recovery verifies protection of the current production writer.
        require(retained["evidence"]["sync"] is True and challenge == retained["challenge"])
        self._safe_point(p, retained)


def capture_history(db, snap):
    pid, origin = snap["project_id"], snap["environment_id"]
    capture_id = require(snap["manifest"].get("capture_id"), 409, "capture", "No capture journal")
    history = require(
        db.execute(
            """SELECT j.state FROM hub_external_state j JOIN hub_operation o
            ON j.project_id=o.project_id AND j.scope='virtax/' || o.id ||
              CASE WHEN o.kind='capture' THEN '' ELSE '/checkpoint' END
            WHERE o.project_id=%s AND o.id=%s AND o.environment_id=%s
            AND o.generation=%s AND o.status='completed'""",
            (pid, capture_id, origin, snap["generation"]),
        ).fetchone()
    )["state"]
    prior = history["points"][capture_id]
    require(
        prior["environment_id"] == origin
        and prior["generation"] == snap["generation"]
        and prior["point_id"] == snap["id"]
        and prior["status"] == "ready"
        and prior["frozen"] == snap["manifest"]["frozen"]
        and prior["disks"] == snap["manifest"]["disks"]
        and prior["evidence"]["memory"] == snap["manifest"]["memory"]
        and prior["host_id"] == snap["manifest"]["host"]
        and datetime.fromisoformat(prior["made"]) == snap["captured_at"]
    )
    return capture_id, history, prior


class Virtax:
    """One immutable capture journal is shared by many independent fork journals.

    placement(op,source_id,action) must return a fresh Placement and enforce a host slot
    at the destination. The control-plane process never receives a cluster client.
    """

    def __init__(self, database, client, placement, guest, *, ttl=900, workload_lookup=None):
        self.database, self.client = database, client
        self.placement, self.guest = placement, guest
        self.ttl, self.workload_lookup = ttl, workload_lookup

    def workspace_drivers(self, workloads, builder, tip):
        """Register one capture backend across base, planning, QA, review and recovery."""
        from .base import Publisher
        from .hibernate import STATES, Hibernate
        from .points import ENV_KINDS, Points

        points = Points(self.database, self, workloads)
        publisher = Publisher(builder, tip, platform=self)
        return {
            "base": publisher,
            "base_init": publisher,
            "capture": points,
            **dict.fromkeys(ENV_KINDS, points),
            **dict.fromkeys(STATES, Hibernate(self)),
        }

    def hosting_inventory(self, op, machine_id):
        """Resolve the production writer from independent SDK and placement reads."""
        require(op["kind"] in ("deploy", "capture", "recover") and machine_id)
        p = self.placement(op, machine_id, "hosting")
        require(
            isinstance(p, Placement)
            and p.source_id == machine_id
            and p.valid_until > time.time()
            and p.trial_id
            and p.source_worker
            and capacity._host(p.source_host)
        )
        machine = _running(self.client.machine.get(machine_id))
        owner = require(machine.labels.get("hub-op"))
        labels = {
            "relay-hub": p.trial_id,
            "hub-op": owner,
            "hub-project": op["project_id"],
            "hub-environment": op["environment_id"],
            "hub-generation": str(op["generation"]),
        }
        require(
            machine.id == machine_id
            and machine.on == p.source_worker
            and machine.labels.get("hub-role") == "source"
            and labels.items() <= machine.labels.items(),
            409,
            "ownership",
            "Production machine identity changed",
        )
        disks, _ = devices(machine.shape)
        for role, disk_id in disks.items():
            disk = _ready(self.client.disk.get(disk_id))
            require(
                disk.id == disk_id
                and disk.frozen is False
                and disk.labels.get("hub-role") == role
                and labels.items() <= disk.labels.items(),
                409,
                "ownership",
                "Production disk identity changed",
            )
        require(p.valid_until > time.time())
        return dict(
            vm=machine_id,
            disks=disks,
            host=p.source_host,
            worker=p.source_worker,
            reservation=p.trial_id,
            launch_id=owner,
        )

    def _bind(self, op, guard):
        pid, eid = op["project_id"], op["environment_id"]
        journal = Journal(self.database, op, "virtax/" + op["id"], guard)
        state = journal.state
        with self.database.connect() as db, db.transaction():
            origin = eid
            if op["kind"] != "capture":
                snap = point(db, pid, op["intent"]["point_id"])
                origin = snap["environment_id"]
                capture_id, history, prior = capture_history(db, snap)
                require(state.setdefault("points", {capture_id: prior}) == {capture_id: prior})
                require(state.setdefault("binding", history["binding"]) == history["binding"])
            source = environment(db, pid, origin, internal=True)
            if op["kind"] == "investigate" and (
                source["generation"] != snap["generation"]
                or source["revision_id"] != snap["revision_id"]
            ):
                require(
                    source["kind"] == "production"
                    and source["generation"] >= snap["generation"]
                    and prior["host_id"] == op["intent"]["production_host"]
                )
                runtime, intent = self._runtime(op, prior["machine_id"], journal, guard, detached=True)
                return runtime, intent, source
            if op["kind"] in ("restore", "resume", "preview_resume", "qa", "preview") and (
                op["kind"] in ("restore", "resume", "preview_resume")
                or source["generation"] != snap["generation"]
            ):
                require(
                    source["kind"] in ("task", "preview")
                    and source["revision_id"] == snap["revision_id"]
                    and source["generation"] >= snap["generation"]
                    and db.execute(
                        """SELECT 1 FROM hub_resource WHERE project_id=%s AND environment_id=%s
                        AND kind='vm' AND external_id=%s AND released_at IS NOT NULL""",
                        (pid, origin, prior["machine_id"]),
                    ).fetchone(),
                    409,
                    "source",
                    "Expected a released development machine",
                )
                runtime, intent = self._runtime(op, prior["machine_id"], journal, guard, detached=True)
                return runtime, intent, source
            machine = require(
                db.execute(
                    """SELECT external_id FROM hub_resource WHERE project_id=%s
                AND environment_id=%s AND generation=%s AND kind='vm' AND released_at IS NULL""",
                    (pid, origin, source["generation"]),
                ).fetchone(),
                409,
                "source",
                "No verified live machine",
            )["external_id"]
            if origin != eid:
                require(
                    machine == prior["machine_id"]
                    and source["generation"] == snap["generation"]
                    and source["revision_id"] == snap["revision_id"],
                    409,
                    "stale",
                    "Point origin changed",
                )
        if op["kind"] == "capture" and (allocation := source["observed"].get("allocation")):
            require(
                self.hosting_inventory(op, machine) == allocation,
                409,
                "ownership",
                "Capture source changed",
            )
        runtime, intent = self._runtime(op, machine, journal, guard)
        return runtime, intent, source

    def _runtime(self, op, machine, journal, guard, *, owner=None, detached=False):
        intent = Intent(
            op["id"], op["environment_id"], op["generation"], op["actor_id"], "guarded", machine
        )

        def admission(_, action):
            guard()
            placement = self.placement(op, machine, action)
            require(placement.source_id == machine)
            if op["kind"] == "investigate":
                require(
                    placement.target_worker == op["intent"]["node_id"]
                    and placement.source_host == op["intent"]["production_host"]
                    and capacity._host(placement.target_host) == op["intent"]["target_host"]
                )
            return placement

        if detached:
            runtime_type = IncidentPoint if op["kind"] == "investigate" else Detached
            return runtime_type(
                self.client, state=journal.state, guard=admission, journal=journal, guest=self.guest
            ), intent
        labels = self.client.machine.get(machine).labels
        role = require(labels.get("hub-role"))
        require(role in ("machine", "source", "northwind-source"))
        expected = {"hub-role": role}
        if owner is not None:
            expected["hub-op"] = owner
        runtime = Runtime(
            self.client,
            state=journal.state,
            guard=admission,
            journal=journal,
            guest=self.guest,
            source_labels=expected,
        )
        return runtime, intent

    def checkpoint(self, op, machine, guard=None, *, owner=None):
        """Capture the actual workspace before handoff. Without a guard, inspect only."""
        expected = {
            "base": {"development_base"},
            "base_init": {"development_base"},
            "fork": {"task"},
            "suspend": {"task"},
            "preview_suspend": {"preview"},
            "archive_freeze": {"task", "preview"},
        }
        require(op["kind"] in expected)
        with self.database.connect() as db, db.transaction():
            env = environment(db, op["project_id"], op["environment_id"], internal=True)
            require(env["kind"] in expected[op["kind"]] and env["generation"] == op["generation"])
        scope = "virtax/" + op["id"] + "/checkpoint"
        journal = Journal(self.database, op, scope, guard)
        runtime, intent = self._runtime(
            op,
            machine,
            journal,
            guard or (lambda: None),
            owner=owner or op["id"],
            detached=guard is None and op["kind"] in ("suspend", "preview_suspend"),
        )
        if guard is None:
            row = journal.state["points"].get(op["id"])
            if not row or row["status"] != "ready":
                return None
            runtime._safe_point(runtime._admit(intent, "readback"), row)
        else:
            row = runtime.capture(intent)
        require(row["machine_id"] == machine and row["operation_id"] == op["id"])
        if op["kind"] in ("suspend", "preview_suspend", "archive_freeze"):
            require(row["evidence"]["sync"] is False and row.get("hardware") and row.get("sizes"))
        result = self._captured(op, env, row)
        require(result["captured_at"] >= op["created_at"], 409, "stale", "Checkpoint predates operation")
        return result

    @staticmethod
    def _captured(op, source, row):
        require(
            row["generation"] == op["generation"]
            and row["status"] == "ready"
            and row["environment_id"] == source["id"]
            and row["host_id"]
        )
        manifest = dict(
            capture_id=op["id"],
            environment_id=source["id"],
            generation=row["generation"],
            revision_id=source["revision_id"],
            disks=row["disks"],
            frozen=row["frozen"],
            memory=row["evidence"]["memory"],
            ready=True,
            host=row["host_id"],
        )
        return dict(
            operation_id=op["id"],
            point_id=row["point_id"],
            manifest=manifest,
            captured_at=datetime.fromisoformat(row["made"]),
        )

    @staticmethod
    def _machine(op, row):
        require(
            row["operation_id"] == op["id"]
            and row["status"] == "active"
            and not row["cold"]
            and row["expires_at"] > time.time()
            and row["generation"] == op["generation"]
            and row["environment_id"] == op["environment_id"]
        )
        return dict(
            operation_id=op["id"],
            point_id=row["point_id"],
            environment_id=row["environment_id"],
            generation=row["generation"],
            machine_id=row["machine_id"],
            ready=True,
            isolated=True,
            production_access=False,
        )

    def capture(self, op, guard):
        runtime, intent, source = self._bind(op, guard)

        def authorize_cut():
            guard()
            pressure.before_cut(self.database, op)

        return self._captured(op, source, runtime.capture(intent, before_cut=authorize_cut))

    def fork(self, op, snapshot, guard):
        require(snapshot["id"] == op["intent"]["point_id"])
        runtime, intent, _ = self._bind(op, guard)
        placement = runtime._admit(intent, "reserve", target=True)
        expires = min(placement.valid_until, int(time.time()) + self.ttl)
        return self._machine(op, runtime.fork(intent, snapshot["id"], expires))

    def lookup(self, op):
        from .points import WORKLOADS

        # Never call the lab's automatic teardown on a lost reply.
        runtime, intent, source = self._bind(op, lambda: None)
        capture = op["kind"] == "capture"
        placement = runtime._admit(intent, "readback", target=not capture)
        if capture:
            row = runtime.state["points"].get(op["id"])
            if not row or row["status"] != "ready":
                return None
            runtime._safe_point(placement, row)
            return self._captured(op, source, row)
        row = runtime.state["environments"].get(op["environment_id"])
        if not row or row["status"] != "active":
            return None
        runtime._owned(row)
        runtime._check_clone(placement, row)
        result = self._machine(op, row)
        # Resume and archive restore only rehydrate a sealed VM. There is no
        # application run to look up after a lost acknowledgement.
        if op["kind"] in WORKLOADS and self.workload_lookup:
            result["workload"] = self.workload_lookup(op, row["machine_id"])
        return result
