"""An opt-in policy for one bounded run on a dedicated two-worker installation.

The normal operation ledger, reconciler and SDK adapter still own every write.
The only browser intents are enrollment, admission and final resource release.
"""

import copy
import json
import threading
import time
from datetime import datetime, timezone

import virtax

from scripts.compute_check import CLUSTER_BUILD, cluster_report

from . import native, workload
from .actions import lock_run
from .controller import Command, Conflict, Start, Worker, submit
from .db import snapshot
from .provider import ReviewRequired

SOURCE, TARGET = "worker-1", "worker-0"
NODES = [SOURCE, TARGET]
SDK = "0.1.25"


def require(condition, text):
    if not condition:
        raise Conflict(text)


def summary(state):
    return {k: state[k] for k in ("marker", "progress", "strategy", "sha256", "passed", "total")}


def inventory(client):
    return dict(
        machines=len(client.machine.list()),
        points=len(client.point.list()),
        writable=len(client.disk.list(frozen=False)),
        frozen=len(client.disk.list(frozen=True)),
    )


class PinnedMachines:
    """The SDK placement is a hard request. No implicit automatic placement."""

    def __init__(self, machines, source=SOURCE, target=TARGET):
        self.machines = machines
        self.source, self.target = source, target

    def __getattr__(self, name):
        return getattr(self.machines, name)

    def create(self, start, *, labels, **options):
        kind = labels.get("relay-kind")
        if kind == "start" and isinstance(start, virtax.FromOci):
            node = self.source
        elif (
            kind == "restore"
            and isinstance(start, virtax.FromPoint)
            and labels.get("relay-point") == start.point
        ):
            node = self.target
        else:
            raise ReviewRequired("Unexpected allocation")
        return self.machines.create(start, on=node, labels=labels, **options)


class PinnedClient:
    def __init__(self, client, source=SOURCE, target=TARGET):
        self.client = client
        self.machine = PinnedMachines(client.machine, source, target)

    def __getattr__(self, name):
        return getattr(self.client, name)


class PairAdapter(native.NativeProvider):
    source, target = SOURCE, TARGET
    workers = NODES

    def __init__(self):
        super().__init__()
        require(self.endpoint.startswith("cluster:"), "Expected the local two-worker control")
        self.client = PinnedClient(self.client, self.source, self.target)
        self.active = self.source

    def _report(self):
        self._verify_topology("inspect", {})
        return cluster_report(self.client.cluster, False)

    def inspect_pool(self):
        checks, ver, nodes, pool = self._report()
        require(
            virtax.__version__ == SDK
            and ver.build == CLUSTER_BUILD
            and all(c["ok"] is True for c in checks),
            "Incompatible cluster",
        )
        workers = {n.name: n for n in nodes.members if n.kind == "worker"}
        require(
            set(workers) == set(self.workers)
            and len({n.at for n in workers.values()}) == len(self.workers),
            "Unexpected worker membership",
        )
        free = sum(v.size - v.used for v in pool.volumes) - pool.reserve
        require(
            free >= 8 << 30 and not any(inventory(self.client).values()),
            "Requires an empty dedicated pool with headroom",
        )
        return dict(
            version=SDK,
            checks=checks,
            pool_bytes=free,
            nodes=[
                dict(
                    id=name,
                    cpu=workers[name].cpus,
                    memory_mib=workers[name].memory_total // (1 << 20),
                    health=workers[name].health,
                )
                for name in self.workers
            ],
        )

    def health(self):
        return self._health(self.client.cluster.nodes())

    def _health(self, nodes):
        members = [n for n in nodes.members if n.kind == "worker"]
        require(
            len(members) == len(self.workers) and {n.name for n in members} == set(self.workers),
            "Cluster membership changed",
        )
        target = next(n for n in members if n.name == self.target)
        require(
            target.membership == "serving" and target.placement == "included" and not target.held,
            "Target ineligible",
        )
        return {n.name: n.health for n in members}

    def apply(self, kind, op_id, args, **kw):
        if kind not in {"start", "checkpoint", "mutate", "restore", "inspect", "destroy"}:
            raise ReviewRequired("Trial operation not permitted")
        if kind == "restore" and (
            self.active != self.target
            or self.health()
            != {name: "dead" if name == self.source else "alive" for name in self.workers}
        ):
            raise ReviewRequired("Restore requires confirmed source loss")
        if kind in {"mutate", "inspect", "checkpoint"} and self._machine(args).on != self.active:
            raise ReviewRequired("Inactive placement")
        result = super().apply(kind, op_id, args, **kw)
        if kind in {"start", "restore", "inspect", "mutate"} and result["worker_id"] != self.active:
            raise ReviewRequired("Unexpected placement")
        return result

    def check_points(self, branch, rows):
        mid = branch["machine_id"]
        items = self.client.point.list(of=mid)
        require(
            len(items) == len(rows) and {p.id for p in items} == {r["point_id"] for r in rows},
            "Untracked Point",
        )
        for row in rows:
            p = native._owned(self.client.point.get(row["point_id"]), branch["run_id"], row["owner"])
            require(
                p.of == mid
                and p.id == row["point_id"]
                and len(p.disks) == 1
                and p.disks[0].name == "boot",
                "Point lineage mismatch",
            )
            native._ready(p)
        vm = self.client.machine.get(mid)
        native._owned(vm, branch["run_id"], branch["owner"])
        require(
            vm.id == mid
            and native._boot(vm) == branch["disk_id"]
            and vm.on == self.source
            and not vm.moving
            and not vm.arriving,
            "Source placement changed",
        )
        require([m.id for m in self.client.machine.list(on=self.source)] == [mid], "Source not isolated")

    def empty(self):
        return inventory(self.client)


class Trial:
    def __init__(self, database, adapter, folder):
        self.db, self.adapter, self.folder = database, adapter, folder
        self.db.migrate()
        self.db.bind_native(adapter.endpoint)
        self.worker = Worker(database, "virtax", adapter)
        self.lock = threading.RLock()
        self.origin = time.monotonic_ns()
        self.keys = {}
        with self.db.connect() as db:
            require(not db.execute("SELECT 1 FROM runs").fetchone(), "Fresh trial only")
        self.data = dict(
            stage="inventory",
            run_id=None,
            worker=None,
            generation=1,
            points=[],
            source=None,
            restored=None,
            final=None,
            chosen=None,
            events=[],
            safe_to_drain=False,
            error=None,
            **adapter.inspect_pool(),
        )
        self.rid = None
        self.emit("inventory", "Two compatible workers and an empty shared pool")

    def save(self, name, data):
        path = self.folder / (name + ".tmp")
        path.write_text(json.dumps(data, default=str, indent=2) + "\n")
        path.replace(self.folder / (name + ".json"))

    def emit(self, kind, detail, **fields):
        with self.lock:
            self.data.update(stage=kind, **fields)
            self.data["events"].append(
                dict(
                    kind=kind,
                    detail=detail,
                    ms=round((time.monotonic_ns() - self.origin) / 1e6, 3),
                    at=datetime.now(timezone.utc).isoformat(),
                )
            )
            self.save("report", self.data)
            if self.rid:
                with self.db.connect() as db:
                    self.save("ledger", snapshot(db, lock_run(db, self.rid)))

    def read(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def command(self, name, key):
        with self.lock:
            if key in self.keys:
                require(self.keys[key] == name, "Intent key reused")
                return self.read()
            expected = {"link": "inventory", "run": "linked", "release": "rejoined"}
            require(self.data["stage"] == expected[name], "Action unavailable for current stage")
            if name == "link":
                self.emit(
                    "linked", "Owner approved worker-1 and worker-0", **self.adapter.inspect_pool()
                )
            elif name == "run":
                self.adapter.inspect_pool()
                with self.db.connect() as db, db.transaction():
                    op = submit(db, "virtax", key, Start(provider="virtax"), tenant="atlas")
                    rid = op["run_id"]
                    db.execute("UPDATE runs SET budget_limit=0 WHERE id=%s", (rid,))
                    submit(
                        db,
                        "virtax",
                        "disable-effects",
                        Command(kind="policy", allowed=False),
                        rid,
                        tenant="atlas",
                    )
                self.rid = rid
                self.emit("queued", "One synthetic duration task · external effects off", run_id=rid)
                threading.Thread(
                    target=self.guard, args=(lambda: self.execute(op),), daemon=True
                ).start()
            else:
                self.emit("releasing", "Releasing the two owned VMs and their Points")
                threading.Thread(target=self.guard, args=(self.release,), daemon=True).start()
            self.keys[key] = name
            return self.read()

    def guard(self, task):
        try:
            task()
        except Exception as exc:
            # No automatic create retry, no raw SDK failure text in the UI.
            self.emit(
                "blocked",
                "Manual review required. Inspect the original ledger.",
                error=type(exc).__name__,
            )

    def settle(self, op, expected="succeeded"):
        deadline = time.monotonic() + 130
        while time.monotonic() < deadline:
            if not self.worker.tick():
                time.sleep(0.16)
            with self.db.connect() as db:
                row = db.execute("SELECT * FROM operations WHERE id=%s", (op["id"],)).fetchone()
            if row["status"] not in {"pending", "running", "queued"}:
                require(row["status"] == expected, "Unexpected operation outcome")
                return row
        raise TimeoutError

    def issue(self, key, kind, expected="succeeded", **body):
        with self.db.connect() as db:
            op = submit(db, "virtax", key, Command(kind=kind, **body), self.rid, tenant="atlas")
        return self.settle(op, expected)

    def lineage(self):
        with self.db.connect() as db:
            (branch,) = db.execute(
                """SELECT b.*,r.operation_id AS owner,r.disk_id FROM branches b
                JOIN resources r ON r.run_id=b.run_id AND r.id=b.machine_id
                WHERE b.run_id=%s AND b.generation=1 AND b.phase='running' AND b.worker_id=%s
                AND NOT r.destroyed AND NOT r.removing""",
                (self.rid, SOURCE),
            ).fetchall()
            rows = db.execute(
                """SELECT c.*,o.id AS owner,o.seq FROM checkpoints c
                JOIN resources r ON r.id=c.point_id AND r.run_id=c.run_id AND r.kind='point'
                JOIN operations o ON o.id=r.operation_id AND o.run_id=c.run_id
                WHERE c.run_id=%s AND c.branch_id=%s AND c.generation=1 AND NOT c.simulated
                  AND NOT r.destroyed AND NOT r.removing AND o.kind='checkpoint' AND o.status='succeeded'
                  AND o.result->>'evidence'='verified before capture' AND o.result->>'point_id'=c.point_id
                  AND o.result->>'checkpoint_id'=c.id ORDER BY o.seq""",
                (self.rid, branch["id"]),
            ).fetchall()
        self.adapter.check_points(branch, rows)
        return branch, rows

    def prepare(self, op):
        start = self.settle(op)["result"]
        self.old = dict(branch_id=start["branch_id"], generation=1)
        mid = start["machine_id"]
        state = start["state"]
        self.emit(
            "running",
            "Baseline guest on worker-1",
            worker=SOURCE,
            source=dict(machine_id=mid, **summary(state)),
        )
        for i, strategy in enumerate(("quick", "robust"), 1):
            self.emit("capturing", f"Requesting Point at revision {i}")
            self.issue(f"capture-{i}", "checkpoint", **self.old)
            branch, rows = self.lineage()
            require(len(rows) == i and workload.same_state(rows[-1]["state"], state), "Invalid capture")
            pts = [dict(id=r["point_id"], ready=True, **summary(r["state"])) for r in rows]
            self.emit("running", f"Point {i} verified shared-ready", points=pts)
            state = self.issue(f"edit-{i}", "mutate", strategy=strategy, **self.old)["result"]["state"]
            self.emit(
                "running",
                f"Revision {i + 1} tested on worker-1",
                source=dict(machine_id=mid, **summary(state)),
            )
        branch, rows = self.lineage()
        require(
            len(rows) == 2
            and branch["state"]["progress"] == 3
            and self.adapter.health() == {s: "alive" for s in NODES},
            "Not safe to arm",
        )
        self.emit("armed", "Revision 3 observed. Latest shared Point holds revision 2.")

    def observe(self, expected, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            health = self.adapter.health()
            require(health[TARGET] == "alive", "Target unavailable")
            if health[SOURCE] == expected:
                return [dict(n, health=health[n["id"]]) for n in self.data["nodes"]]
            time.sleep(0.25)
        raise TimeoutError

    def recover(self):
        nodes = self.observe("dead", 125)
        self.emit("dead", "Virtax reports worker-1 dead", nodes=nodes)
        branch, rows = self.lineage()
        require(
            len(rows) == 2
            and self.data["points"]
            == [dict(id=r["point_id"], ready=True, **summary(r["state"])) for r in rows],
            "Readiness or lineage changed",
        )
        latest = rows[-1]
        with self.db.connect() as db, db.transaction():
            lock_run(db, self.rid)
            require(
                not db.execute(
                    """SELECT 1 FROM operations WHERE run_id=%s AND status<>'succeeded'""", (self.rid,)
                ).fetchone(),
                "Unresolved work",
            )
            require(
                db.execute(
                    """UPDATE branches SET phase='uncertain',worker_id=NULL WHERE run_id=%s AND id=%s
                AND generation=1 AND phase='running' AND machine_id=%s AND worker_id=%s""",
                    (self.rid, branch["id"], branch["machine_id"], SOURCE),
                ).rowcount
                == 1,
                "Stale generation",
            )
            op = submit(
                db,
                "virtax",
                "failover-1",
                Command(kind="restore", **self.old, checkpoint_id=latest["id"]),
                self.rid,
                tenant="atlas",
            )
        self.emit(
            "fenced",
            "Generation 1 fenced. Latest Point checked again.",
            worker=None,
            chosen=latest["point_id"],
        )
        self.adapter.active = TARGET
        self.emit("restoring", "Restoring revision 2 on worker-0")
        restored = self.settle(op)["result"]
        mid = restored["machine_id"]
        require(
            restored["worker_id"] == TARGET
            and mid != branch["machine_id"]
            and not restored["allowed"]
            and restored["policy_version"] == 2
            and self.adapter.health() == {SOURCE: "dead", TARGET: "alive"},
            "Unverified recovery",
        )
        self.emit(
            "verified",
            "Replacement verified. One edit must be replayed.",
            restored=dict(machine_id=mid, **summary(restored["state"])),
            worker=TARGET,
            generation=2,
        )
        self.issue("deny-stale", "mutate", expected="denied", strategy="baseline", **self.old)
        current = dict(branch_id=branch["id"], generation=2)
        final = self.issue("replay", "mutate", strategy="robust", **current)["result"]["state"]
        require(
            workload.same_state(final, branch["state"]) and final["passed"] == final["total"],
            "Replay diverged",
        )
        self.issue("keep-verified", "select", **current)
        require(
            self.adapter.health() == {SOURCE: "dead", TARGET: "alive"},
            "Source returned before completion",
        )
        self.emit(
            "complete",
            "Replayed one edit. 8/8 tests pass while worker-1 is dead.",
            final=dict(machine_id=mid, **summary(final)),
        )

    def execute(self, op):
        self.prepare(op)
        self.recover()
        nodes = self.observe("alive", 210)
        self.emit("rejoined", "Original worker back online. Generation 2 remains current.", nodes=nodes)

    def release(self):
        with self.db.connect() as db:
            resources = db.execute(
                "SELECT id FROM resources WHERE run_id=%s ORDER BY kind,id", (self.rid,)
            ).fetchall()
        for obj in resources:
            self.issue("release-" + obj["id"], "destroy", resource_id=obj["id"])
        empty = self.adapter.empty()
        require(not any(empty.values()), "Inventory not empty")
        self.emit("released", "Machines, Points and disks released", inventory=empty)
