"""Operator acceptance against the real project schema, privileges and stale receipts."""

from argparse import Namespace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import prepare

from server.hub import operator
from server.hub.orchestrator import Controller
from server.hub.worker import Worker


def test_project_gate_epoch_is_local_and_revokes_queued_work(hub):
    h = hub
    snap = prepare(h)
    flags = Namespace(project=h.pid, actor=h.owner, command="activate", feature="tasks", sha256="a" * 64)
    with h.database.connect() as db, db.transaction():
        info = db.execute("SELECT * FROM hub_point WHERE id=%s", (snap,)).fetchone()
        approved = operator._execute(db, flags, info)
        assert operator._execute(db, flags, info) == dict(approved, replay=True)
        with pytest.raises(operator.OperatorError):
            operator._execute(db, flags, dict(info, generation=2))
        assert (
            db.execute(
                "SELECT count(*) AS n FROM hub_audit WHERE project_id=%s AND event='operator.activate'",
                (h.pid,),
            ).fetchone()["n"]
            == 1
        )
    oid = h.enqueue()
    with h.database.connect() as db, db.transaction():
        flags.command = "disable"
        assert operator._execute(db, flags, None)["epoch"] == approved["epoch"] + 1
        flags.command = "status"
        assert not next(row for row in operator._execute(db, flags, None) if row["feature"] == "tasks")[
            "enabled"
        ]
    assert Worker(h.database, "test", {"fork": object()}).tick(oid) is None
    with h.database.connect() as db:
        assert (
            db.execute("SELECT status FROM hub_operation WHERE id=%s", (oid,)).fetchone()["status"]
            == "denied"
        )


def test_response_cannot_consume_other_projects_or_duplicate_page(hub):
    from test_hub_controller import Hub

    h = hub
    foreign = Hub(h.database)
    prepare(foreign)
    prepare(h)
    foreign_job = foreign.enqueue()
    with h.database.connect() as db:
        rid = db.execute("SELECT revision_id FROM hub_environment WHERE id=%s", (h.eid,)).fetchone()[
            "revision_id"
        ]
    signal = dict(
        project_id=h.pid,
        environment_id=h.eid,
        service_id=h.sid,
        id="outage",
        kind="host_down",
        deployment_id=rid,
        at=int(datetime.now(timezone.utc).timestamp()),
    )
    telemetry = SimpleNamespace(
        signals=lambda _: [signal], nodes=lambda _: [], overloaded=lambda _: True
    )
    calls = []
    from server.hub import monitor

    class Delivery:
        project = staticmethod(monitor.project)

        def apply(self, op, guard):
            guard()
            calls.append(op["id"])
            return dict(
                operation_id=op["id"],
                generation=op["generation"],
                digest=op["digest"],
                external_id="mock-page",
                delivered=True,
                incident_id=op["intent"]["incident_id"],
            )

    controller = Controller(
        h.database,
        h.owner,
        h.pid,
        {"page": Delivery(), "fork": object()},
        worker_id="test",
        telemetry=telemetry,
    )
    try:
        for _ in range(3):
            controller.tick()
            assert controller.wait_idle(timeout=5)
    finally:
        controller.close()
    assert not controller.errors
    assert len(calls) == 1
    with h.database.connect() as db:
        assert (
            db.execute("SELECT status FROM hub_operation WHERE id=%s", (foreign_job,)).fetchone()[
                "status"
            ]
            == "queued"
        )
        assert (
            db.execute("SELECT status FROM hub_operation WHERE id=%s", (calls[0],)).fetchone()["status"]
            == "completed"
        )
