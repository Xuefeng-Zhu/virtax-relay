"""Opt-in Northwind workspace drill. The caller owns the cluster, DB and cleanup.

Use only with a pre-attested, fresh synthetic Docker EFI base on the private lab.
No provider credentials, branch writes, approval or delivery hooks live here.
"""

import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from server.hub import base
from server.hub.identity import digest, grant
from server.hub.jobs import Runner
from server.hub.lifecycle import enable
from server.hub.runtime import Journal
from server.hub.virtax import Virtax
from server.hub.worker import Worker
from server.hub_build import northwind_services, revision
from server.hub_virtax import devices, require
from server.native import _running


def _check_vm(lab, vm_id, oid, role, trial):
    c = lab.client
    vm = _running(c.machine.get(vm_id))
    labels = {"hub-role": role, "hub-op": oid, "relay-hub": trial}
    require(
        trial == lab.trial and vm.id == vm_id and labels.items() <= vm.labels.items(), "Changed VM owner"
    )
    disks, nets = devices(vm.shape)
    require(
        len(set(disks.values())) == 3 and nets and not c.port.list(machine=vm_id), "Unexpected devices"
    )
    for nic in nets.values():
        require(
            nic.egress is False
            and c.network.get(nic.network).extern is None
            and [m.id for m in c.machine.list(network=nic.network)] == [vm_id],
            "Unsealed guest network",
        )
    return vm


def _plan_worker(h, lab, base_id, source, challenge, initial, *, drop, on_explored=None):
    def tip(pid, sid):
        require((pid, sid) == (h.pid, h.sid), "Wrong project or service")
        return lab.commit_sha

    def build(op, guard):
        require(op["id"] == base_id and op["kind"] == "base_init", "Wrong base dispatch")
        guard()
        p = lab.placement_for(op, source, "inspect")
        vm = _check_vm(lab, source, base_id, "source", p.trial_id)
        require(vm.on == p.source_worker and p.source_id == source, "Base placement changed")
        require(lab.guest(source, "read", challenge) == initial, "Base changed")
        return dict(
            operation_id=base_id,
            commit_sha=lab.commit_sha,
            machine_id=source,
            services=lab.services,
            ready=True,
            synthetic_only=True,
            production_access=False,
            isolated=True,
        )

    def journal(op, guard):
        return Journal(h.database, op, "northwind-explore/" + op["id"], guard)

    def explore(op, machine, guard):
        require(
            drop and op["kind"] == "fork" and op["intent"]["read_only"] is True,
            "Exploration replay or write",
        )
        guard()
        checkpoint = Journal(h.database, op, "virtax/" + op["id"] + "/checkpoint", None)
        cut = checkpoint.state["points"][op["id"]]
        require(
            cut["machine_id"] == machine
            and cut["status"] == "ready"
            and cut["point_id"] != op["intent"]["point_id"],
            "No pre-exploration checkpoint",
        )
        sample = lab.guest(machine, "read", challenge)
        require(sample == initial, "Workspace differs from seeded base")
        order = sample["orders"][0]
        workload = dict(
            plan=f"Inspect order {order}, reproduce the {sample['cache']} cache state and check the dead-letter queue.",
            exploration=["orders", "cache", "backlog"],
            writes=0,
        )
        if getattr(lab, "state", {}).get("refund_trial") is True:
            workload.update(
                plan="Reproduce two full refunds on order 1105, enforce one refund per order and verify worker effects.",
                exploration=["refund_orders", "refunds", "effects"],
            )
        record = journal(op, guard)
        require(record.version is None, "Duplicate exploration")
        record(
            SimpleNamespace(operation_id=op["id"]),
            "northwind-explored",
            dict(machine=machine, checkpoint=cut["point_id"], sample=digest(sample), workload=workload),
        )
        if on_explored is not None:
            on_explored()
        raise TimeoutError("Deliberately lost worker reply after durable exploration")

    def lookup(op, machine):
        require(not drop and op["kind"] == "fork", "Unexpected workload lookup")
        data = journal(op, None).state
        points = Journal(h.database, op, "virtax/" + op["id"] + "/checkpoint", None).state["points"]
        require(
            data["machine"] == machine
            and data["checkpoint"] == points[op["id"]]["point_id"]
            and data["sample"] == digest(lab.guest(machine, "read", challenge)) == digest(initial),
            "Workspace changed before reconciliation",
        )
        return data["workload"]

    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest, workload_lookup=lookup)
    drivers = platform.workspace_drivers(SimpleNamespace(run=explore), SimpleNamespace(build=build), tip)
    worker = Worker(h.database, "northwind-initial" if drop else "northwind-replacement", drivers)
    worker.runner = Runner(h.database, seconds=300)
    return worker


def wait_for_recovery(worker, pid, oid, timeout):
    """Wait for actual lease expiry. Never backdate the heartbeat or replay the write."""
    end = time.monotonic() + timeout
    while True:
        worker.runner.recover_expired(pid, oid)
        with worker.runner.database.connect() as db:
            row = db.execute(
                "SELECT status FROM hub_operation WHERE project_id=%s AND id=%s", (pid, oid)
            ).fetchone()
        require(row and row["status"] in ("running", "held"), "Unexpected dispatch result")
        if row["status"] == "held":
            return row
        require(time.monotonic() < end, "Worker lease remained active")
        time.sleep(0.25)


def run(h, lab, *, resume=False, crash=None, archive=False, wake=False, refund=False):
    """Publish a private development base and verify one task, including one lost reply."""
    services = lab.services
    revision(services)
    require(services.keys() == {"api", "worker", "web", "pg", "redis", "cron"}, "Unexpected service set")
    expected = northwind_services({k: services[k]["image"] for k in ("api", "web", "worker")}, 42)
    expected["cron"]["config_refs"]["API_VERSION"] = "config://api-version/42"
    require(
        all(service["config_refs"] == expected[key]["config_refs"] for key, service in services.items()),
        "Unexpected Northwind credentials or API version",
    )

    def record(event, oid, **data):
        inventory = lab.inventory()
        lab.record(event, dict(operation_id=oid, project_id=h.pid, inventory=inventory, **data))
        return inventory

    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid, "owner")
        require(
            not db.execute("SELECT 1 FROM hub_base WHERE project_id=%s", (h.pid,)).fetchone(),
            "Expected a new project",
        )
        base_id = base.initialize(db, owner, h.sid, lab.commit_sha)
    record("base-dispatch", base_id)
    lab.bind(base_id)
    source = lab.source.id
    record("base-bound", base_id, machine_id=source)
    _check_vm(lab, source, base_id, "source", lab.trial)
    if refund:
        require(
            not (resume or crash or archive or wake) and lab.state["refund_trial"] is True,
            "Expected one fresh refund trial",
        )
        lab.seed_refund(source)
    challenge = secrets.token_hex(32)
    initial = lab.guest(source, "read", challenge)
    require(
        initial["orders"] == initial["backlog"] == [1105]
        and initial["cache"] == "pending"
        and initial["value"] == "base"
        and initial["sync"] is False,
        "Unseeded or protected source",
    )

    worker = _plan_worker(h, lab, base_id, source, challenge, initial, drop=True)
    job = worker.tick(base_id)
    require(job and job["status"] == "completed", "Base checkpoint failed")
    published = job["receipt"]
    point = published["point_id"]
    record("base-complete", base_id, machine_id=source, point_id=point)
    with h.database.connect() as db, db.transaction():
        enable(db, grant(db, h.owner, h.pid, "owner"), "tasks", True, "private Northwind drill")
    task_id = h.post(
        h.path + "/tasks",
        dict(
            service_id=h.sid,
            name="Prevent duplicate refunds" if refund else "Inspect 1105",
            description="Only one full refund is allowed on order 1105."
            if refund
            else "Inspect the order, cache and queue from a read-only checkpoint.",
        ),
        h.dev,
    )["id"]
    path = h.path + "/tasks/" + task_id

    def action(name, version):
        return h.post(
            path + "/actions", dict(action=name, version=version), h.dev, key=task_id + "-" + name
        )

    version = h.get(path)["version"]
    with ThreadPoolExecutor(max_workers=10) as pool:
        replies = list(pool.map(lambda _: action("plan", version), range(10)))
    task = h.get(path)
    require(
        all(r == replies[0] for r in replies)
        and task["base_point"] == point
        and task["status"] == "planning",
        "Planning retries diverged",
    )
    oid, eid = task["run_id"], task["environment_id"]
    before = record("task-dispatch", oid, environment_id=eid, task_id=task_id)
    if crash is None:
        job = worker.tick(oid)
    else:
        crash(h, lab, oid, base_id, source, challenge, initial)
        record("task-worker-exited", oid, environment_id=eid)
        job = wait_for_recovery(worker, h.pid, oid, 45)
    held = record("task-held", oid, environment_id=eid)
    require(job and job["status"] == "held", "Missing lost reply")
    journal = Journal(h.database, {"id": oid, "project_id": h.pid}, "northwind-explore/" + oid, None)
    require(journal.state.get("sample") == digest(initial), "Worker stopped before durable exploration")
    worker = _plan_worker(h, lab, base_id, source, challenge, initial, drop=False)
    receipt = worker.reconcile(h.pid, oid)
    require(
        receipt and receipt["writes"] == 0 and h.get(path)["status"] == "plan_review",
        "Unverified exploration",
    )
    machine = receipt["external_id"]
    checkpoint = receipt["before_point"]
    after = record("task-reconciled", oid, machine_id=machine, point_id=checkpoint, environment_id=eid)
    require(
        after == held
        and set(after["machine"]) == set(before["machine"]) | {machine}
        and machine not in before["machine"]
        and checkpoint not in before["point"]
        and set(after["point"]) == set(before["point"]) | {checkpoint},
        "Duplicate or missing allocations",
    )
    with h.database.connect() as db:
        rows = db.execute(
            """SELECT external_id FROM hub_resource WHERE project_id=%s
            AND environment_id=%s AND kind='vm' AND released_at IS NULL""",
            (h.pid, eid),
        ).fetchall()
        op = db.execute(
            "SELECT * FROM hub_operation WHERE project_id=%s AND id=%s", (h.pid, oid)
        ).fetchone()
    require(rows == [{"external_id": machine}] and op["status"] == "completed", "Unverified ownership")
    p = lab.placement_for(op, source, "inspect")
    _check_vm(lab, source, base_id, "source", p.trial_id)
    vm = _check_vm(lab, machine, oid, "machine", p.trial_id)
    require(
        vm.on == p.target_worker and p.source_id == source and machine != source,
        "Changed task placement",
    )
    record("task-write", oid, machine_id=machine)
    require(lab.guest(machine, "write", "a") == {"ok": True}, "Task write unconfirmed")
    edited = dict(initial, value="a")
    require(
        lab.guest(machine, "read", challenge) == edited
        and lab.guest(source, "read", challenge) == initial,
        "Task write crossed the base boundary",
    )
    latest = oid
    if resume:
        for name in ("suspend", "resume"):
            action(name, h.get(path)["version"])
            latest = h.get(path)["run_id"]
            record(name + "-dispatch", latest, environment_id=eid)
            job = worker.tick(latest)
            inv = record(name + "-complete", latest, environment_id=eid)
            require(job and job["status"] == "completed", "Workspace lifecycle failed")
            if name == "suspend":
                suspended = job["receipt"]["point_id"]
                require(
                    machine not in inv["machine"]
                    and suspended in inv["point"]
                    and h.get(path)["status"] == "suspended",
                    "Suspend not confirmed",
                )
            else:
                replacement = job["receipt"]["external_id"]
                require(
                    replacement not in held["machine"]
                    and job["receipt"]["point_id"] == suspended
                    and h.get(path)["environment_id"] == eid
                    and h.get(path)["status"] == "plan_review"
                    and lab.guest(replacement, "read", challenge) == edited
                    and lab.guest(source, "read", challenge) == initial,
                    "Lost workspace state",
                )
                machine = replacement
    summary = dict(
        base_operation=base_id,
        task_operation=oid,
        task_id=task_id,
        environment_id=eid,
        base_point=point,
        before_point=checkpoint,
        machine_id=machine,
        plan_requests=len(replies),
        lost_reply=True,
        worker_crash=crash is not None,
        base_unchanged=True,
        resumed=resume,
    )
    record("verified", latest, **summary)
    if refund:
        from scripts.hub_virtax_refund import exercise as refund_exercise

        summary["refund"] = refund_exercise(h, lab, record, summary, challenge, initial)
    if archive or wake:
        from scripts.hub_virtax_archive import exercise

        require(not resume and crash is None and not (archive and wake), "Expected one fresh trial")
        summary["wake" if wake else "archive"] = exercise(
            h, lab, record, summary, challenge, initial, wake=wake
        )
    return summary
