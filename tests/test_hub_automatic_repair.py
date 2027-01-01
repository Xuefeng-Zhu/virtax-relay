from types import SimpleNamespace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial
from test_hub_workflow import Driver

from server.hub import monitor, operations
from server.hub.identity import digest
from server.hub.orchestrator import Controller


@pytest.mark.parametrize("exact", [True, False])
def test_verified_repair_stops_at_candidate_acceptance_or_changed_plan(hub, exact):
    h = hub
    access, now, node, rid, probe, worker = trial(h)
    with h.database.connect() as db, db.transaction():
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
                id="emergency",
                kind="process_exit",
            ),
        )
        oid = monitor.captures(db, access, now=now)["operation_id"]
    import time

    probe.now = time.time()
    assert worker.tick(oid)["status"] == "completed"
    with h.database.connect() as db, db.transaction():
        jobs = monitor.respond(db, access, iid, nodes=[node], now=now + 1)
    investigation = worker.tick(jobs["investigate"])["receipt"]

    def policy(pid, case):
        assert case["evidence_digest"] == investigation["diagnostics"]["evidence_digest"]
        return dict(
            incident_id=iid,
            service_id=h.sid,
            version=rid,
            budget=2,
            already_fixed=False,
            reproduced=True,
            authorized_repo="Xuefeng-Zhu/relay-lab-northwind-api",
            sanitized_case=digest("test"),
            plan_digest=digest("Reproduce and update refund" if exact else "different plan"),
            evidence_digest=case["evidence_digest"],
        )

    telemetry = SimpleNamespace(signals=lambda _: [], nodes=lambda _: [node], overloaded=lambda _: True)
    controller = Controller(
        h.database,
        h.owner,
        h.pid,
        {k: Driver(h) for k in ("fork", "agent", "qa", "preview")},
        worker_id="test",
        telemetry=telemetry,
        repair_policy=policy,
    )
    try:
        for _ in range(7):
            controller.tick()
            assert controller.wait_idle(timeout=5)
        assert not controller.errors
    finally:
        controller.close()
    tid = h.get(h.path + "/incidents/" + iid)["linked_task"]
    task = h.get(h.path + "/tasks/" + tid)
    assert task["status"] == ("review" if exact else "plan_review")
    assert len(h.get(h.path + "/tasks")["items"]) == 1
    assert len(h.get("")["reviews"]) == int(exact)
    with h.database.connect() as db:
        assert not db.execute(
            """SELECT 1 FROM hub_operation WHERE project_id=%s
            AND kind IN ('deliver','deploy','compensate')""",
            (h.pid,),
        ).fetchone()
        assert not db.execute(
            """SELECT 1 FROM hub_environment e JOIN hub_investigation i ON i.point_id=e.source_point
            WHERE e.project_id=%s AND e.kind='task'""",
            (h.pid,),
        ).fetchone()
