"""Release an expired Virtax Point after the Hub has fenced all new borrowers."""

from psycopg.types.json import Jsonb

from .identity import audit, grant, require
from .retention import referenced
from .virtax import capture_history


class PointRemover:
    """Provider for retention.reclaim. The caller supplies a trusted cluster identity reader."""

    def __init__(self, database, access, client, cluster_id):
        self.database = database
        self.access = access
        self.client = client
        self.cluster_id = cluster_id

    def _check(self, db, pid, snap, key):
        require(
            pid == self.access.project_id
            and grant(db, self.access.actor_id, pid, "owner") == self.access
        )
        row = require(
            db.execute(
                """SELECT p.* FROM hub_point p JOIN hub_point_removal r ON p.id=r.point_id
            WHERE p.project_id=%s AND p.id=%s AND p.status='removing' AND r.request_key=%s
            AND r.receipt IS NULL AND (p.expires_at<=clock_timestamp() OR EXISTS (
                SELECT 1 FROM hub_archive a WHERE a.point_id=p.id AND a.status='cleanup_due'
                AND a.expires_at<=clock_timestamp() AND a.archived_at+interval '168 hours'<=clock_timestamp()
            )) FOR UPDATE OF p,r""",
                (pid, snap, key),
            ).fetchone(),
            409,
            "removal",
            "No matching expired Point",
        )
        require(not referenced(db, snap), 409, "retained", "Point still in use")
        capture, journal, prior = capture_history(db, row)
        cluster = journal["binding"][0]
        labels = {"relay-hub": cluster, "hub-op": capture, "hub-role": "point"}
        require(
            prior["resources"]["point"]["id"] == snap and prior["resources"]["point"]["labels"] == labels
        )
        return dict(point_id=snap, source=prior["machine_id"], frozen=prior["frozen"], labels=labels)

    def _present(self, expected):
        labels = expected["labels"]
        require(self.cluster_id() == labels["relay-hub"], 409, "cluster", "Wrong storage inventory")
        matches = [
            p
            for p in self.client.point.list(labels={})
            if p.id == expected["point_id"] or p.labels == labels
        ]
        if not matches:
            disks = {d.id for d in self.client.disk.list(labels={})}
            require(disks.isdisjoint(expected["frozen"].values()), 409, "removal", "Frozen disks remain")
            return False
        require(len(matches) == 1)
        p = matches[0]
        require(
            p.id == expected["point_id"]
            and p.of == expected["source"]
            and p.labels == labels
            and getattr(p, "pinned", None) is None
            and len(p.disks) == 3
            and {d.name: d.disk for d in p.disks} == expected["frozen"],
            409,
            "changed",
            "Point inventory or ownership changed",
        )
        return True

    def _run(self, pid, snap, key, *, remove):
        scope = "virtax/removal/" + key
        # Session-scoped lock serializes retries across processes. No transaction
        # or row lock spans the external call. A crashed session releases the lock.
        with self.database.connect() as db:
            require(
                db.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired", (scope,)
                ).fetchone()["acquired"],
                409,
                "busy",
                "Removal in progress",
            )
            with db.transaction():
                expected = self._check(db, pid, snap, key)
                previous = db.execute(
                    "SELECT state FROM hub_external_state WHERE project_id=%s AND scope=%s", (pid, scope)
                ).fetchone()
                require(not previous or previous["state"] == expected)
            if self._present(expected):
                if not remove:
                    return None
                with db.transaction():
                    require(self._check(db, pid, snap, key) == expected)
                    if not previous:
                        db.execute(
                            "INSERT INTO hub_external_state(project_id,scope,state) VALUES (%s,%s,%s)",
                            (pid, scope, Jsonb(expected)),
                        )
                        audit(
                            db, self.access.actor_id, pid, "point_removal_started", snap, request_key=key
                        )
                require(self.cluster_id() == expected["labels"]["relay-hub"])
                require(self.client.point.remove(snap) == snap)
                require(not self._present(expected), 409, "removal", "Unconfirmed removal")
            else:
                require(previous, 409, "missing", "Point absent before removal intent")
        return dict(project_id=pid, point_id=snap, request_key=key, removed=True)

    def lookup(self, pid, snap, key):
        return self._run(pid, snap, key, remove=False)

    def remove(self, pid, snap, key):
        return self._run(pid, snap, key, remove=True)
