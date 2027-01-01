"""Real durable dispatch and policy engine against isolated application-only effects."""

from unittest.mock import Mock

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import prepare, release

from server.hub import monitor, operations
from server.hub.identity import grant
from server.hub.response import Recovery
from server.hub.worker import Worker


@pytest.mark.parametrize("approved", [True, False])
def test_recovery_only_returns_to_an_existing_approved_release(hub, approved):
    h = hub
    prepare(h)
    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid)
        previous, current = release(db, h, 41), release(db, h, 42)
        db.execute("UPDATE hub_environment SET revision_id=%s WHERE id=%s", (current, h.eid))
        for revision in [current, previous] if approved else [current]:
            db.execute(
                """INSERT INTO hub_deployment
                (project_id,environment_id,service_id,id,name,revision_id,status,approval)
                VALUES (%s,%s,%s,%s,'old deployment',%s,'deployed','{"review":"fixture"}')""",
                (h.pid, h.eid, h.sid, revision, revision),
            )
        iid = operations.observe(
            db,
            h.pid,
            dict(
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=current,
                at=500,
                id="stopped",
                kind="process_exit",
            ),
        )
        oid = monitor.respond(db, access, iid, now=500)["recover"]
    backend = Mock(scope=(h.pid, h.eid))
    backend.current_host.return_value = "worker-1"
    backend.healthy.return_value = backend.business.return_value = True
    factory = Mock(return_value=backend)
    formats = {k: ["1", "1"] for k in ("migration", "queue", "data")}
    driver = Recovery(
        h.database, factory, lambda _: dict(action="rollback", revision_id=previous, formats=formats)
    )
    worker = Worker(h.database, "recovery", {"recover": driver})
    result = worker.tick(oid)
    assert result["status"] == "completed"
    assert worker.tick(oid) is None
    assert worker.reconcile(h.pid, oid) == result["receipt"]
    assert backend.application_only.call_count == int(approved)
    assert factory.call_count == int(approved)
    record = h.get(h.path + "/incidents/" + iid)
    assert record["production_version"] == (previous if approved else current)
    assert record["incident_version"] == current
    assert record["recovery"] == ("succeeded" if approved else "intervention")
    assert not record["resolved"]
    with h.database.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (h.eid,)
        ).fetchone()
