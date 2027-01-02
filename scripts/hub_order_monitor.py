"""Read-only order discovery for the approved, disposable Northwind Docker release."""

from scripts.hub_order_impact import OrderImpact, _order
from server.hub import monitor, operations
from server.hub.catalog import environment, service
from server.hub.identity import Problem, digest, grant, require
from server.hub.lifecycle import epoch
from server.hub.runtime import _deployed, _manifest


class OrderMonitor:
    """One collector per local writer. The release, service and order IDs come from evidence."""

    def __init__(self, database, actor_id, service_id, host):
        self.database, self.actor_id, self.service_id = database, actor_id, service_id
        self.host, self.scope = host, host.scope
        self.reader = OrderImpact(host)

    def _binding(self, db, *, lock=False):
        pid, eid, generation = self.scope
        owner = grant(db, self.actor_id, pid, "owner")
        gate = epoch(db, pid, "capture")
        env = environment(db, pid, lock=lock)
        svc = service(db, pid, self.service_id)
        rid = env["revision_id"]
        require(
            self.host.scope == self.scope
            and env["id"] == eid
            and env["status"] == "ready"
            and not env["observed"].get("allocation")
            and env["generation"] == generation
            and svc["name"] == "api"
            and rid
            and db.execute(
                """SELECT 1 FROM hub_deployment WHERE project_id=%s AND environment_id=%s
                AND revision_id=%s AND status='deployed' AND approval IS NOT NULL
                AND approval <> 'null'::jsonb FOR SHARE""",
                (pid, eid, rid),
            ).fetchone(),
            409,
            "writer",
            "No stable approved local writer",
        )
        require(
            not db.execute(
                "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (eid,)
            ).fetchone(),
            409,
            "changing_writer",
            "A production write is in progress",
        )
        return owner, gate, rid, svc["version"], _manifest(db, pid, rid)

    def watch(self, stop, *, on_change=None):
        """Run on a collector thread. Only the committed Hub ledger drives the response."""
        while not stop.is_set():
            try:
                sample = self.scan()
            except Problem as exc:
                if exc.code not in ("moving_orders", "changing_writer"):
                    raise
            else:
                if sample and sample["added"] and on_change:
                    on_change(sample)
            stop.wait(1)

    def _runtime(self, rev):
        require(self.host.scope == self.scope)
        actual = self.host.inspect(rev)
        require(
            actual.get("runtime") == "local-docker"
            and actual.get("target") == self.host.target(rev)
            and _deployed(actual, rev)
            and all(s.get("container_id") and s.get("started") for s in actual["services"].values()),
            409,
            "writer",
            "Unexpected order runtime",
        )
        return digest(actual["services"])

    def _orders(self):
        rows = self.host._sql(
            "SELECT id FROM public.orders WHERE state='incompatible' ORDER BY id"
        ).splitlines()
        require(len(rows) == len(set(rows)))
        return sorted(str(_order(row)) for row in rows)

    def scan(self):
        """Read outside Hub transactions. Commit only a stable, fully corroborated batch."""
        pid, eid, generation = self.scope
        with self.database.connect() as db, db.transaction():
            binding = self._binding(db)
        _, _, rid, version, rev = binding
        identity = self._runtime(rev)
        items = self._orders()
        if not items:
            return None
        request = dict(
            project_id=pid,
            environment_id=eid,
            generation=generation,
            service_id=self.service_id,
            service_version=version,
            production_version=rid,
            kind="missing_order",
            objects=items,
        )
        proof = self.reader(request)
        require(
            proof["complete"]
            and proof["items"] == items
            and proof["request_digest"] == digest(request)
            and self._runtime(rev) == identity,
            409,
            "sample",
            "Order evidence changed during observation",
        )
        require(self._orders() == items, 409, "moving_orders", "Order set changed during collection")
        with self.database.connect() as db, db.transaction():
            require(self._binding(db, lock=True) == binding, 409, "writer", "Writer changed")
            now = monitor._seconds(db)
            # Rechecking after an upgrade must not charge an existing failure to the fix.
            keys = {item: "order-" + digest([self.scope, self.service_id, item]) for item in items}
            seen = {
                row["event_id"]: row
                for row in db.execute(
                    """SELECT o.event_id,i.id,i.incident_version,i.status FROM hub_observation o
                    JOIN hub_incident i ON i.id=o.incident_id AND i.project_id=o.project_id
                    WHERE o.project_id=%s AND o.event_id=ANY(%s)""",
                    (pid, list(keys.values())),
                )
            }
            incidents = {
                row["id"]
                for row in seen.values()
                if row["incident_version"] == rid and row["status"] != "closed"
            }
            for item, key in keys.items():
                if key not in seen:
                    signal = dict(
                        project_id=pid,
                        environment_id=eid,
                        generation=generation,
                        service_id=self.service_id,
                        deployment_id=rid,
                        id=key,
                        at=now,
                        kind="missing_order",
                        object_id=item,
                    )
                    incidents.add(operations.observe(db, pid, signal))
            if not incidents:
                return None
            require(len(incidents) == 1)
            return dict(
                incident=incidents.pop(),
                items=items,
                added=len(items) - len(seen),
                generation=generation,
                revision=rid,
                request_digest=proof["request_digest"],
            )
