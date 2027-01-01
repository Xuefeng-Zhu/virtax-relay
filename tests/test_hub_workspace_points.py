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

from server.hub import base
from server.hub.identity import digest, grant
from server.hub.lifecycle import enable, point
from server.hub.points import Points
from server.hub.virtax import Virtax
from server.hub.worker import Worker
from server.hub_build import northwind_services
from server.hub_virtax import DISKS

SHA = "a" * 40


class Inventory(Lab):
    def __init__(self):
        super().__init__()
        self.cuts = {}
        self.source.id = "base-" + uuid4().hex
        self.client.machine.items[self.source.id] = self.client.machine.items.pop("src")
        self.guests[self.source.id] = self.guests.pop("src")
        self.placement = replace(self.placement, source_id=self.source.id)

    def placement_for(self, op, machine, action):
        if machine == self.source.id:
            return self.placement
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
        self.guests[machine.id] = deepcopy(self.cuts[start.point])
        return machine


def stage(h, lab, platform):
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

    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid)
        for feature in ("tasks", "previews"):
            enable(db, owner, feature, True, "test")
        db.execute(
            "INSERT INTO hub_base_refresh(project_id,service_id,commit_sha) VALUES (%s,%s,%s)",
            (h.pid, h.sid, SHA),
        )
        oid = base.stage(db, owner, tip)
    builder = SimpleNamespace(build=build, lookup=lambda op: inventory.get(op["id"]))
    return oid, base.Publisher(builder, tip, platform=platform)


@pytest.mark.parametrize("mode", ["normal", "lost", "disk_changed", "lost_base"])
def test_base_through_task_and_candidates(hub, mode):
    h, lab = hub, Inventory()
    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    oid, publisher = stage(h, lab, platform)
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
    points = Points(h.database, platform, SimpleNamespace(run=run))
    drivers = {"base": publisher, "fork": points, "qa": points, "preview": points}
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
    assert len(lab.requests) == 3 and len(lab.cuts) == 2
    assert lab.guests[task_vm]["value"] == "changed after plan"
    assert lab.guests[lab.source.id]["sync"] is True and h.get(path)["status"] == "review"
