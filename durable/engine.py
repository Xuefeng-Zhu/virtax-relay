"""Transactional graph scheduler and activity worker.

All mutations lock the run first. No handler or external effect runs under a DB
transaction. PostgreSQL time defines eligibility, and a new token fences every
delivery. Expired leases can only retry explicitly replayable activities.
"""

from __future__ import annotations

import math
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import graph
from .points import PointActivity

TRANSIENT_ERRORS = (
    psycopg.OperationalError,
    psycopg.errors.IdleInTransactionSessionTimeout,
    psycopg.errors.ReadOnlySqlTransaction,
)


class Conflict(Exception):
    """A stale lease, incompatible idempotency key, or invalid state transition."""


class UnknownOutcome(Exception):
    """An effect may have happened. Require reconciliation, regardless of retry policy."""


@dataclass(frozen=True)
class Lease:
    tenant: str
    run_id: str
    path: str
    name: str
    input: object
    worker: str
    attempt: int
    token: UUID

    @property
    def key(self):
        """Stable across retries. Forward this key to cooperating downstream services."""
        return f"{self.run_id}/{self.path}"


@dataclass(frozen=True)
class Activity:
    engine: Engine
    lease: Lease

    @property
    def key(self):
        return self.lease.key

    @property
    def attempt(self):
        return self.lease.attempt

    def heartbeat(self):
        self.engine.heartbeat(self.lease)

    def checkpoint(self, name, inputs, perform):
        return self.engine.checkpoint(self.lease, name, inputs, perform)


def _identifier(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 192 or "\0" in value:
        raise ValueError("expected a nonempty identifier of up to 192 characters")
    return value


def _json(value):
    graph.check_value(value)
    return Jsonb(value)


def _event(db, rid, kind, path=None, **detail):
    db.execute(
        "INSERT INTO dw_events(run_id,path,kind,detail) VALUES(%s,%s,%s,%s)",
        (rid, path, kind, Jsonb(detail)),
    )


def _end(db, rid, status, *, output=None, error=None):
    db.execute(
        "UPDATE dw_runs SET status=%s,output=%s,error=%s WHERE id=%s",
        (status, _json(output), error, rid),
    )
    if status == "failed":
        # A sibling can fail during an in-flight effect. Allow a receipt
        # to be recorded later, without restarting the failed workflow.
        db.execute(
            """UPDATE dw_steps SET status=CASE WHEN status='running' THEN 'held' ELSE 'failed' END,
                      reconcilable=(status='running'),token=NULL,due_at=NULL,error='workflow failed'
               WHERE run_id=%s AND status IN ('running','ready','waiting')""",
            (rid,),
        )
    _event(db, rid, status, error=error)


def _save_result(db, rid, path, value):
    db.execute(
        """UPDATE dw_steps SET status='succeeded',output=%s,token=NULL,due_at=NULL,error=NULL,reconcilable=false
           WHERE run_id=%s AND path=%s""",
        (_json(value), rid, path),
    )
    _event(db, rid, "completed", path)


def _take_signal(db, rid, path, name):
    row = db.execute(
        """UPDATE dw_inbox SET consumed_by=%s WHERE seq=(
             SELECT seq FROM dw_inbox WHERE run_id=%s AND kind='signal' AND name=%s
             AND consumed_by IS NULL ORDER BY seq LIMIT 1)
           RETURNING payload""",
        (path, rid, name),
    ).fetchone()
    if row:
        _save_result(db, rid, path, row["payload"])
    return row


def _advance(db, run):
    """Materialize the frontier, including joins and nested scope outputs."""
    rid = run["id"]
    if run["status"] != "running":
        return
    rows = db.execute(
        """SELECT path,status,output FROM dw_steps
           WHERE run_id=%s AND kind<>'checkpoint'""",
        (rid,),
    ).fetchall()
    known = {r["path"] for r in rows}
    done = {r["path"]: r["output"] for r in rows if r["status"] == "succeeded"}
    while True:
        try:
            frontier, output = graph.plan(run["definition"], run["inputs"], done)
            if not frontier:
                _end(db, rid, "succeeded", output=output)
                return
            changed = False
            for path, node in frontier:
                if path in done:
                    continue
                kind = node["kind"]
                name = node.get("name")
                if path not in known:
                    delay = node["seconds"] if kind == "sleep" else 0 if kind == "activity" else None
                    status = "ready" if kind == "activity" else "waiting"
                    db.execute(
                        """INSERT INTO dw_steps(run_id,path,kind,name,input,status,max_attempts,backoff,
                                               checkpoint_mode,due_at)
                           VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+%s*interval '1 second')""",
                        (
                            rid,
                            path,
                            kind,
                            name,
                            _json(node.get("input")),
                            status,
                            graph.max_attempts(node),
                            node.get("backoff", 1),
                            node.get("checkpoint"),
                            delay,
                        ),
                    )
                    known.add(path)
                    _event(db, rid, status, path, kind_of_step=kind)
                if kind == "result":
                    _save_result(db, rid, path, node["value"])
                    done[path] = node["value"]
                    changed = True
                elif kind == "signal":
                    signal = _take_signal(db, rid, path, name)
                    if signal:
                        done[path] = signal["payload"]
                        changed = True
            if not changed:
                return
        except (ValueError, TypeError, KeyError, IndexError, RecursionError):
            _end(db, rid, "failed", error="invalid workflow data or reference")
            return


class Engine:
    def __init__(self, database, *, queue="default", lease_seconds=30):
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self.database = database
        self.queue = _identifier(queue)
        self.lease_seconds = lease_seconds

    @contextmanager
    def _tx(self, db=None):
        if db is not None:
            if db.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS:
                raise ValueError("a caller-supplied connection requires an open transaction")
            with db.transaction():
                yield db
            return
        conn = (
            psycopg.connect(self.database, row_factory=dict_row, autocommit=True)
            if isinstance(self.database, str)
            else self.database.connect()
        )
        with conn, conn.transaction():
            yield conn

    def migrate(self):
        with self._tx() as db:
            db.execute("SELECT pg_advisory_xact_lock(204191)")
            db.execute(Path(__file__).with_name("schema.sql").read_text())

    def _run(self, db, tenant, run_id, *, lock=True):
        row = db.execute(
            "SELECT * FROM dw_runs WHERE queue=%s AND tenant=%s AND id=%s"
            + (" FOR UPDATE" if lock else ""),
            (self.queue, tenant, run_id),
        ).fetchone()
        if not row:
            raise KeyError(run_id)
        return row

    def start(self, tenant, key, definition, inputs=None, *, db=None, run_id=None):
        graph.validate(definition)
        rid = _identifier(run_id) if run_id is not None else "wf_" + uuid4().hex
        if "/" in rid:
            raise ValueError("invalid run id")
        with self._tx(db) as db:
            values = (self.queue, _identifier(tenant), _identifier(key))
            run = db.execute(
                """INSERT INTO dw_runs(id,queue,tenant,request_key,definition,inputs)
                   VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""",
                (rid, *values, _json(definition), _json(inputs)),
            ).fetchone()
            if not run:
                existing = db.execute(
                    """SELECT id FROM dw_runs WHERE queue=%s AND tenant=%s AND request_key=%s
                       AND definition=%s AND inputs=%s""",
                    (*values, Jsonb(definition), Jsonb(inputs)),
                ).fetchone()
                if not existing or (run_id and run_id != existing["id"]):
                    raise Conflict("run or request key already bound")
                return existing["id"]
            _event(db, rid, "started")
            _advance(db, run)
            return rid

    def describe(self, tenant, run_id):
        with self._tx() as db:
            run = self._run(db, tenant, run_id)
            rows = db.execute(
                """SELECT path,kind,name,status,input,output,attempt,max_attempts,worker,due_at,error,reconcilable,
                          checkpoint_mode
                   FROM dw_steps WHERE run_id=%s ORDER BY path""",
                (run_id,),
            ).fetchall()
            run["steps"] = {row["path"]: row for row in rows}
            return run

    def history(self, tenant, run_id, *, after=0):
        with self._tx() as db:
            self._run(db, tenant, run_id, lock=False)
            return db.execute(
                """SELECT seq,path,kind,detail,at FROM dw_events
                   WHERE run_id=%s AND seq>%s ORDER BY seq""",
                (run_id, after),
            ).fetchall()

    def _message(self, tenant, run_id, key, kind, name, payload, db):
        with self._tx(db) as db:
            run = self._run(db, tenant, run_id)
            previous = db.execute(
                """SELECT kind=%s AND name=%s AND payload=%s AS matches
                   FROM dw_inbox WHERE run_id=%s AND request_key=%s""",
                (kind, _identifier(name), _json(payload), run_id, _identifier(key)),
            ).fetchone()
            if previous:
                if not previous["matches"]:
                    raise Conflict("message key already bound")
                return
            if run["status"] != "running":
                raise Conflict("run is not accepting messages")
            db.execute(
                """INSERT INTO dw_inbox(run_id,request_key,kind,name,payload,consumed_by)
                   VALUES(%s,%s,%s,%s,%s,%s)""",
                (run_id, key, kind, name, Jsonb(payload), None if kind == "signal" else name),
            )
            if kind == "approval":
                step = db.execute(
                    """SELECT 1 FROM dw_steps WHERE run_id=%s AND path=%s
                       AND status='waiting' AND kind='approval'""",
                    (run_id, name),
                ).fetchone()
                if not step:
                    raise Conflict("no pending approval at this path")
                _event(db, run_id, "decision", name, **payload)
                if not payload["approved"]:
                    db.execute(
                        """UPDATE dw_steps SET status='failed',error='rejected',output=%s
                           WHERE run_id=%s AND path=%s""",
                        (Jsonb(payload), run_id, name),
                    )
                    _end(db, run_id, "failed", error="approval rejected")
                    return
                _save_result(db, run_id, name, payload)
            else:
                _event(db, run_id, "signaled", name=name)
            _advance(db, run)

    def signal(self, tenant, run_id, name, key, payload, *, db=None):
        self._message(tenant, run_id, key, "signal", name, payload, db)

    def approve(self, tenant, run_id, path, key, actor, approved, *, db=None):
        if type(approved) is not bool:
            raise ValueError("explicit boolean decision required")
        self._message(
            tenant,
            run_id,
            key,
            "approval",
            path,
            {"actor": _identifier(actor), "approved": approved},
            db,
        )

    def stop(self, tenant, run_id, reason, *, held=False, db=None):
        """Administrative fence, e.g. on revoked authority or a superseded plan."""
        with self._tx(db) as db:
            run = self._run(db, tenant, run_id)
            if run["status"] not in ("running", "held"):
                return
            _identifier(reason)
            if held:
                # An administrative hold also overrides a prior uncertainty hold.
                # A receipt cannot restore authority withdrawn by the application.
                db.execute(
                    """UPDATE dw_steps SET status='held',error=%s,token=NULL,due_at=NULL,
                              reconcilable=false
                       WHERE run_id=%s AND status IN ('ready','running','waiting','held')""",
                    (reason, run_id),
                )
            _end(db, run_id, "held" if held else "failed", error=reason)

    def _failure(self, db, run, step, error, *, uncertain=False, expired=False):
        rid, path = run["id"], step["path"]
        retry = not uncertain and step["attempt"] < step["max_attempts"]
        if retry:
            delay = min(step["backoff"] * 2 ** (step["attempt"] - 1), 86400)
            db.execute(
                """UPDATE dw_steps SET status='ready',token=NULL,error=%s,
                   due_at=clock_timestamp()+%s*interval '1 second' WHERE run_id=%s AND path=%s""",
                (error, delay, rid, path),
            )
            _event(db, rid, "retry", path, delay=delay, error=error)
            return
        status = "held" if uncertain or expired else "failed"
        db.execute(
            """UPDATE dw_steps SET status=%s,token=NULL,error=%s,due_at=NULL,reconcilable=%s
               WHERE run_id=%s AND path=%s""",
            (status, error, status == "held", rid, path),
        )
        _event(db, rid, "interrupted", path, error=error)
        _end(db, rid, status, error=error)
        run["status"] = status

    def _dispatch(self, db, worker, names, run_id=None, *, skip_locked=False, points=()):
        # Serialize planning only within one invocation. No lock survives dispatch.
        # A racing claimant may exhaust one run while we wait; retry later rows.
        seen = []
        while True:
            run = db.execute(
                """SELECT r.* FROM dw_runs r
                   WHERE r.queue=%s AND r.status='running' AND NOT (r.id=ANY(%s::text[]))
                     AND (%s::text IS NULL OR r.id=%s) AND EXISTS (
                       SELECT 1 FROM dw_steps s WHERE s.run_id=r.id AND s.due_at<=statement_timestamp()
                         AND (s.status IN ('running','waiting')
                              OR (s.checkpoint_mode IS NULL AND s.name=ANY(%s::text[]))
                              OR (s.checkpoint_mode='virtax-point' AND s.name=ANY(%s::text[]))))
                   ORDER BY r.created_at,r.id LIMIT 1 FOR UPDATE"""
                + (" SKIP LOCKED" if skip_locked else ""),
                (self.queue, seen, run_id, run_id, names, list(points)),
            ).fetchone()
            if not run:
                return None, False
            rid = run["id"]
            seen.append(rid)
            due = db.execute(
                """SELECT * FROM dw_steps WHERE run_id=%s AND status IN ('running','waiting')
                   AND due_at<=clock_timestamp() ORDER BY due_at,path""",
                (rid,),
            ).fetchall()
            for step in due:
                if step["kind"] == "sleep":
                    _save_result(db, rid, step["path"], None)
                else:
                    self._failure(db, run, step, "lease expired", expired=True)
            if run["status"] != "running":
                return None, True
            if due:
                _advance(db, run)
            token = uuid4()
            row = db.execute(
                """UPDATE dw_steps SET status='running',worker=%s,token=%s,attempt=attempt+1,
                          due_at=clock_timestamp()+%s*interval '1 second',error=NULL
                   WHERE run_id=%s AND path=(
                       SELECT path FROM dw_steps WHERE run_id=%s AND status='ready'
                       AND ((checkpoint_mode IS NULL AND name=ANY(%s::text[])) OR
                            (checkpoint_mode='virtax-point' AND name=ANY(%s::text[])))
                       AND due_at<=clock_timestamp()
                       ORDER BY due_at,path LIMIT 1)
                   AND EXISTS(SELECT 1 FROM dw_runs WHERE id=%s AND status='running')
                   RETURNING path,name,input,attempt""",
                (worker, token, self.lease_seconds, rid, rid, names, list(points), rid),
            ).fetchone()
            if row:
                _event(db, rid, "claimed", row["path"], worker=worker, attempt=row["attempt"])
                return Lease(run["tenant"], rid, worker=worker, token=token, **row), True
            if due:
                return None, True

    def claim(self, worker, names, *, run_id=None, db=None):
        with self._tx(db) as db:
            lease, _ = self._dispatch(db, _identifier(worker), list(names), run_id)
            return lease

    def fence(self, db, lease):
        """Guard an application write in the same transaction as its lease check."""
        run = self._run(db, lease.tenant, lease.run_id)
        step = db.execute(
            """SELECT * FROM dw_steps WHERE run_id=%s AND path=%s AND token=%s
               AND worker=%s AND attempt=%s AND status='running' AND due_at>clock_timestamp()""",
            (lease.run_id, lease.path, lease.token, lease.worker, lease.attempt),
        ).fetchone()
        if run["status"] not in ("running", "held") or step is None:
            raise Conflict("lease expired or superseded")
        return run, step

    def heartbeat(self, lease):
        with self._tx() as db:
            self.fence(db, lease)
            db.execute(
                """UPDATE dw_steps SET due_at=clock_timestamp()+%s*interval '1 second'
                   WHERE run_id=%s AND path=%s""",
                (self.lease_seconds, lease.run_id, lease.path),
            )

    @contextmanager
    def maintain(self, lease):
        # The claim may have committed long before the response arrived.
        # Check ownership again before starting a handler on this host.
        self.heartbeat(lease)
        stop = threading.Event()

        def renew():
            while not stop.wait(self.lease_seconds / 3):
                try:
                    self.heartbeat(lease)
                except (Conflict, KeyError):
                    return
                except psycopg.Error:
                    # Only a DB-time fence may authorize a write after connectivity loss.
                    continue

        thread = threading.Thread(target=renew, daemon=True, name="durable-heartbeat")
        thread.start()
        try:
            yield Activity(self, lease)
        finally:
            stop.set()
            thread.join()

    def complete(self, lease, output, *, db=None):
        with self._tx(db) as db:
            run, _ = self.fence(db, lease)
            _save_result(db, lease.run_id, lease.path, output)
            _advance(db, run)

    def fail(self, lease, error, *, db=None):
        with self._tx(db) as db:
            run, step = self.fence(db, lease)
            self._failure(
                db, run, step, type(error).__name__, uncertain=isinstance(error, UnknownOutcome)
            )

    def reconcile(self, tenant, run_id, path, key, actor, output, *, db=None):
        """Accept a verified external receipt, never dispatch a held effect again."""
        payload = {"actor": _identifier(actor), "output": output}
        with self._tx(db) as db:
            run = self._run(db, tenant, run_id)
            row = db.execute(
                """SELECT kind='receipt' AND name=%s AND payload=%s AS matches
                   FROM dw_inbox WHERE run_id=%s AND request_key=%s""",
                (path, _json(payload), run_id, _identifier(key)),
            ).fetchone()
            if row:
                if not row["matches"]:
                    raise Conflict("receipt key already bound")
                return
            if (
                run["status"] not in ("held", "failed")
                or not db.execute(
                    "SELECT 1 FROM dw_steps WHERE run_id=%s AND path=%s AND status='held' AND reconcilable",
                    (run_id, path),
                ).fetchone()
            ):
                raise Conflict("step is not awaiting reconciliation")
            db.execute(
                """INSERT INTO dw_inbox(run_id,request_key,kind,name,payload,consumed_by)
                   VALUES(%s,%s,'receipt',%s,%s,%s)""",
                (run_id, key, path, Jsonb(payload), path),
            )
            _event(db, run_id, "reconciled", path, actor=actor)
            _save_result(db, run_id, path, output)
            if (
                run["status"] == "held"
                and not db.execute(
                    "SELECT 1 FROM dw_steps WHERE run_id=%s AND status='held'",
                    (run_id,),
                ).fetchone()
            ):
                db.execute("UPDATE dw_runs SET status='running',error=NULL WHERE id=%s", (run_id,))
                run["status"] = "running"
                _advance(db, run)

    def checkpoint(self, lease, name, inputs, perform):
        """Journal a deterministic local substep of a replayable activity."""
        if "/" in _identifier(name) or name.startswith("@virtax-"):
            raise ValueError("expected a single, non-reserved checkpoint name")
        return self._checkpoint(lease, name, inputs, perform)

    def _checkpoint(self, lease, name, inputs, perform):
        path = f"{lease.path}/{name}"
        with self._tx() as db:
            self.fence(db, lease)
            row = db.execute(
                """SELECT status,input=%s AS matches,output,attempt FROM dw_steps
                   WHERE run_id=%s AND path=%s AND kind='checkpoint'""",
                (_json(inputs), lease.run_id, path),
            ).fetchone()
            if row:
                if not row["matches"]:
                    raise Conflict("checkpoint input changed")
                if row["status"] == "succeeded":
                    _event(db, lease.run_id, "reused", path)
                    return row["output"]
                if row["attempt"] >= lease.attempt:
                    raise Conflict("duplicate checkpoint in progress")
            db.execute(
                """INSERT INTO dw_steps(run_id,path,input,kind,status,attempt,worker)
                   VALUES(%s,%s,%s,'checkpoint','waiting',%s,%s)
                   ON CONFLICT(run_id,path) DO UPDATE SET attempt=excluded.attempt,worker=excluded.worker""",
                (lease.run_id, path, Jsonb(inputs), lease.attempt, lease.worker),
            )
            _event(db, lease.run_id, "checkpoint", path, attempt=lease.attempt)
        output = perform()
        with self._tx() as db:
            self.fence(db, lease)
            _save_result(db, lease.run_id, path, output)
        return output

    def tick(self, worker, handlers, *, skip_locked=False):
        """Advance due waits or execute one registered activity outside the transaction."""
        # Matching by activity name alone would let a plain worker cold-start
        # a Point activity, or let a plain graph allocate a native guest.
        points = [name for name, fn in handlers.items() if isinstance(fn, PointActivity)]
        ordinary = [name for name in handlers if name not in points]
        with self._tx() as db:
            lease, worked = self._dispatch(
                db, _identifier(worker), ordinary, skip_locked=skip_locked, points=points
            )
        if lease is None:
            return worked
        with self.maintain(lease) as ctx:
            try:
                output = handlers[lease.name](ctx, lease.input)
            except Exception as exc:
                self.fail(lease, UnknownOutcome() if lease.name in points else exc)
            else:
                try:
                    graph.check_value(output)
                except ValueError:
                    # An invalid return value cannot prove that an effect failed.
                    self.fail(lease, UnknownOutcome())
                else:
                    self.complete(lease, output)
        return True

    def serve(self, worker, handlers, stop, *, poll_seconds=0.2):
        """Drive a queue until a threading.Event is set. Run one loop per worker."""
        while not stop.is_set():
            try:
                if self.tick(worker, handlers, skip_locked=True):
                    continue
            except (Conflict, *TRANSIENT_ERRORS):
                # Lost ownership or connection. Recovery is driven by the durable deadline.
                pass
            stop.wait(poll_seconds)
