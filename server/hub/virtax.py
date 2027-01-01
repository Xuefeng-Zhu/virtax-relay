"""Bind a scoped Hub operation to the live Virtax SDK and its independently observed inventory."""

import re
import time
from datetime import datetime

from ..hub_virtax import DISKS, HubVirtax, Intent
from .catalog import environment
from .identity import require
from .lifecycle import point
from .runtime import Journal


class Runtime(HubVirtax):
    """A guest attests only volatile identity and disk markers. Application data may keep changing."""

    def _observe_guest(self, machine_id, challenge):
        data = self.guest(machine_id, "read", challenge)
        markers = data.get("markers")
        require(
            isinstance(markers, dict)
            and markers.keys() == DISKS
            and len(set(markers.values())) == 3
            and type(data.get("sync")) is bool
            and all(
                isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v)
                for v in [data.get("memory"), *markers.values()]
            )
        )
        return {k: data[k] for k in ("memory", "markers", "sync")}

    def _verify_seed(self, before):
        require(before["memory"] and before["markers"])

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


class Virtax:
    """One immutable capture journal is shared by many independent fork journals.

    placement(op,source_id,action) must return a fresh Placement and enforce a host slot
    at the destination. The control-plane process never receives a cluster client.
    """

    def __init__(self, database, client, placement, guest, *, ttl=900, workload_lookup=None):
        self.database, self.client = database, client
        self.placement, self.guest = placement, guest
        self.ttl, self.workload_lookup = ttl, workload_lookup

    def _bind(self, op, guard):
        pid, eid = op["project_id"], op["environment_id"]
        journal = Journal(self.database, op, "virtax/" + op["id"], guard)
        state = journal.state
        with self.database.connect() as db, db.transaction():
            origin = eid
            if op["kind"] != "capture":
                snap = point(db, pid, op["intent"]["point_id"])
                origin = snap["environment_id"]
                capture_id = snap["manifest"]["capture_id"]
                history = require(
                    db.execute(
                        """SELECT state FROM hub_external_state
                    WHERE project_id=%s AND scope=%s""",
                        (pid, "virtax/" + capture_id),
                    ).fetchone()
                )["state"]
                prior = history["points"][capture_id]
                require(
                    prior["environment_id"] == origin
                    and prior["generation"] == snap["generation"]
                    and prior["point_id"] == snap["id"]
                    and prior["status"] == "ready"
                    and prior["frozen"] == snap["manifest"]["frozen"]
                )
                require(state.setdefault("points", {capture_id: prior}) == {capture_id: prior})
                require(state.setdefault("binding", history["binding"]) == history["binding"])
            source = environment(db, pid, origin, internal=True)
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
        intent = Intent(op["id"], eid, op["generation"], op["actor_id"], "guarded", machine)

        def admission(_, action):
            guard()
            placement = self.placement(op, machine, action)
            require(placement.source_id == machine)
            if op["kind"] == "investigate":
                require(
                    placement.target_worker == op["intent"]["node_id"]
                    and placement.source_host == op["intent"]["production_host"]
                )
            return placement

        labels = self.client.machine.get(machine).labels
        role = require(labels.get("hub-role"))
        require(role in ("machine", "source", "northwind-source"))
        runtime = Runtime(
            self.client,
            state=state,
            guard=admission,
            journal=journal,
            guest=self.guest,
            source_labels={"hub-role": role},
        )
        return runtime, intent, source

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
        return self._captured(op, source, runtime.capture(intent))

    def fork(self, op, snapshot, guard):
        require(snapshot["id"] == op["intent"]["point_id"])
        runtime, intent, _ = self._bind(op, guard)
        placement = runtime._admit(intent, "reserve", target=True)
        expires = min(placement.valid_until, int(time.time()) + self.ttl)
        return self._machine(op, runtime.fork(intent, snapshot["id"], expires))

    def lookup(self, op):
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
        if self.workload_lookup:
            result["workload"] = self.workload_lookup(op, row["machine_id"])
        return result
