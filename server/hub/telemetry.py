"""Bounded, project-scoped production evidence independent of VM snapshots.

The trusted provider owns the backup files, raw WAL and raw application output.
It must enforce timeouts and bind its observations to the production deployment.
Only structured events and a checked, single-timeline recovery index enter Hub.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from time import monotonic

from psycopg.types.json import Jsonb

from ..hub_protection import ProtectionError, recovery_segments, verify_archive
from .catalog import environment, service
from .identity import digest, grant, require

MAX_BATCH = 100
MAX_AGE = 60
LIMITS = {"log": 4096, "span": 4096, "recovery": 256}
MESSAGES = {
    "request_ok": "Request completed",
    "request_failed": "Request failed",
    "request_timeout": "Request timed out",
    "service_started": "Service started",
    "service_stopped": "Service stopped",
    "job_completed": "Job completed",
    "job_failed": "Job failed",
    "queue_retry": "Queue retry",
}
FIELDS = {
    "id",
    "kind",
    "project_id",
    "environment_id",
    "generation",
    "revision_id",
    "service_id",
    "observed_at",
}
TRACE = {"trace_id", "span_id"}


def _check(test):
    require(test, 409, "evidence", "Invalid or stale production evidence")


def _hex(value, size):
    return isinstance(value, str) and len(value) == size and re.fullmatch("[0-9a-f]+", value)


def _trace(value, size):
    return _hex(value, size) and value != "0" * size


def _recovery(data):
    _check(
        data.keys()
        == {
            "system_id",
            "timeline",
            "segment_bytes",
            "target",
            "manifest",
            "backup_sha256",
            "expected",
            "observed",
        }
    )
    manifest, cluster = data["manifest"], data["system_id"]
    _check(
        isinstance(cluster, str)
        and re.fullmatch("[1-9][0-9]{0,19}", cluster)
        and int(cluster) < 2**64
        and type(data["timeline"]) is int
        and 0 < data["timeline"] < 2**32
        and _hex(data["backup_sha256"], 64)
        and type(manifest) is dict
        and manifest.keys() == {"System-Identifier", "WAL-Ranges"}
        and str(manifest["System-Identifier"]) == cluster
    )
    ranges = manifest["WAL-Ranges"]
    _check(
        type(ranges) is list
        and len(ranges) == 1
        and type(ranges[0]) is dict
        and ranges[0].keys() == {"Start-LSN", "End-LSN", "Timeline"}
        and type(ranges[0]["Timeline"]) is int
    )
    expected, observed = data["expected"], data["observed"]
    _check(
        type(expected) is dict
        and type(observed) is dict
        and 0 < len(expected) <= 256
        and len(expected) == len(observed)
        and all(_hex(v, 64) for v in expected.values())
    )
    try:
        scope = {k: data[k] for k in ("system_id", "timeline", "segment_bytes", "target")}
        names = recovery_segments(manifest, **scope)
        _check(len(names) == len(expected))
        verify_archive(names, expected, observed)
    except ProtectionError:
        _check(False)
    return dict(
        **scope,
        start=ranges[0]["Start-LSN"],
        end=ranges[0]["End-LSN"],
        segments=len(names),
        backup_sha256=data["backup_sha256"],
        archive_sha256=digest(expected),
    )


def _project(kind, data, service_kind):
    """Reject arbitrary strings, URLs, headers, query text, paths and raw provider records."""
    if kind == "recovery":
        _check(service_kind == "postgres")
        return _recovery(data)
    if kind == "log":
        _check(
            data.keys() in ({"code"}, {"code"} | TRACE)
            and isinstance(data["code"], str)
            and data["code"] in MESSAGES
        )
        if "trace_id" not in data:
            return data
    else:
        fields = TRACE | {"operation", "status", "duration_ms"}
        _check(
            kind == "span"
            and data.keys() in (fields, fields | {"parent_span_id"})
            and data["operation"] in ("http", "postgres", "redis", "queue", "worker", "rpc")
            and data["status"] in ("ok", "error", "timeout")
            and type(data["duration_ms"]) is int
            and 0 <= data["duration_ms"] <= 3_600_000
        )
        if "parent_span_id" in data:
            _check(_trace(data["parent_span_id"], 16) and data["parent_span_id"] != data["span_id"])
    _check(_trace(data["trace_id"], 32) and _trace(data["span_id"], 16))
    return data


def _now(db):
    return db.execute("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint AS t").fetchone()["t"]


def ingest(db, access, events):
    """Consume one bounded batch in the caller's transaction. Retries never refresh the clock."""
    pid = access.project_id
    _check(grant(db, access.actor_id, pid, "owner") == access)
    _check(type(events) is list and len(events) <= MAX_BATCH)
    if not events:
        return
    # Serialize only simultaneous collectors for this project. Interleaved inserts
    # would otherwise each trim against an incomplete set of retained rows.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("hub-evidence/" + pid,))
    env = environment(db, pid)
    eid, generation, revision = env["id"], env["generation"], env["revision_id"]
    _check(revision)
    services = {
        row["id"]: row["kind"]
        for row in db.execute(
            """SELECT s.id,s.kind FROM hub_service s JOIN hub_revision r ON r.project_id=s.project_id
        WHERE s.project_id=%s AND r.id=%s AND (r.manifest->'services') ? s.name FOR SHARE OF s""",
            (pid, revision),
        )
    }
    now = _now(db)
    streams = set()
    for row in events:
        _check(type(row) is dict and FIELDS <= row.keys() and len(row) <= len(FIELDS) + 8)
        sid, kind, stamp = row["service_id"], row["kind"], row["observed_at"]
        _check(
            row["project_id"] == pid
            and row["environment_id"] == eid
            and type(row["generation"]) is int
            and row["generation"] == generation
            and row["revision_id"] == revision
            and isinstance(sid, str)
            and sid in services
            and _hex(row["id"], 32)
            and isinstance(kind, str)
            and kind in LIMITS
            and type(stamp) is int
            and 0 <= now - stamp <= MAX_AGE
        )
        detail = _project(kind, {k: v for k, v in row.items() if k not in FIELDS}, services[sid])
        fingerprint = digest(row)
        inserted = db.execute(
            """INSERT INTO hub_telemetry(project_id,event_id,environment_id,generation,revision_id,
                service_id,kind,observed_at,detail,fingerprint)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING RETURNING seq""",
            (pid, row["id"], eid, generation, revision, sid, kind, stamp, Jsonb(detail), fingerprint),
        ).fetchone()
        if not inserted:
            _check(
                db.execute(
                    """SELECT 1 FROM hub_telemetry WHERE project_id=%s AND event_id=%s AND fingerprint=%s""",
                    (pid, row["id"], fingerprint),
                ).fetchone()
            )
            continue
        streams.add((sid, kind))
        if kind == "log":
            db.execute(
                """INSERT INTO hub_log(project_id,service_id,environment_id,generation,version,timestamp,
                    message,telemetry_seq) VALUES (%s,%s,%s,%s,%s,to_timestamp(%s),%s,%s)""",
                (pid, sid, eid, generation, revision, stamp, MESSAGES[detail["code"]], inserted["seq"]),
            )
    for sid, kind in streams:
        db.execute(
            """DELETE FROM hub_telemetry WHERE seq IN (
                SELECT seq FROM hub_telemetry WHERE environment_id=%s AND service_id=%s AND kind=%s
                ORDER BY observed_at DESC,seq DESC OFFSET %s)""",
            (eid, sid, kind, LIMITS[kind]),
        )


COUNTS = """count(*) FILTER (WHERE kind='log') AS logs,
            count(*) FILTER (WHERE kind='span') AS spans,
            count(DISTINCT detail->>'trace_id') FILTER (WHERE kind='span') AS traces,
            count(*) FILTER (WHERE kind='recovery') AS recovery_indexes,
            max(observed_at) FILTER (WHERE kind='recovery') AS recovery_at,
            max(observed_at) AS latest_at"""


def _freshness(stamp, now):
    if stamp is None:
        return "missing"
    return "current" if 0 <= now - stamp <= MAX_AGE else "stale"


def attach_counts(db, env, services):
    """One grouped query for the entire production topology. No raw events."""
    stats = {
        row["service_id"]: row
        for row in db.execute(
            "SELECT service_id,"
            + COUNTS
            + """ FROM hub_telemetry WHERE project_id=%s AND environment_id=%s AND generation=%s
            AND revision_id=%s GROUP BY service_id""",
            (env["project_id"], env["id"], env["generation"], env["revision_id"]),
        )
    }
    now = _now(db)
    for svc in services:
        data = stats.get(svc["id"], {})
        svc["telemetry"] = dict(
            latest_at=data.get("latest_at"),
            recovery_at=data.get("recovery_at"),
            status=_freshness(data.get("latest_at"), now),
            recovery_status=_freshness(data.get("recovery_at"), now),
            **{k: data.get(k, 0) for k in ("logs", "spans", "traces", "recovery_indexes")},
        )


def summary(db, access, eid=None, sid=None):
    """Current writer only. A recent log cannot establish a recent backup."""
    pid = access.project_id
    _check(grant(db, access.actor_id, pid) == access)
    env = environment(db, pid, eid)
    require(env["kind"] == "production")
    if sid is not None:
        service(db, pid, sid)
    params = (pid, env["id"], env["generation"], env["revision_id"], sid, sid)
    scope = """ FROM hub_telemetry WHERE project_id=%s AND environment_id=%s AND generation=%s
        AND revision_id=%s AND (%s::text IS NULL OR service_id=%s)"""
    counts = db.execute(
        "SELECT " + COUNTS + scope,
        params,
    ).fetchone()
    rows = db.execute(
        """SELECT service_id,kind,observed_at,detail - 'system_id' - 'backup_sha256' - 'archive_sha256'
            AS detail"""
        + scope
        + " ORDER BY observed_at DESC,seq DESC LIMIT 20",
        params,
    ).fetchall()
    now = _now(db)

    return dict(
        environment_id=env["id"],
        generation=env["generation"],
        revision_id=env["revision_id"],
        status=_freshness(counts["latest_at"], now),
        recovery_status=_freshness(counts["recovery_at"], now),
        samples=rows,
        **counts,
    )


def collect_once(database, actor_id, project_id, reader):
    """Fence both sides of provider I/O without holding project locks across it."""
    with database.connect() as db, db.transaction():
        access = grant(db, actor_id, project_id, "owner")
    records = reader(project_id)
    with database.connect() as db, db.transaction():
        ingest(db, access, records)
    return len(records)


class Evidence:
    """A single throttled reader. No provider call holds a database transaction."""

    def __init__(self, database, actor_id, project_id, telemetry, on_error=None):
        self.database, self.actor_id, self.project_id = database, actor_id, project_id
        self.reader = getattr(telemetry, "evidence", None)
        self.on_error = on_error
        self.pool = (
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="hub-evidence")
            if callable(self.reader)
            else None
        )
        self.lock = Lock()
        self.pending = None
        self.next_read = 0

    def _collect(self):
        try:
            collect_once(self.database, self.actor_id, self.project_id, self.reader)
        except Exception as error:
            if self.on_error is not None:
                self.on_error(f"evidence:{type(error).__name__}")

    def tick(self):
        with self.lock:
            if self.pool is None:
                return None
            now = monotonic()
            if (self.pending is None or self.pending.done()) and now >= self.next_read:
                self.next_read = now + 1
                self.pending = self.pool.submit(self._collect)
            return self.pending

    def close(self):
        with self.lock:
            pool, self.pool = self.pool, None
        if pool:
            pool.shutdown(wait=True, cancel_futures=True)
