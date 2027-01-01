"""Project-scoped controller that plans hub work and dispatches it without blocking."""

import logging
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from threading import RLock
from time import monotonic

from . import monitor, operations, retention
from .identity import grant
from .telemetry import Evidence
from .worker import Worker

log = logging.getLogger(__name__)

URGENT_LANES = ("delivery", "recover")
BACKGROUND_LANES = ("capture", "other")
LANES = URGENT_LANES + BACKGROUND_LANES
KIND_LANES = {"page": "delivery", "notify": "delivery", "recover": "recover", "capture": "capture"}


class Controller:
    """Each lane runs at most one operation and keeps no backlog.

    An operation's kind fixes its lane, so one id never runs twice at once.
    """

    def __init__(
        self,
        database,
        actor_id,
        project_id,
        drivers,
        *,
        worker_id,
        telemetry,
        repair_policy=None,
        source_jwt=None,
        health_reader=None,
        impact_reader=None,
        point_remover=None,
    ):
        self.database = database
        self.actor_id = actor_id
        self.project_id = project_id
        self.telemetry = telemetry
        self.repair_policy = repair_policy
        self._impact_reader = impact_reader
        self._next_impact = 0
        self._point_remover = point_remover
        self._next_reclaim = 0
        self._source_jwt = source_jwt
        self._health_reader = health_reader or getattr(telemetry, "snapshot_health", None)
        self._health = {}
        self._next_health = 0
        self.errors = deque(maxlen=100)  # "stage:ExceptionType" labels, never payloads
        self._evidence = Evidence(database, actor_id, project_id, telemetry, self.errors.append)
        drivers = dict(drivers)
        self._publisher = drivers.get("base")
        self._next_poll = 0
        self._capture_allowed = False
        self._kinds = sorted(drivers)
        self._workers = {lane: Worker(database, worker_id, drivers) for lane in LANES}
        self._pools = {
            lane: ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"hub-{lane}") for lane in LANES
        }
        self._pools["sources"] = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hub-sources")
        self._pools["health"] = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hub-health")
        if impact_reader is not None:
            self._pools["impact"] = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hub-impact")
        if point_remover is not None:
            self._pools["reclaim"] = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hub-reclaim")
        self._running = dict.fromkeys(self._pools)
        self._prefer = dict.fromkeys(LANES, "queued")
        self._attempts = {}
        self._sequence = 0
        self._lock = RLock()
        self._closed = False

    def tick(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("controller is closed")
            self._running["evidence"] = self._evidence.tick()
            self._observe()
            self._respond()
            # Send urgent work before capture or archive planning can delay it.
            self._dispatch(URGENT_LANES)
            self._capture()
            self._archive()
            if self._source_jwt is not None or self._publisher is not None or "deliver" in self._kinds:
                running = self._running["sources"]
                if not running or running.done():
                    self._running["sources"] = self._pools["sources"].submit(self._sources)
            self._dispatch(BACKGROUND_LANES)
            if self._point_remover is not None and monotonic() >= self._next_reclaim:
                prior = self._running["reclaim"]
                if prior is None or prior.done():
                    self._next_reclaim = monotonic() + 60
                    self._running["reclaim"] = self._pools["reclaim"].submit(self._reclaim)
            if self._impact_reader is not None and monotonic() >= self._next_impact:
                scan = self._running["impact"]
                if not scan or scan.done():
                    self._next_impact = monotonic() + 10
                    self._running["impact"] = self._pools["impact"].submit(self._impacts)
            if self.repair_policy is not None:
                self._repairs()

    def _reclaim(self):
        # Only an explicitly configured provider can remove media. Recheck
        # owner access on each sweep and close the transaction before I/O.
        with self._guard("reclaim"):
            with self.database.connect() as db, db.transaction():
                access = grant(db, self.actor_id, self.project_id, "owner")
            retention.reclaim(self.database, access, self._point_remover)

    def _impacts(self):
        from .impact import refresh

        with self._guard("impact-list"):
            rows = self._rows(
                """SELECT i.id FROM hub_incident i JOIN hub_feature f ON f.project_id=i.project_id
                WHERE i.project_id=%s AND i.status<>'closed' AND i.internal->>'kind'='missing_order'
                AND f.feature='compensation' AND f.enabled
                AND coalesce(i.compensation_status,'') NOT IN ('executing','unknown')
                ORDER BY i.updated_at,i.id""",
                (self.project_id,),
            )
            for row in rows:
                with self._guard("impact"):
                    refresh(
                        self.database, self.actor_id, self.project_id, row["id"], self._impact_reader
                    )

    def _sources(self):
        """Polling must not block incident response, even when a provider is offline."""
        from . import base

        if monotonic() >= self._next_poll:
            self._next_poll = monotonic() + 60
            if self._source_jwt is not None:
                from .sources import due, verify

                renewals = []
                with self._guard("renewals"), self._transaction() as (db, access):
                    renewals = due(db, access)
                for row in renewals:
                    with self._guard("renewal"):
                        verify(
                            self.database,
                            access,
                            row["service_id"],
                            installation_id=row["installation_id"],
                            repo_id=row["repo_id"],
                            app_jwt=self._source_jwt,
                            renewal_version=row["version"],
                        )
            if "deliver" in self._kinds:
                from .github import schedule_checks

                with self._guard("pull-requests"), self._transaction() as (db, access):
                    schedule_checks(db, access)
            if self._publisher is not None:
                sources = []
                with self._guard("repositories"), self._transaction() as (db, access):
                    sources = base.tracked_sources(db, access)
                for source in sources:
                    with self._guard("tip"):
                        sha = self._publisher.tip(self.project_id, source["id"])
                        with self._transaction() as (db, current):
                            if current == access:
                                base.track(db, current, source, sha)
        if self._publisher is not None:
            with self._guard("base"):
                base.stage_pending(self.database, self.project_id, self.actor_id, self._publisher.tip)

    def wait_idle(self, timeout=None):
        """Return True once submitted jobs finish, or False on timeout."""
        futures = [future for future in list(self._running.values()) if future]
        return not wait(futures, timeout=timeout).not_done

    def close(self):
        """Stop accepting ticks and wait for jobs already running."""
        with self._lock:
            self._closed = True
            self._evidence.close()
            for pool in self._pools.values():
                pool.shutdown(wait=True, cancel_futures=True)

    @contextmanager
    def _guard(self, stage):
        try:
            yield
        except Exception as error:
            label = f"{stage}:{type(error).__name__}"
            self.errors.append(label)
            log.warning("hub controller failure %s", label)

    @contextmanager
    def _transaction(self):
        with self.database.connect() as db, db.transaction():
            access = grant(db, self.actor_id, self.project_id, "owner")
            yield db, access

    def _rows(self, query, params):
        with self._transaction() as (db, _):
            return db.execute(query, params).fetchall()

    def _nodes(self):
        # With no fresh node data, pass none so that response can still proceed.
        with self._guard("nodes"):
            return self.telemetry.nodes(self.project_id)
        return []

    def _observe(self):
        with self._guard("signals"):
            for signal in self.telemetry.signals(self.project_id):
                with self._guard("observe"):
                    nodes = self._nodes()
                    with self._transaction() as (db, _):
                        operations.observe(db, self.project_id, signal, nodes=nodes)

    def _respond(self):
        incidents = []
        with self._guard("incidents"):
            incidents = self._rows(
                "SELECT id FROM hub_incident WHERE project_id = %s AND status <> 'closed' ORDER BY id",
                (self.project_id,),
            )
        for incident in incidents:
            with self._guard("respond"):
                nodes = self._nodes()
                with self._transaction() as (db, access):
                    monitor.respond(db, access, incident["id"], nodes=nodes)

    def _capture(self):
        overloaded = True  # Unknown load is treated as overload.
        with self._guard("overload"):
            overloaded = self.telemetry.overloaded(self.project_id)
        self._capture_allowed = False
        if self._health_reader is not None:
            reading = self._running["health"]
            if reading is not None and reading.done():
                self._running["health"] = None
                self._health = {}
                with self._guard("snapshot-health"):
                    self._health = dict(reading.result() or {})
            if self._running["health"] is None and monotonic() >= self._next_health:
                self._next_health = monotonic() + 1
                self._running["health"] = self._pools["health"].submit(
                    self._health_reader, self.project_id
                )
        with self._guard("capture"):
            with self._transaction() as (db, access):
                plan = monitor.captures(db, access, overloaded=overloaded, health=self._health)
            self._capture_allowed = bool(plan and plan.get("capture_mode") in ("normal", "slow"))

    def investigation(self, incident_id, evidence_digest):
        """Bind read-only tools to the exact case supplied to the trusted repair policy."""
        from .investigation import bind

        return bind(self, incident_id, evidence_digest)

    def _repairs(self):
        from .repair import authorize

        with self._guard("repair-list"):
            rows = self._rows(
                """SELECT i.id, i.service_id,i.incident_version,
                v.diagnostics->>'evidence_digest' AS evidence_digest
                FROM hub_incident i JOIN hub_investigation v ON i.id=v.incident_id
                JOIN hub_feature f ON f.project_id=i.project_id AND f.feature='investigation'
                JOIN hub_feature t ON t.project_id=i.project_id AND t.feature='tasks'
                WHERE i.project_id=%s AND i.linked_task IS NULL AND f.enabled AND t.enabled
                AND i.status='investigating' AND i.severity IN ('P0','P1')
                AND v.diagnostics->>'investigable'='true' ORDER BY i.updated_at""",
                (self.project_id,),
            )
            for row in rows:
                with self._guard("repair"):
                    # The policy reads a prepared, scoped proof. No guest payload or model call here.
                    proof = self.repair_policy(self.project_id, dict(row))
                    if proof:
                        with self._transaction() as (db, access):
                            authorize(db, access, row["id"], proof)

    def _archive(self):
        requests = []
        with self._guard("archive-requests"):
            requests = self._rows(
                "SELECT r.task_id FROM hub_archive_request r "
                "JOIN hub_task t ON t.id = r.task_id "
                "WHERE t.project_id = %s ORDER BY r.task_id",
                (self.project_id,),
            )
        for request in requests:
            with self._guard("archive"):
                with self._transaction() as (db, access):
                    retention.stage(db, access, request["task_id"])

    def _dispatch(self, lanes):
        if not self._kinds:
            return
        with self._guard("dispatch"):
            rows = self._rows(
                """SELECT id, CASE WHEN status='running' THEN 'held' ELSE status END AS status,
                kind, created_at FROM hub_operation o
                WHERE project_id=%s AND kind=ANY(%s)
                AND NOT (kind='capture' AND status='held' AND EXISTS (
                    SELECT 1 FROM hub_environment e WHERE e.id=o.environment_id
                    AND e.project_id=o.project_id AND e.generation>o.generation
                ))
                AND (status IN ('queued','held') OR (status='running' AND EXISTS (
                    SELECT 1 FROM dw_steps s WHERE s.run_id=o.id AND s.path='apply'
                    AND ((s.status='running' AND s.due_at<=statement_timestamp())
                        OR (s.status='held' AND s.reconcilable))
                ))) ORDER BY created_at, id""",
                (self.project_id, self._kinds),
            )
            live = {row["id"] for row in rows}
            self._attempts = {key: n for key, n in self._attempts.items() if key in live}
            for lane in lanes:
                self._submit(lane, rows)

    def _submit(self, lane, rows):
        if lane == "capture" and not self._capture_allowed:
            rows = [r for r in rows if r["status"] == "held"]
        running = self._running[lane]
        if running and not running.done():
            return
        candidates = [row for row in rows if KIND_LANES.get(row["kind"], "other") == lane]
        if not candidates:
            return
        # Alternate queued and held, then take the least recently attempted.
        row = min(
            candidates,
            key=lambda item: (
                item["status"] != self._prefer[lane],
                self._attempts.get(item["id"], 0),
                item["created_at"],
                item["id"],
            ),
        )
        self._sequence += 1
        self._attempts[row["id"]] = self._sequence
        self._prefer[lane] = "held" if row["status"] == "queued" else "queued"
        self._running[lane] = self._pools[lane].submit(self._run, lane, row["id"], row["status"])

    def _run(self, lane, operation_id, status):
        with self._guard(f"worker-{lane}"):
            worker = self._workers[lane]
            if status == "held":
                # The outcome is unknown, so reconcile and never replay.
                worker.reconcile(self.project_id, operation_id)
            else:
                worker.tick(operation_id)
