"""Control-plane receipt projection with the real SDK encoder and a disconnected inventory."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
import virtax
from psycopg.types.json import Jsonb
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import prepare
from test_hub_workspace_points import Inventory

from server.hub import monitor, operations
from server.hub.identity import Problem, grant
from server.hub.points import Points
from server.hub.virtax import Virtax
from server.hub.worker import Worker


@pytest.mark.parametrize(
    "mode",
    [
        "live",
        "takeover",
        "collocated",
        "placement_changed",
        "unpinned",
        "rules_changed",
        "missing_challenge",
        "damaged_markers",
    ],
)
def test_actual_controller_to_sdk_wire_and_verified_diagnostics(hub, mode):
    h = hub
    prepare(h)
    lab = Inventory()
    target = "dev-" + h.pid
    lab.placement = replace(lab.placement, target_host=target)
    src = lab.source.id
    rules = (
        virtax.Rule(
            action="allow",
            to="192.0.2.0/24",
            protocol="tcp",
            ports=(443, virtax.PortRange(from_=8000, to=8001)),
        ),
        virtax.Rule(action="deny", to="0.0.0.0/0"),
    )
    lab.source.shape.devices[-1] = replace(lab.source.shape.devices[-1], egress=rules)
    lab.guests[src]["orders"] = [87, 122]
    platform = Virtax(h.database, lab.client, lambda op, src, action: lab.placement, lab.guest)
    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid)
        rid = db.execute(
            """UPDATE hub_environment SET observed='{"host":"host-one"}' WHERE id=%s RETURNING revision_id""",
            (h.eid,),
        ).fetchone()["revision_id"]
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,environment_id,project_id,generation)
            VALUES ('vm',%s,%s,%s,1)""",
            (src, h.eid, h.pid),
        )
        now = monitor._seconds(db)
        iid = operations.observe(
            db,
            h.pid,
            dict(
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=rid,
                at=now,
                id="exit",
                kind="process_exit",
            ),
        )
        oid = monitor.captures(db, owner)["operation_id"]
    node = dict(
        id="dev",
        host=target,
        isolated=True,
        production=False,
        healthy=True,
        pool="development",
        valid_until=lab.expires,
        free=1,
    )

    def diagnose(op, machine, guard):
        guard()
        source = dict(
            point_id=op["intent"]["point_id"],
            protected=True,
            verified=True,
            ready=True,
            memory="same",
            disks=dict(boot="root", postgres="db", redis="cache"),
            revision=rid,
            postgres={"87": "shipped"},
            redis={"87": "pending"},
            pending=["87"],
            connections=[],
            clock_ms=500,
        )
        copy = dict(
            source,
            machine_id=machine,
            isolated=True,
            egress_denied=True,
            diagnostics=True,
            source_readonly=True,
            production_credentials_blocked=True,
            blocked_connections=[],
        )
        return source, copy, node

    points = Points(h.database, platform, SimpleNamespace(diagnose=diagnose))
    worker = Worker(h.database, "wire", {"capture": points, "investigate": points})

    def run(oid, kind):
        lease = worker.runner.claim("wire", [kind], oid)
        return worker.runner.execute(lease, points)

    result = run(oid, "capture")
    assert result["point_id"] in lab.cuts
    with h.database.connect() as db, db.transaction():
        capture_op = db.execute("SELECT * FROM hub_operation WHERE id=%s", (oid,)).fetchone()
        oid = monitor.respond(db, owner, iid, nodes=[node])["investigate"]
    assert points.lookup(capture_op) == result
    lab.guests[src]["orders"].append(9000)
    if mode != "live":
        host = target.upper() + "." if mode == "collocated" else "host-three"
        with h.database.connect() as db, db.transaction():
            db.execute(
                "UPDATE hub_environment SET generation=generation+1,observed=%s WHERE id=%s",
                (Jsonb({"host": host}), h.eid),
            )
            db.execute("UPDATE hub_resource SET released_at=now() WHERE environment_id=%s", (h.eid,))
            if mode == "unpinned":
                db.execute("DELETE FROM hub_point_pin WHERE owner_id=%s", (iid,))
            if mode in ("missing_challenge", "damaged_markers"):
                path = ["points", capture_op["id"]]
                path += (
                    ["challenge"] if mode == "missing_challenge" else ["evidence", "markers", "postgres"]
                )
                assert (
                    db.execute(
                        """UPDATE hub_external_state SET state = state #- %s::text[]
                       WHERE project_id=%s AND scope=%s""",
                        (path, h.pid, "virtax/" + capture_op["id"]),
                    ).rowcount
                    == 1
                )
        # There is no running source or readable original disk left.
        del lab.guests[src]
        lab.client.machine.remove(src)
        for disk in result["manifest"]["disks"].values():
            lab.client.disk.remove(disk)
        if mode in ("collocated", "unpinned"):
            assert worker.tick(oid) is None
            assert not lab.requests
            with h.database.connect() as db, db.transaction():
                assert (
                    db.execute("SELECT state FROM hub_capacity WHERE host_id=%s", (target,)).fetchone()[
                        "state"
                    ]
                    == "released"
                )
                if mode == "unpinned":
                    assert "investigate" not in monitor.respond(db, owner, iid, nodes=[node])
                    return
                assert "investigate" not in monitor.respond(db, owner, iid, nodes=[node])
                node["host"] = "other-" + target
                lab.placement = replace(lab.placement, target_host=node["host"])
                retry = monitor.respond(db, owner, iid, nodes=[node])["investigate"]
                assert retry != oid
                oid = retry
        if mode in ("placement_changed", "rules_changed", "missing_challenge", "damaged_markers"):
            if mode == "placement_changed":
                lab.placement = replace(lab.placement, target_host="host-four")
            elif mode == "rules_changed":
                devices = lab.client.point.get(result["point_id"]).shape.devices
                devices[-1] = replace(devices[-1], egress=rules[::-1])
            assert worker.tick(oid)["status"] == "held"
            assert not lab.requests and len(lab.client.disk.items) == 3
            assert not lab.client.network.items
            return
    result = run(oid, "investigate")
    assert result["diagnostics"]["orders"]["87"] == dict(postgres="shipped", redis="pending")
    if mode == "live":
        assert lab.guests[src]["sync"] is True
    else:
        assert src not in lab.guests
    assert lab.guests[result["external_id"]]["sync"] is False
    with h.database.connect() as db:
        op = db.execute("SELECT * FROM hub_operation WHERE id=%s", (oid,)).fetchone()
    with pytest.raises(Problem):
        points.lookup(op)
    platform.workload_lookup = lambda op, machine: diagnose(op, machine, lambda: None)
    assert points.lookup(op) == result
    assert len(lab.requests) == 1
    assert h.get(h.path + "/incidents/" + iid)["status"] == "investigating"
