"""PostgreSQL launch through capture with an offline Virtax SDK inventory."""

from dataclasses import replace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_launch import Route, approve, evidence, plan, service
from test_hub_launch import invoke as invoke
from test_hub_workspace_points import Inventory

from server.hub import monitor
from server.hub.identity import grant
from server.hub.lifecycle import enable
from server.hub.points import Points
from server.hub.runtime import Hosting
from server.hub.virtax import Virtax
from server.hub.worker import Worker
from server.hub_virtax import DISKS


def label_disks(lab, prefix):
    for index, device in enumerate(lab.source.shape.devices):
        if device.name in DISKS:
            disk = lab.client.disk.items.pop(device.disk)
            disk.id = prefix + "-" + device.name
            disk.labels = {**lab.source.labels, "hub-role": device.name}
            lab.client.disk.items[disk.id] = disk
            lab.source.shape.devices[index] = replace(device, disk=disk.id)


def setup(h, invoke):
    stage = invoke(plan(h))
    proof = evidence(h, stage)
    invoke(proof)
    approve(h, stage)
    lab = Inventory()
    with h.database.connect() as db:
        oid = db.execute(
            "SELECT operation_id FROM hub_production_write WHERE environment_id=%s", (h.eid,)
        ).fetchone()["operation_id"]
    common = {
        "relay-hub": lab.placement.trial_id,
        "hub-project": h.pid,
        "hub-environment": h.eid,
        "hub-generation": "1",
        "hub-op": oid,
    }
    lab.source.labels = dict(common, **{"hub-role": "source"})
    label_disks(lab, h.eid)
    route = Route(h)
    route.machine_id = lab.source.id
    platform = Virtax(h.database, lab.client, lab.placement_for, lab.guest)
    hosting = Hosting(h.database, lambda scope, operation: route, inventory=platform.hosting_inventory)
    return (
        lab,
        route,
        proof,
        oid,
        Worker(h.database, "lab", {"deploy": hosting, "capture": Points(h.database, platform, None)}),
    )


@pytest.mark.parametrize(
    "fault",
    [
        "investigation",
        "generation",
        "foreign",
        "stale",
        "frozen",
        "released",
        "expired",
        "wrong_host",
        "disk_role",
    ],
)
def test_unknown_ownership_never_reaches_service_start(hub, invoke, fault):
    h = hub
    lab, route, _, oid, worker = setup(h, invoke)
    disk = lab.client.disk.get(h.eid + "-redis")
    if fault == "investigation":
        lab.source.labels["hub-role"] = "machine"
    elif fault == "generation":
        lab.source.labels["hub-generation"] = "2"
    elif fault == "foreign":
        lab.source.labels["hub-project"] = "other"
    elif fault == "stale":
        lab.source.labels["hub-op"] = "op-old"
    elif fault == "frozen":
        disk.frozen = True
    elif fault == "released":
        with h.database.connect() as db:
            db.execute(
                "INSERT INTO hub_resource VALUES ('disk',%s,%s,%s,1,now())", (disk.id, h.pid, h.eid)
            )
    elif fault == "expired":
        lab.placement = replace(lab.placement, valid_until=0)
    elif fault == "wrong_host":
        lab.source.on = "development"
    else:
        disk.labels["hub-role"] = "postgres"
    assert worker.tick(oid)["status"] == "held" and not route.launched
    assert worker.tick(oid) is None and not route.launched


def test_approved_launch_registers_one_writer_and_captures_the_same_disks(hub, invoke):
    h = hub
    lab, route, proof, oid, worker = setup(h, invoke)
    outcome = worker.tick(oid)
    assert outcome["status"] == "completed"
    allocation = outcome["receipt"]["allocation"]
    assert allocation["host"] == "host-one" and allocation["vm"] == lab.source.id
    disks = {name: h.eid + "-" + name for name in DISKS}
    assert allocation["disks"] == disks
    assert worker.reconcile(h.pid, oid) == outcome["receipt"] and len(route.launched) == 1
    proof.pop("launch_digest")
    invoke(proof)
    update = invoke(plan(h, from_version=proof["revision_id"], services={"api": service("b")}))
    approve(h, update)
    with h.database.connect() as db:
        upgrade = db.execute(
            "SELECT operation_id FROM hub_production_write WHERE environment_id=%s", (h.eid,)
        ).fetchone()["operation_id"]
    assert worker.tick(upgrade)["receipt"]["allocation"] == allocation and len(route.switched) == 1
    with h.database.connect() as db, db.transaction():
        observed = db.execute("SELECT observed FROM hub_environment WHERE id=%s", (h.eid,)).fetchone()[
            "observed"
        ]
        assert observed["host"] == allocation["host"] and observed["allocation"] == allocation
        resources = db.execute(
            "SELECT kind,external_id FROM hub_resource WHERE environment_id=%s AND released_at IS NULL",
            (h.eid,),
        ).fetchall()
        assert len(resources) == 4 and {(r["kind"], r["external_id"]) for r in resources} == {
            ("vm", lab.source.id)
        } | {("disk", v) for v in disks.values()}
        access = grant(db, h.owner, h.pid)
        enable(db, access, "investigation", True, "local proof")
        enable(db, access, "rolling_snapshots", True, "scheduled disk inventory test")
        now = monitor._seconds(db) // 10 * 10
        capture = monitor.captures(db, access, now=now)["operation_id"]
    result = worker.tick(capture)
    assert result["status"] == "completed"
    assert result["receipt"]["manifest"]["disks"] == disks and len(lab.cuts) == 1
    with h.database.connect() as db, db.transaction():
        later = monitor.captures(db, access, now=now + 10)["operation_id"]
    lab.placement = replace(lab.placement, source_host="unexpected")
    assert worker.tick(later)["status"] == "held" and len(lab.cuts) == 1


@pytest.mark.parametrize("action", ["restart", "takeover", "stale-target", "missing-receipt"])
def test_recovery_writer_switch_and_checkpoint(hub, invoke, tmp_path, action):
    from test_hub_recovery import fixture

    from scripts.hub_recovery import FORMATS, LabDestinations
    from server.hub import operations
    from server.hub.response import Recovery

    h = hub
    lab, route, proof, oid, worker = setup(h, invoke)
    lab.placement = replace(lab.placement, source_host="a")
    original = worker.tick(oid)["receipt"]["allocation"]
    rid = proof["revision_id"]
    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid)
        enable(db, access, "recovery", True, "lab")
        now = monitor._seconds(db)
        incident = operations.observe(
            db,
            h.pid,
            dict(
                id="interrupt",
                at=now,
                kind="host_down",
                project_id=h.pid,
                service_id=h.sid,
                environment_id=h.eid,
                deployment_id=rid,
            ),
        )
        jobs = monitor.respond(db, access, incident, now=now)
        recovery = jobs["recover"]

    backup = Inventory()
    backup.placement = replace(backup.placement, source_host="b", source_worker="secondary")
    backup.source.on = "secondary"
    backup.source.labels = {**lab.source.labels, "hub-generation": "2"}
    label_disks(backup, h.eid + "-secondary")
    if action == "stale-target":
        backup.source.labels["hub-environment"] = "unrelated"

    def read(op, machine):
        current = lab if machine == lab.source.id else backup
        return Virtax(
            h.database, current.client, current.placement_for, current.guest
        ).hosting_inventory(op, machine)

    backend = LabDestinations(tmp_path, (h.pid, h.eid), rid)
    backend.current_host = lambda: backend.read()["host"]
    backend.current_machine = lambda: (
        lab.source.id if backend.current_host() == "a" else backup.source.id
    )
    backend.target_machine = lambda host: backup.source.id
    backend.evidence = fixture
    policy = dict(
        action="restart" if action == "restart" else "takeover",
        revision_id=rid,
        formats=FORMATS,
        target_host="b",
    )
    driver = Recovery(h.database, lambda _: backend, lambda _: policy, inventory=read)
    if action == "missing-receipt":
        apply = driver.apply

        def lost(op, guard):
            apply(op, guard)
            raise TimeoutError

        driver.apply = lost
    responder = Worker(h.database, "recovery", {"recover": driver})
    result = responder.tick(recovery)
    if action == "stale-target":
        assert result["status"] == "held" and backend.writer() == (1, "a")
        return
    if action == "missing-receipt":
        assert result["status"] == "held" and backend.writer() == (2, "b")
        prior = backup.placement
        backup.placement = replace(prior, source_host="unexpected")
        assert responder.reconcile(h.pid, recovery) is None
        backup.placement = prior
        receipt = responder.reconcile(h.pid, recovery)
    else:
        assert result["status"] == "completed"
        receipt = result["receipt"]
    assert receipt["recovery"] == "succeeded"
    generation = 1 if action == "restart" else 2
    active = lab if generation == 1 else backup
    assert receipt["allocation"]["vm"] == active.source.id
    assert (receipt["allocation"] == original) == (generation == 1)
    assert backend.writer() == (generation, active.placement.source_host)
    assert responder.tick(recovery) is None
    with h.database.connect() as db, db.transaction():
        rows = db.execute("SELECT * FROM hub_resource WHERE environment_id=%s", (h.eid,)).fetchall()
        assert len(rows) == 4 * generation
        assert {r["external_id"] for r in rows if r["released_at"] is None} == {
            active.source.id,
            *receipt["allocation"]["disks"].values(),
        }
        assert not db.execute(
            "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (h.eid,)
        ).fetchone()
        enable(db, access, "investigation", True, "lab")
        capture = monitor.captures(db, access, now=now + 1)["operation_id"]
    platform = Virtax(h.database, active.client, active.placement_for, active.guest)
    checkpoint = Worker(h.database, "capture", {"capture": Points(h.database, platform, None)}).tick(
        capture
    )
    assert checkpoint["status"] == "completed"
    snap = checkpoint["receipt"]["manifest"]
    assert snap["generation"] == generation and snap["disks"] == receipt["allocation"]["disks"]
