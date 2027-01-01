"""Control-plane receipt projection with the real SDK encoder and a disconnected inventory."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_virtax import Lab
from test_hub_workflow import prepare

from server.hub import monitor, operations
from server.hub.identity import Problem, grant
from server.hub.points import Points
from server.hub.virtax import Virtax
from server.hub.worker import Worker


def test_actual_controller_to_sdk_wire_and_verified_diagnostics(hub):
    h = hub
    prepare(h)
    lab = Lab()

    def capture(*args, **kwargs):
        p = lab.capture(*args, **kwargs)
        p.made = datetime.now(timezone.utc)
        return p

    lab.client.machine.capture = capture
    lab.guests["src"]["orders"] = [87, 122]
    platform = Virtax(h.database, lab.client, lambda op, src, action: lab.placement, lab.guest)
    with h.database.connect() as db, db.transaction():
        owner = grant(db, h.owner, h.pid)
        rid = db.execute(
            """UPDATE hub_environment SET observed='{"host":"host-one"}' WHERE id=%s RETURNING revision_id""",
            (h.eid,),
        ).fetchone()["revision_id"]
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,environment_id,project_id,generation)
            VALUES ('vm','src',%s,%s,1)""",
            (h.eid, h.pid),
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
        host="host-two",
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
            point_id="point",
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
    assert result["point_id"] == "point"
    with h.database.connect() as db, db.transaction():
        capture_op = db.execute("SELECT * FROM hub_operation WHERE id=%s", (oid,)).fetchone()
        oid = monitor.respond(db, owner, iid, nodes=[node])["investigate"]
    assert points.lookup(capture_op) == result
    lab.guests["src"]["orders"].append(9000)
    result = run(oid, "investigate")
    assert result["diagnostics"]["orders"]["87"] == dict(postgres="shipped", redis="pending")
    assert lab.guests["src"]["sync"] is True
    assert lab.guests[result["external_id"]]["sync"] is False
    with h.database.connect() as db:
        op = db.execute("SELECT * FROM hub_operation WHERE id=%s", (oid,)).fetchone()
    with pytest.raises(Problem):
        points.lookup(op)
    platform.workload_lookup = lambda op, machine: diagnose(op, machine, lambda: None)
    assert points.lookup(op) == result
    assert len(lab.requests) == 1
    assert h.get(h.path + "/incidents/" + iid)["status"] == "investigating"
