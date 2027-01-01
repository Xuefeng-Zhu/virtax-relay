"""Exercise the SDK encoder and Hub transaction boundary without a live Virtax cluster."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_virtax import Lab, disk
from test_hub_workflow import Driver, action, advance, new

from server.hub import operator, retention
from server.hub.identity import Problem, digest, grant
from server.hub.lifecycle import enable, point
from server.hub.reclaim import PointRemover
from server.hub.virtax import Virtax
from server.hub.worker import Worker
from server.hub_build import northwind_services
from server.hub_virtax import DISKS

SHA = "a" * 40


class Inventory(Lab):
    def __init__(self):
        super().__init__()
        self.cuts = {}
        self.workers = {}
        self.source.id = "base-" + uuid4().hex
        self.client.machine.items[self.source.id] = self.client.machine.items.pop("src")
        self.guests[self.source.id] = self.guests.pop("src")
        self.placement = replace(self.placement, source_id=self.source.id)

    def placement_for(self, op, machine, action):
        if machine == self.source.id:
            return self.placement
        if self.workers[machine] == "other-dev":
            return replace(
                self.placement, source_id=machine, source_worker="other-dev", source_host="host-three"
            )
        return replace(
            self.placement,
            source_id=machine,
            source_worker="dev",
            source_host="host-two",
            target_worker="other-dev",
            target_host="host-three",
        )

    def capture(self, source, labels):
        machine = self.client.machine.get(source)
        key = "cut-" + uuid4().hex
        self.cuts[key] = deepcopy(self.guests[source])
        frozen = []
        for name in sorted(DISKS):
            item = self.client.disk.add(**disk(key + "-" + name, frozen=True))
            frozen.append(SimpleNamespace(name=name, disk=item.id))
        return self.client.point.add(
            id=key,
            of=source,
            labels=labels,
            failed=None,
            doubtful=None,
            ready=True,
            made=datetime.now(timezone.utc),
            disks=frozen,
            shape=deepcopy(machine.shape),
            needs=machine.needs,
        )

    def copy(self, source, labels):
        assert self.client.disk.get(source).frozen and source.endswith("-" + labels["hub-role"])
        return self.client.disk.add(**disk("copy-" + uuid4().hex, labels))

    def create(self, start, **kwargs):
        machine = super().create(start, **kwargs)
        self.workers[machine.id] = machine.on
        self.guests[machine.id] = deepcopy(self.cuts[start.point])
        return machine


def stage(h, lab):
    inventory = {}

    def build(op, guard):
        guard()
        lab.source.labels["hub-op"] = op["id"]
        inventory[op["id"]] = dict(
            machine_id=lab.source.id,
            operation_id=op["id"],
            commit_sha=SHA,
            services=northwind_services(
                {k: "sha256:" + digest(k) for k in ("web", "api", "worker")}, 42
            ),
            ready=True,
            synthetic_only=True,
            production_access=False,
            isolated=True,
            point_id="not-a-platform-cut",
        )
        return inventory[op["id"]]

    def tip(pid, sid):
        return SHA

    args = operator._parser().parse_args(
        ["--actor", h.owner, "--project", h.pid, "init-base", "--service", h.sid, "--commit", SHA]
    )
    with h.database.connect() as db, db.transaction():
        result = operator._execute(db, args, None)
        assert operator._execute(db, args, None) == result
        assert result["status"] == "dispatched" and result["operation_status"] == "queued"
        oid = result["operation_id"]
    builder = SimpleNamespace(build=build, lookup=lambda op: inventory.get(op["id"]))
    return oid, builder, tip


def _lost_allocation(h, lab, worker, oid, kind):
    """Lose only the reply, then verify the original machine from a replacement worker."""
    driver = worker.drivers[kind]
    applied = []

    def drop(op, guard):
        applied.append(driver.apply(op, guard))
        raise TimeoutError

    sender = Worker(h.database, "sender", {kind: SimpleNamespace(apply=drop)})
    count = len(lab.requests)
    assert sender.tick(oid)["status"] == "held"
    assert len(applied) == 1 and len(lab.requests) == count + 1
    replacement = Worker(h.database, "recovery", worker.drivers)
    receipt = replacement.reconcile(h.pid, oid)
    assert receipt == applied[0] and receipt["external_id"] in lab.client.machine.items
    assert len(lab.requests) == count + 1
    return receipt


@pytest.mark.parametrize(
    "mode",
    [
        "normal",
        "lost",
        "disk_changed",
        "lost_base",
        "resume",
        "cold",
        "archive",
        "media",
        "expire",
        "lost_recovery",
        "preview_wake",
    ],
)
def test_base_through_task_and_candidates(hub, mode):
    h, lab = hub, Inventory()
    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    oid, builder, tip = stage(h, lab)
    outputs = {}

    def run(op, machine, guard):
        guard()
        if op["kind"] == "fork":
            assert len(lab.cuts) == 2  # Capture must precede exploration.
            result = dict(
                plan="Refund", exploration=["read"], writes=0, checkpoint={"point_id": "foreign"}
            )
        else:
            assert lab.guests[machine]["value"] == "base"
            result = Driver(h).apply(op, guard)
        outputs[machine] = result
        if mode == "lost" and op["kind"] == "fork":
            raise TimeoutError
        return result

    platform.workload_lookup = lambda op, machine: outputs[machine]
    drivers = platform.workspace_drivers(SimpleNamespace(run=run), builder, tip)
    storage, publisher = drivers["suspend"], drivers["base"]
    worker = Worker(h.database, "initial", drivers)
    if mode == "lost_base":
        original = publisher.apply

        def lose(op, guard):
            original(op, guard)
            raise TimeoutError

        publisher.apply = lose
        assert worker.tick(oid)["status"] == "held"
        assert worker.reconcile(h.pid, oid)
        assert len(lab.cuts) == 1
    else:
        assert worker.tick(oid)["status"] == "completed"
    path = new(h)
    assert not h.get(path)["actions"]
    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid)
        for feature in ("tasks", "previews"):
            enable(db, owner, feature, True, "test")
    action(h, path, "plan")
    task = h.get(path)
    assert task["base_point"] in lab.cuts
    job = worker.tick(task["run_id"])
    if mode == "lost":
        assert job["status"] == "held"
        receipt = Worker(h.database, "replacement", drivers).reconcile(h.pid, task["run_id"])
    else:
        assert job["status"] == "completed"
        receipt = job["receipt"]
    assert len(lab.cuts) == 2 and len(lab.requests) == 1
    before = receipt["before_point"]
    assert before in lab.cuts and before != task["base_point"]
    assert h.get(path)["status"] == "plan_review"
    task_vm = receipt["external_id"]
    lab.guests[task_vm]["value"] = "changed after plan"
    if mode in ("resume", "cold", "lost_recovery"):
        action(h, path, "suspend")
        suspend_id = h.get(path)["run_id"]
        original = storage.apply

        def lose_after_release(op, guard):
            original(op, guard)
            raise TimeoutError

        # The same Hibernate instance handles archive freezes and releases.
        # Drop only the suspend reply, then reconcile on the unmodified worker.
        sender = Worker(h.database, "sender", {"suspend": SimpleNamespace(apply=lose_after_release)})
        assert sender.tick(suspend_id)["status"] == "held"
        assert task_vm not in lab.client.machine.items
        released = worker.reconcile(h.pid, suspend_id)
        assert released["released"] and h.get(path)["status"] == "suspended"
        assert not set(released["manifest"]["disks"].values()).intersection(lab.client.disk.items)
        del lab.guests[task_vm]
        if mode == "cold":
            lab.cuts[released["point_id"]]["memory"] = "cold boot"
        action(h, path, "resume")
        resume_id = h.get(path)["run_id"]
        if mode == "lost_recovery":
            task_vm = _lost_allocation(h, lab, worker, resume_id, "resume")["external_id"]
        else:
            resumed = worker.tick(resume_id)
            if mode == "cold":
                assert resumed["status"] == "held"
                assert h.get(path)["status"] != "plan_review"
                return
            assert resumed["status"] == "completed"
            task_vm = resumed["receipt"]["external_id"]
        assert lab.guests[task_vm]["value"] == "changed after plan"
        assert h.get(path)["environment_id"] == task["environment_id"]
    action(h, path, "approve_plan")
    candidate = advance(h, path, "agent")
    if mode == "disk_changed":
        with h.database.connect() as db:
            frozen = point(db, h.pid, before)["manifest"]["frozen"]
        lab.client.disk.get(frozen["postgres"]).size += 1
        assert worker.tick(candidate["run_id"])["status"] == "held"
        assert len(lab.requests) == 1
        return
    qa = worker.tick(candidate["run_id"])
    assert qa["status"] == "completed"
    action(h, path, "share_preview")
    preview = worker.tick(h.get(path)["run_id"])
    assert preview["status"] == "completed"
    assert qa["receipt"]["point_id"] == preview["receipt"]["point_id"] == before
    assert len({task_vm, qa["receipt"]["external_id"], preview["receipt"]["external_id"]}) == 3
    resumed_task = mode in ("resume", "lost_recovery")
    assert len(lab.requests) == 3 + resumed_task and len(lab.cuts) == 2 + resumed_task
    assert lab.guests[task_vm]["value"] == "changed after plan"
    assert lab.guests[lab.source.id]["sync"] is True and h.get(path)["status"] == "review"
    if mode == "preview_wake":
        from server.hub import preview_power

        row = h.get(path)
        cid = row["candidate_id"]
        signature = row["candidates"][0]["digest"]
        original = preview["receipt"]["external_id"]
        lab.guests[original]["value"] = "reviewer edit"
        with h.database.connect() as db, db.transaction():
            job = preview_power.suspend(db, grant(db, h.owner, h.pid), cid, signature)
        saved = worker.tick(job)
        assert saved["status"] == "completed" and original not in lab.client.machine.items
        del lab.guests[original]
        with h.database.connect() as db, db.transaction():
            for actor in (h.owner, h.user):
                assert preview_power.pending(db, grant(db, actor, h.pid), cid, signature)
            (op,) = db.execute(
                "SELECT id FROM hub_operation WHERE kind='preview_resume' AND project_id=%s", (h.pid,)
            ).fetchall()
        reply = _lost_allocation(h, lab, worker, op["id"], "preview_resume")
        assert reply["point_id"] == saved["receipt"]["point_id"]
        recovered = reply["external_id"]
        assert recovered != original and lab.guests[recovered]["value"] == "reviewer edit"
        assert h.get(path)["version"] == row["version"]
        _archive_and_restore(h, lab, path, worker, task_vm, recovered, mode)
    if mode in ("archive", "media", "expire", "lost_recovery"):
        _archive_and_restore(h, lab, path, worker, task_vm, preview["receipt"]["external_id"], mode)


def _archive_and_restore(h, lab, path, worker, task_vm, preview_vm, mode):
    lab.guests[preview_vm]["value"] = "reviewer edit"
    task = h.get(path)
    action(h, path, "archive")
    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid)
        jobs = retention.stage(db, owner, task["id"])
    assert len(jobs) == 2
    for oid in jobs:
        assert worker.tick(oid)["status"] == "completed"
        assert {task_vm, preview_vm} <= lab.client.machine.items.keys()
    with h.database.connect() as db:
        releases = db.execute(
            "SELECT * FROM hub_operation WHERE project_id=%s AND kind='archive_release'", (h.pid,)
        ).fetchall()
    assert len(releases) == 2
    if mode == "media":
        cut = lab.client.point.get(releases[0]["intent"]["point_id"])
        lab.client.disk.get(cut.disks[0].disk).doubtful = "lost"
        assert worker.tick(releases[0]["id"])["status"] == "held"
        assert {task_vm, preview_vm} <= lab.client.machine.items.keys()
        return
    for op in releases:
        assert worker.tick(op["id"])["status"] == "completed"
    for machine in (task_vm, preview_vm):
        assert machine not in lab.client.machine.items
        del lab.guests[machine]
    if mode == "expire":
        _expire(h, lab, task, owner, releases)
        return
    for op in releases:
        eid = op["environment_id"]
        with h.database.connect() as db, db.transaction():
            job = retention.request_restore(db, owner, task["id"], eid, "recover-" + eid)
        if mode == "lost_recovery":
            restored = _lost_allocation(h, lab, worker, job, "restore")["external_id"]
        else:
            result = worker.tick(job)
            assert result["status"] == "completed"
            restored = result["receipt"]["external_id"]
        expected = "changed after plan" if eid == task["environment_id"] else "reviewer edit"
        assert restored not in (task_vm, preview_vm) and lab.guests[restored]["value"] == expected


def _expire(h, lab, task, owner, releases):
    removed = []
    expected = {op["intent"]["point_id"] for op in releases}
    prior = set(lab.client.point.items)
    client = lab.client
    reservation = "lab"
    provider = PointRemover(h.database, owner, client, lambda: reservation)
    assert retention.reclaim(h.database, owner, provider) == 0
    # Move the disposable ledger's dates only. A seven-day wall-clock trial
    # still has to exercise real storage.
    with h.database.connect() as db, db.transaction():
        db.execute(
            """UPDATE hub_archive SET archived_at=archived_at-interval '169 hours',
            expires_at=expires_at-interval '169 hours' WHERE task_id=%s""",
            (task["id"],),
        )
        jobs = retention.collect(db, h.pid)
    assert {r["point_id"] for r in jobs} == expected
    snap, key = jobs[0]["point_id"], jobs[0]["request_key"]
    reservation = "other"
    with pytest.raises(Problem):
        provider.remove(h.pid, snap, key)
    reservation = "lab"
    with pytest.raises(Problem):
        provider.remove(h.pid, snap, "not-the-bound-key")
    item = client.point.get(snap)
    item.pinned = True
    with pytest.raises(Problem):
        provider.remove(h.pid, snap, key)
    item.pinned = None
    assert set(lab.client.point.items) == prior

    def lost(snap):
        assert snap in expected and snap not in removed
        removed.append(snap)
        result = lab.remove_point(snap)
        if len(removed) == 1:
            raise TimeoutError
        return result

    client.point.remove = lost
    with pytest.raises(TimeoutError):
        retention.reclaim(h.database, owner, provider)
    assert removed == [snap]
    # Absence of a Point alone is insufficient. Check all three frozen disks.
    orphan = client.disk.add(**disk(item.disks[1].disk, frozen=True))
    with pytest.raises(Problem):
        provider.lookup(h.pid, snap, key)
    client.disk.remove(orphan.id)
    assert retention.reclaim(h.database, owner, provider) == 2
    assert retention.reclaim(h.database, owner, provider) == 0
    assert set(removed) == expected
    assert set(client.point.items) == prior - expected


@pytest.mark.parametrize("mode", ["disabled", "moved"])
def test_first_base_needs_owner_current_tip_and_no_gate_decision(hub, mode):
    from server.hub.base import initialize

    h, lab = hub, Inventory()
    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid)
        with pytest.raises(Problem):
            initialize(db, grant(db, h.user, h.pid), h.sid, SHA)
        with pytest.raises(Problem):
            initialize(db, owner, h.sid, "branch")
    oid, builder, tip = stage(h, lab)
    other = "b" * 40
    with h.database.connect() as db, db.transaction():
        with pytest.raises(Problem):
            initialize(db, owner, h.sid, other)
        if mode == "disabled":
            enable(db, owner, "tasks", False, "stop")
        else:

            def tip(pid, sid):
                return other

    worker = Worker(h.database, "worker", platform.workspace_drivers(None, builder, tip))
    outcome = worker.tick(oid)
    if mode == "disabled":
        assert outcome is None
    else:
        assert outcome["receipt"]["superseded"]
        with h.database.connect() as db, db.transaction():
            assert initialize(db, owner, h.sid, other) != oid
    assert not lab.cuts and not lab.requests
    with h.database.connect() as db:
        assert not db.execute("SELECT 1 FROM hub_base WHERE project_id=%s", (h.pid,)).fetchone()
        assert not db.execute(
            "SELECT 1 FROM hub_feature WHERE project_id=%s AND enabled", (h.pid,)
        ).fetchone()
