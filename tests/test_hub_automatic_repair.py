import time
from types import SimpleNamespace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial
from test_hub_workflow import Driver, advance

from server.hub import lifecycle, monitor, operations, repair
from server.hub.identity import digest
from server.hub.orchestrator import Controller
from server.hub.worker import Worker


def investigation_trial(h, *, recordings=None):
    access, now, node, rid, probe, worker = trial(h)
    if recordings is not None:
        probe.order_states = dict(recordings=recordings)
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
    probe.now = time.time()
    assert worker.tick(oid)["status"] == "completed"
    with h.database.connect() as db, db.transaction():
        jobs = monitor.respond(db, access, iid, nodes=[node], now=now + 1)
    investigation = worker.tick(jobs["investigate"])["receipt"]
    proof = dict(
        incident_id=iid,
        service_id=h.sid,
        version=rid,
        budget=2,
        already_fixed=False,
        reproduced=True,
        authorized_repo="Xuefeng-Zhu/relay-lab-northwind-api",
        sanitized_case=digest("test"),
        plan_digest=digest("Reproduce and update refund"),
        evidence_digest=investigation["diagnostics"]["evidence_digest"],
    )
    return iid, proof, access, node


@pytest.mark.parametrize("exact", [True, False])
def test_verified_repair_stops_at_candidate_acceptance_or_changed_plan(hub, exact):
    h = hub
    iid, proof, _, node = investigation_trial(h)

    def policy(pid, case):
        assert case["evidence_digest"] == proof["evidence_digest"]
        return proof if exact else dict(proof, plan_digest=digest("different plan"))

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


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"reproduced": False}, "Missing reproduction"),
        ({"already_fixed": True}, "Already fixed on main"),
        ({"budget": 0}, "Budget exhausted"),
        ({"authorized_repo": "other/repo"}, "Source unavailable"),
    ],
)
def test_bound_but_ineligible_proof_records_reason_and_can_be_corrected(hub, change, reason):
    h = hub
    iid, proof, access, _ = investigation_trial(h)
    path = h.path + "/incidents/" + iid
    with h.database.connect() as db, db.transaction():
        assert repair.authorize(db, access, iid, proof | change) is None
    incident = h.get(path)
    assert incident["reason"] == reason and incident["linked_task"] is None
    assert not h.get(h.path + "/tasks")["items"]

    with h.database.connect() as db, db.transaction():
        tid = repair.authorize(db, access, iid, proof)
        assert tid and repair.authorize(db, access, iid, proof) == tid
    incident = h.get(path)
    assert incident["linked_task"] == tid and incident["reason"] is None
    assert [t["id"] for t in h.get(h.path + "/tasks")["items"]] == [tid]


def approved_repair(h):
    iid, proof, access, _ = investigation_trial(h)
    with h.database.connect() as db, db.transaction():
        tid = repair.authorize(db, access, iid, proof)
    path = h.path + "/tasks/" + tid
    task = advance(h, path, "fork")
    assert task["status"] == "running"
    return path, task["run_id"], access


def test_revoke_investigation_before_agent_claim_returns_plan_to_owner(hub):
    h = hub
    path, run_id, access = approved_repair(h)
    with h.database.connect() as db, db.transaction():
        lifecycle.enable(db, access, "investigation", False, "revoke before edit")

    class Unexpected(Driver):
        def apply(self, op, guard):
            pytest.fail("Revoked automatic edit dispatched")

    assert Worker(h.database, "test", {"agent": Unexpected(h)}).tick(run_id) is None
    task = h.get(path)
    assert task["status"] == "plan_review" and not task["candidates"]
    assert "approve_plan" in task["actions"]


def test_revoke_investigation_during_qa_prevents_automatic_retry(hub):
    h = hub
    path, run_id, access = approved_repair(h)
    assert advance(h, path, "agent")["status"] == "testing"
    with h.database.connect() as db, db.transaction():
        lifecycle.enable(db, access, "investigation", False, "revoke during QA")
    task = advance(h, path, "qa", fail=True)
    assert task["status"] == "failed" and "authoriz" in task["reason"].lower()
    assert [c["status"] for c in task["candidates"]] == ["failed"]
    with h.database.connect() as db:
        agents = db.execute(
            "SELECT id,status FROM hub_operation WHERE project_id=%s AND kind='agent'", (h.pid,)
        ).fetchall()
    assert agents == [{"id": run_id, "status": "completed"}]


def test_expired_approval_cancels_only_unstarted_preview(hub):
    from test_hub_workflow import action

    h = hub
    path, _, access = approved_repair(h)
    advance(h, path, "agent")
    pending = advance(h, path, "qa")
    assert pending["status"] == "preparing_preview"
    with h.database.connect() as db, db.transaction():
        lifecycle.enable(db, access, "investigation", False, "pause")
        lifecycle.enable(db, access, "investigation", True, "fresh approval required")
    assert Worker(h.database, "preview", {"preview": Driver(h)}).tick(pending["run_id"]) is None
    task = h.get(path)
    assert task["status"] == "passed" and "share_preview" in task["actions"]
    action(h, path, "share_preview")
    assert advance(h, path, "preview")["status"] == "review"
    with h.database.connect() as db:
        statuses = db.execute(
            "SELECT status FROM hub_environment WHERE project_id=%s AND kind='preview' ORDER BY status",
            (h.pid,),
        ).fetchall()
    assert statuses == [{"status": "ready"}, {"status": "retired"}]


def test_failed_repairs_stop_at_authorized_budget(hub):
    path, _, _ = approved_repair(hub)
    for attempt in range(2):
        advance(hub, path, "agent")
        task = advance(hub, path, "qa", fail=True)
        assert task["status"] == ("running" if attempt == 0 else "failed")
    assert "Budget exhausted" in task["reason"] and "revise" not in task["actions"]
    assert Worker(hub.database, "extra", {"agent": Driver(hub)}).tick() is None
