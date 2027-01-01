"""Opt-in Virtax continuation for one duration Activity on a dedicated pair.

The durable lease admits native intents. Relay's command ledger owns allocations,
observation after an ambiguous RPC, and validation of the full guest state.
"""

import time

from durable import PointActivity, UnknownOutcome

from . import workload
from .actions import lock_run
from .controller import Command, Start, Worker, submit
from .db import policy
from .pair_pool import NODES, SOURCE, TARGET, require, summary
from .provider import ReviewRequired


def _identity(ctx):
    return dict(tenant=ctx.lease.tenant, workflow_id=ctx.lease.run_id, path=ctx.lease.path)


def _start_key(identity):
    return f"activity/{identity['workflow_id']}/{identity['path']}"


def _fence(db, ctx):
    run, step = ctx.engine.fence(db, ctx.lease)
    require(
        run["status"] == "running"
        and step["checkpoint_mode"] == "virtax-point"
        and step["name"] == ctx.lease.name
        and workload.same_state(step["input"], ctx.lease.input),
        "Inactive Activity",
    )


def _guard(db, rid, tenant):
    run = lock_run(db, rid)
    require(
        run
        and run["tenant"] == tenant
        and run["provider"] == "virtax"
        and run["task"] == "duration"
        and not db.execute("SELECT 1 FROM runs WHERE provider='virtax' AND id<>%s", (rid,)).fetchone(),
        "Expected a dedicated native ledger",
    )
    current = policy(db, rid)
    require(
        run["budget_limit"] == 0 and current["version"] == 2 and not current["allowed"],
        "Activity policy changed",
    )


def _machine(result, generation):
    return dict(
        branch_id=result["branch_id"],
        generation=generation,
        machine_id=result["machine_id"],
        disk_id=result["disk_id"],
        worker_id=result["worker_id"],
        state=summary(result["state"]),
    )


def _origin(db, rid, identity, source_worker):
    """Reconstruct the committed receipt, independently of caller-supplied IDs."""
    _guard(db, rid, identity["tenant"])
    rows = db.execute(
        """SELECT c.*,p.id AS owner,s.id AS machine_owner,s.result AS source,q.result AS quick
           FROM checkpoints c
           JOIN resources r ON r.run_id=c.run_id AND r.id=c.point_id AND r.kind='point'
           JOIN operations p ON p.run_id=c.run_id AND p.id=r.operation_id
           JOIN operations s ON s.run_id=c.run_id AND s.kind='start'
           JOIN operations q ON q.run_id=c.run_id AND q.request_key='quick' AND q.kind='mutate'
           JOIN resources m ON m.run_id=c.run_id AND m.operation_id=s.id AND m.kind='machine'
           WHERE c.run_id=%s AND c.generation=1 AND NOT c.simulated
             AND p.kind='checkpoint' AND p.request_key='capture' AND p.status='succeeded'
             AND s.seq<q.seq AND q.seq<p.seq
             AND NOT EXISTS (SELECT 1 FROM checkpoints newer WHERE newer.run_id=c.run_id AND newer.id<>c.id)
             AND p.result->>'evidence'='verified before capture'
             AND p.result->>'point_id'=c.point_id AND p.result->>'checkpoint_id'=c.id
             AND s.request_key=%s AND s.status='succeeded' AND q.status='succeeded'
             AND s.result->>'branch_id'=c.branch_id AND s.result->>'machine_id'=m.id
             AND s.result->>'disk_id'=m.disk_id AND q.result->>'branch_id'=c.branch_id""",
        (rid, identity["tenant"] + "/" + _start_key(identity)),
    ).fetchall()
    require(len(rows) == 1, "Unknown Activity Point")
    row = rows[0]
    source, state = row["source"], row["state"]
    require(
        source["worker_id"] == source_worker
        and workload.same_state(state, row["quick"]["state"])
        and workload.same_state(state, workload.execute("quick", source["state"])),
        "Point evidence changed",
    )
    receipt = dict(
        _machine(source, 1),
        **identity,
        run_id=rid,
        ready=True,
        point_id=row["point_id"],
        checkpoint_id=row["id"],
        state=summary(state),
    )
    return receipt, row


def _branch(db, rid, expected, owner):
    row = db.execute(
        """SELECT b.*,r.operation_id AS owner,r.disk_id FROM branches b
           JOIN resources r ON r.run_id=b.run_id AND r.id=b.machine_id AND r.kind='machine'
           WHERE b.run_id=%s AND b.id=%s AND b.phase='running'
             AND NOT r.destroyed AND NOT r.removing""",
        (rid, expected["branch_id"]),
    ).fetchone()
    require(
        row
        and row["owner"] == owner
        and all(row[k] == expected[k] for k in ("generation", "machine_id", "worker_id", "disk_id"))
        and workload.same_state(summary(row["state"]), expected["state"]),
        "Stale Activity machine",
    )
    return row


def _operation(db, rid, key):
    return db.execute(
        "SELECT * FROM operations WHERE run_id=%s AND request_key=%s", (rid, key)
    ).fetchone()


class _Dispatch:
    """Recheck the lease after the worker claims an intent, including after pre-capture inspection."""

    def __init__(self, bridge, ctx, op, tenant):
        self.bridge, self.ctx, self.op, self.tenant = bridge, ctx, op, tenant

    def apply(self, kind, oid, args, **options):
        op = self.op
        verifying = op["kind"] == "checkpoint" and kind == "inspect"
        expected_id = op["id"] + ("-verify" if verifying else "")
        if (
            oid != expected_id
            or args["run_id"] != op["run_id"]
            or (not verifying and op["kind"] != kind)
        ):
            raise ReviewRequired("Unexpected native intent")
        with self.bridge.db.connect() as db, db.transaction():
            if self.ctx is not None:
                _fence(db, self.ctx)
            _guard(db, op["run_id"], self.tenant)
        return self.bridge.adapter.apply(kind, oid, args, **options)


class ActivityPoint:
    """Bind one native installation and ledger. A workflow checkpoint stores the receipt."""

    def __init__(self, database, adapter):
        self.db, self.adapter = database, adapter
        self.source = getattr(adapter, "source", SOURCE)
        self.target = getattr(adapter, "target", TARGET)
        self.healthy = dict.fromkeys(getattr(adapter, "workers", NODES), "alive")
        self.lost = {**self.healthy, self.source: "dead"}
        require(
            self.source != self.target and {self.source, self.target} <= self.healthy.keys(),
            "Invalid placement",
        )
        database.migrate()
        database.bind_native(adapter.endpoint)

    def handler(self):
        """Use the persisted receipt on redelivery, even in a fresh process."""

        def recover(ctx, checkpoint):
            # The database lease may expire before Virtax declares the host lost.
            deadline = time.monotonic() + 125
            while self.adapter.health() != self.lost:
                if time.monotonic() >= deadline:
                    raise UnknownOutcome("Source loss not confirmed")
                time.sleep(1)
            return self.restore(ctx, checkpoint)

        def resume(ctx, inputs, checkpoint, guest):
            return self.finish(ctx, checkpoint, guest)

        return PointActivity(self.prepare, recover, resume)

    def _settle(self, ctx, op, tenant):
        worker = Worker(self.db, "virtax", _Dispatch(self, ctx, op, tenant))
        deadline = time.monotonic() + 130
        while op["status"] in {"pending", "running", "queued"}:
            if time.monotonic() >= deadline:
                raise UnknownOutcome("Native operation needs reconciliation")
            with self.db.connect() as db, db.transaction():
                if ctx is not None:
                    _fence(db, ctx)
                _guard(db, op["run_id"], tenant)
                require(
                    not db.execute(
                        """SELECT 1 FROM operations WHERE run_id=%s AND id<>%s AND status<>'succeeded'
                           AND (%s OR status IN ('queued','pending','running'))""",
                        (op["run_id"], op["id"], ctx is not None),
                    ).fetchone(),
                    "Unresolved native operation",
                )
            if not worker.tick():
                time.sleep(0.16)
            with self.db.connect() as db:
                op = _operation(db, op["run_id"], op["request_key"])
        if op["status"] != "succeeded":
            raise UnknownOutcome(f"Native {op['kind']} requires review")
        return op["result"]

    def _source(self, ctx, rid):
        with self.db.connect() as db, db.transaction():
            _fence(db, ctx)
            receipt, row = _origin(db, rid, _identity(ctx), self.source)
            branch = _branch(db, rid, receipt, row["machine_owner"])
            require(
                workload.same_state(branch["state"], row["state"])
                and not db.execute(
                    """SELECT 1 FROM resources WHERE run_id=%s AND (destroyed OR removing)
                       UNION ALL SELECT 1 FROM operations WHERE run_id=%s AND
                       (status<>'succeeded' OR kind NOT IN ('start','policy','mutate','checkpoint'))""",
                    (rid, rid),
                ).fetchone(),
                "Source is no longer current",
            )
        self.adapter.check_points(branch, [row])
        return receipt

    def prepare(self, ctx):
        """Start on the source, test the quick edit, then capture a shared-ready Point."""
        identity = _identity(ctx)
        tenant, key = identity["tenant"], _start_key(identity)
        self.adapter.active = self.source
        with self.db.connect() as db, db.transaction():
            _fence(db, ctx)
            require(ctx.lease.attempt == 1, "Cannot cold-start a recovery delivery")
            prior = db.execute(
                "SELECT 1 FROM operations WHERE kind='start' AND request_key=%s", (tenant + "/" + key,)
            ).fetchone()
        if not prior:
            self.adapter.inspect_pool()
        require(self.adapter.health() == self.healthy, "All workers must be healthy")
        with self.db.connect() as db, db.transaction():
            _fence(db, ctx)
            db.execute("SELECT pg_advisory_xact_lock(204183)")
            start = submit(db, "virtax", key, Start(provider="virtax"), tenant=tenant)
            rid = start["run_id"]
            if not prior:
                db.execute("UPDATE runs SET budget_limit=0 WHERE id=%s", (rid,))
                submit(
                    db, "virtax", "no-effects", Command(kind="policy", allowed=False), rid, tenant=tenant
                )
            _guard(db, rid, tenant)
        source = self._settle(ctx, start, tenant)
        require(source["worker_id"] == self.source, "Unexpected source")
        old = dict(branch_id=source["branch_id"], generation=1)
        for request, command in (
            ("quick", Command(kind="mutate", strategy="quick", **old)),
            ("capture", Command(kind="checkpoint", **old)),
        ):
            with self.db.connect() as db, db.transaction():
                _fence(db, ctx)
                _guard(db, rid, tenant)
                op = submit(db, "virtax", request, command, rid, tenant=tenant)
            self._settle(ctx, op, tenant)
        receipt = self._source(ctx, rid)
        require(self.adapter.health() == self.healthy, "Source lost during capture")
        return receipt

    def restore(self, ctx, checkpoint):
        """Fence generation one and dispatch exactly one restore intent on the survivor."""
        rid, tenant = checkpoint["run_id"], ctx.lease.tenant
        require(self.adapter.health() == self.lost, "Restore requires confirmed source loss")
        with self.db.connect() as db, db.transaction():
            _fence(db, ctx)
            require(ctx.lease.attempt == 2, "Restore requires a recovery delivery")
            prior = _operation(db, rid, "restore")
        if not prior:
            require(workload.same_state(self._source(ctx, rid), checkpoint), "Point receipt mismatch")
        with self.db.connect() as db, db.transaction():
            _fence(db, ctx)
            receipt, row = _origin(db, rid, _identity(ctx), self.source)
            require(workload.same_state(receipt, checkpoint), "Point receipt mismatch")
            if not _operation(db, rid, "restore"):
                require(
                    not db.execute(
                        "SELECT 1 FROM operations WHERE run_id=%s AND status<>'succeeded'", (rid,)
                    ).fetchone(),
                    "Unresolved work",
                )
                _branch(db, rid, receipt, row["machine_owner"])
                require(
                    db.execute(
                        """UPDATE branches SET phase='uncertain',worker_id=NULL
                       WHERE run_id=%s AND id=%s AND generation=1 AND phase='running' AND worker_id=%s""",
                        (rid, receipt["branch_id"], self.source),
                    ).rowcount
                    == 1,
                    "Stale generation",
                )
            op = submit(
                db,
                "virtax",
                "restore",
                Command(
                    kind="restore",
                    branch_id=receipt["branch_id"],
                    generation=1,
                    checkpoint_id=receipt["checkpoint_id"],
                ),
                rid,
                tenant=tenant,
            )
        self.adapter.active = self.target
        result = self._settle(ctx, op, tenant)
        require(
            result["worker_id"] == self.target
            and result["machine_id"] != receipt["machine_id"]
            and result["disk_id"] != receipt["disk_id"]
            and not result["allowed"]
            and result["policy_version"] == 2
            and workload.same_state(result["state"], row["state"])
            and self.adapter.health() == self.lost,
            "Replacement did not preserve guest evidence",
        )
        return _machine(result, 2)

    def finish(self, ctx, checkpoint, restored):
        """Continue on the active resident without replaying the baseline or quick edit."""
        rid, tenant = checkpoint["run_id"], ctx.lease.tenant
        recovery = ctx.lease.attempt == 2
        self.adapter.active = self.target if recovery else self.source
        require(
            self.adapter.health() == (self.lost if recovery else self.healthy),
            "Unexpected placement change",
        )
        with self.db.connect() as db, db.transaction():
            _fence(db, ctx)
            receipt, row = _origin(db, rid, _identity(ctx), self.source)
            require(workload.same_state(receipt, checkpoint), "Point receipt mismatch")
            restore = _operation(db, rid, "restore")
            if recovery:
                require(
                    restore
                    and restore["status"] == "succeeded"
                    and restore["params"]["checkpoint_id"] == receipt["checkpoint_id"]
                    and workload.same_state(restore["result"]["state"], row["state"])
                    and workload.same_state(_machine(restore["result"], 2), restored),
                    "Invalid restore receipt",
                )
                owner, guest = restore["id"], restored
            else:
                require(not restore and workload.same_state(restored, receipt), "Invalid source receipt")
                owner, guest = row["machine_owner"], _machine(receipt, 1)
            if not _operation(db, rid, "continue"):
                branch = _branch(db, rid, guest, owner)
                if recovery:
                    require(
                        branch["checkpoint_id"] == receipt["checkpoint_id"], "Unexpected parent Point"
                    )
            op = submit(
                db,
                "virtax",
                "continue",
                Command(
                    kind="mutate",
                    strategy="robust",
                    branch_id=receipt["branch_id"],
                    generation=guest["generation"],
                ),
                rid,
                tenant=tenant,
            )
        state = self._settle(ctx, op, tenant)["state"]
        require(
            workload.same_state(state, workload.execute("robust", row["state"]))
            and state["progress"] == 3
            and state["passed"] == state["total"] == 8,
            "Unexpected continuation result",
        )
        final = dict(guest, state=summary(state))
        with self.db.connect() as db, db.transaction():
            _fence(db, ctx)
            _guard(db, rid, tenant)
            _branch(db, rid, final, owner)
        return final

    def cleanup(self, checkpoint):
        """Explicit supervisor action, only after the original host rejoins."""
        rid, tenant = checkpoint["run_id"], checkpoint["tenant"]
        require(self.adapter.health() == self.healthy, "Await source rejoin")
        identity = {k: checkpoint[k] for k in ("tenant", "workflow_id", "path")}
        with self.db.connect() as db, db.transaction():
            require(
                db.execute(
                    """SELECT 1 FROM dw_steps s JOIN dw_runs w ON w.id=s.run_id
                   WHERE s.run_id=%s AND s.path=%s AND w.tenant=%s
                     AND s.checkpoint_mode='virtax-point' AND s.status IN ('succeeded','failed','held')
                   FOR UPDATE OF w""",
                    (identity["workflow_id"], identity["path"], tenant),
                ).fetchone(),
                "Activity is still active",
            )
            receipt, _ = _origin(db, rid, identity, self.source)
            require(workload.same_state(receipt, checkpoint), "Point receipt mismatch")
            resources = db.execute(
                """SELECT r.id,o.request_key FROM resources r JOIN operations o
                   ON o.id=r.operation_id AND o.run_id=r.run_id
                   WHERE r.run_id=%s AND NOT r.destroyed ORDER BY r.kind,r.id""",
                (rid,),
            ).fetchall()
            require(
                all(
                    r["request_key"] in {tenant + "/" + _start_key(identity), "capture", "restore"}
                    for r in resources
                ),
                "Unknown allocation",
            )
        for obj in resources:
            with self.db.connect() as db, db.transaction():
                _guard(db, rid, tenant)
                op = submit(
                    db,
                    "virtax",
                    "release-" + obj["id"],
                    Command(kind="destroy", resource_id=obj["id"]),
                    rid,
                    tenant=tenant,
                )
            self._settle(None, op, tenant)
        empty = self.adapter.empty()
        require(not any(empty.values()), "Inventory not empty")
        return empty
