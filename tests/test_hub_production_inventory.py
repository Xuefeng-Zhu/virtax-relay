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
    for index, device in enumerate(lab.source.shape.devices):
        if device.name in DISKS:
            disk = lab.client.disk.items.pop(device.disk)
            disk.id = h.eid + "-" + device.name
            disk.labels = {**common, "hub-role": device.name}
            lab.client.disk.items[disk.id] = disk
            lab.source.shape.devices[index] = replace(device, disk=disk.id)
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
        now = monitor._seconds(db) // 10 * 10
        capture = monitor.captures(db, access, now=now)["operation_id"]
    result = worker.tick(capture)
    assert result["status"] == "completed"
    assert result["receipt"]["manifest"]["disks"] == disks and len(lab.cuts) == 1
    with h.database.connect() as db, db.transaction():
        later = monitor.captures(db, access, now=now + 10)["operation_id"]
    lab.placement = replace(lab.placement, source_host="unexpected")
    assert worker.tick(later)["status"] == "held" and len(lab.cuts) == 1
