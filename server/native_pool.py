"""One opted-in, local Virtax installation. No HTTP endpoint or remote command channel."""

import time

from . import compute
from .compatibility import GIB, SDK
from .controller import Conflict
from .provider import ReviewRequired


class NativePool:
    """A private Fleet ledger, one consented worker, one bounded job and no effects."""

    actions = frozenset({"pause", "resume", "select", "cancel", "revoke"})
    operations = frozenset(
        {"start", "checkpoint", "fork", "mutate", "inspect", "hibernate", "wake", "destroy"}
    )

    def __init__(self, adapter, node, installation):
        if not adapter.endpoint.startswith(f"one-server:{installation}@") or node != "worker-0":
            raise Conflict("Expected the explicitly confirmed one-server installation and worker")
        self.adapter = adapter
        self.node = node
        self.database = None
        self.observed = None
        self.last_good = None
        self.generation = None
        self.run_id = None

    def observe(self):
        import virtax

        from scripts.compute_check import CLUSTER_BUILD, cluster_report

        from .native import _require_local_address

        self.last_good = None
        if self.adapter is None or virtax.__version__ != SDK:
            raise Conflict("Local provider unavailable")
        self.adapter._verify_topology("inspect", {})
        checks, ver, nodes, storage = cluster_report(self.adapter.client.cluster, True)
        if ver.build != CLUSTER_BUILD or not all(c["ok"] is True for c in checks):
            raise Conflict("Native compatibility check failed")
        (worker,) = (n for n in nodes.members if n.kind == "worker")
        if worker.name != self.node:
            raise Conflict("Worker changed")
        # One-server installations may advertise a distinct locally assigned
        # worker address. Keep the SDK pinned to the original local control.
        try:
            _require_local_address(worker.at)
        except ValueError:
            raise Conflict("Selected worker is not assigned to this host") from None
        self.observed = dict(
            id="linux",
            kind="host",
            name="Virtax single server",
            version=SDK,
            build=ver.build,
            rules=ver.rules,
            checks=checks,
            compatible=True,
            capabilities=["Single worker"],
            pool_bytes=sum(d.size - d.used for d in storage.volumes) - storage.reserve,
            nodes=[
                dict(
                    id=worker.name,
                    name=worker.name,
                    arch=worker.has.architecture,
                    cpu=worker.cpus,
                    memory_mib=worker.memory_total // (1 << 20),
                    in_use_mib=worker.memory_in_use // (1 << 20),
                    membership=worker.membership,
                    health=worker.health,
                    placement=worker.placement,
                )
            ],
        )
        self.last_good = time.monotonic()
        return self.observed

    def inventory(self, tenant):
        return [self.observed] if tenant == "atlas" and self.observed else []

    def configure(self, database, actor, key, action, generation):
        if (
            actor.tenant != "atlas"
            or actor.role != "owner"
            or action not in {"link", "disconnect", "reconnect", "unlink"}
        ):
            raise Conflict("Owner and explicit pool operation required")
        if action in {"link", "reconnect"}:
            report = self.observe()
            if action == "link":
                node = report["nodes"][0]
                if node["memory_mib"] - node["in_use_mib"] < 4096 or report["pool_bytes"] < 12 * GIB:
                    raise Conflict("Insufficient headroom for this trial")
        cmd = compute.PoolChange(
            pool_id="linux",
            action=action,
            generation=generation,
            **({"nodes": [self.node]} if action == "link" else {}),
        )
        result = compute.configure(database, actor, key, cmd, inventory=self.inventory)
        (pool,) = result["pools"]
        return pool

    def check_ledger(self, db, rid=None):
        binding = db.execute("SELECT endpoint FROM native_binding").fetchone()
        if not binding or self.adapter is None or self.adapter.endpoint != binding["endpoint"]:
            raise Conflict("Different native installation")
        rows = db.execute("""SELECT r.id,r.provider,r.tenant,r.task,j.pool_id FROM runs r
                              LEFT JOIN fleet_jobs j ON j.run_id=r.id LIMIT 2""").fetchall()
        if (
            len(rows) > 1
            or (rid is not None and (not rows or rows[0]["id"] != rid))
            or any(
                (r["provider"], r["tenant"], r["task"], r["pool_id"])
                != ("virtax", "atlas", "duration", "linux")
                for r in rows
            )
        ):
            raise Conflict("Expected one isolated native ledger")
        self.run_id = rows[0]["id"] if rows else None

    def authorize(self, actor, body, rid):
        if actor.tenant != "atlas" or actor.role not in ("owner", "operator"):
            raise Conflict("Outside native scope")
        if rid is not None:
            if body.action not in self.actions:
                raise Conflict("Outside native trial")
        elif (
            body.pool_id != "linux"
            or not body.pool_generation
            or body.task != "duration"
            or body.model != "fixture"
            or body.priority
            or body.budget != 1
            or body.deadline_seconds > 600
        ):
            raise Conflict("Only the bounded duration job is supported")

    def refresh(self, database):
        if self.adapter is None:
            return
        self.database = database
        self.observe()
        # Only a successful live read can refresh a current grant. Never revive a stale pool.
        with database.connect() as db:
            db.execute(
                """UPDATE compute_pools SET last_seen=clock_timestamp()
                WHERE tenant='atlas' AND pool_id='linux' AND nodes=%s AND status='ready'
                AND last_seen>=statement_timestamp()-interval '45 seconds'""",
                ([self.node],),
            )

    def can_dispatch(self, db):
        if self.adapter is None or self.last_good is None or time.monotonic() - self.last_good >= 15:
            return False
        pools = compute.pool_rows(db, "atlas")
        if len(pools) != 1 or pools[0]["nodes"] != [self.node] or pools[0]["status"] != "ready":
            return False
        self.generation = pools[0]["generation"]
        return True

    def apply(self, kind, op_id, args, **kw):
        if (
            self.adapter is None
            or kind not in self.operations
            or not self.run_id
            or args.get("run_id") != self.run_id
            or self.generation is None
            or self.last_good is None
            or time.monotonic() - self.last_good >= 45
        ):
            raise ReviewRequired("No current native grant")
        with self.database.connect() as db:
            lease = db.execute(
                """SELECT j.operation_id FROM fleet_jobs j JOIN compute_pools cp
                     ON cp.tenant=j.tenant AND cp.pool_id=j.pool_id
                   WHERE j.run_id=%s AND j.tenant='atlas' AND j.slot=1 AND cp.status='ready'
                    AND cp.generation=%s AND cp.nodes=%s AND cp.pool_id='linux'
                    AND cp.last_seen>=statement_timestamp()-interval '45 seconds' """,
                (self.run_id, self.generation, [self.node]),
            ).fetchone()
            if not lease or op_id not in (lease["operation_id"], str(lease["operation_id"]) + "-verify"):
                raise ReviewRequired("Native operation lease changed")
        result = self.adapter.apply(kind, op_id, args, **kw)
        if (
            kind in {"start", "fork", "wake", "inspect", "mutate"}
            and result.get("worker_id") != self.node
        ):
            raise ReviewRequired("Placement outside the selected resource")
        return result

    def close(self):
        self.last_good = self.generation = None
        if self.adapter:
            self.adapter.close()
            self.adapter = None
