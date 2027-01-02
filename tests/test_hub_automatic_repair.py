import time
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial
from test_hub_workflow import Driver, action, advance, prepare

from server.hub import lifecycle, monitor, operations, repair, reproduction
from server.hub.identity import Problem, digest
from server.hub.jobs import Runner
from server.hub.orchestrator import Controller
from server.hub.worker import Worker


def replay(op, guard):
    """Controlled runner result. The lease, projection and completion audit are real."""
    guard()
    info = op["intent"]
    return dict(
        operation_id=op["id"],
        digest=op["digest"],
        generation=op["generation"],
        external_id="replay-" + op["id"],
        isolated=True,
        production_access=False,
        ready=True,
        point_id=info["point_id"],
        report=dict(
            source_point=info["point_id"],
            digest=info["digest"],
            original_reproduced=True,
            observed=digest("duplicate shipment"),
        ),
    )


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
    with h.database.connect() as db, db.transaction():
        args = access, iid, h.sid, proof["evidence_digest"], proof["sanitized_case"]
        oid = reproduction.queue(db, *args)
        assert reproduction.queue(db, *args) == oid
    runner = Runner(h.database)
    lease = runner.claim("trial", ["reproduce"], oid)
    assert lease
    receipt = runner.execute(lease, SimpleNamespace(apply=replay, project=reproduction.project))
    proof.update(reproduction_id=oid, observation_digest=receipt["report"]["observed"])
    return iid, proof, access, node


def duplicate_completion(db, oid):
    assert (
        db.execute(
            """INSERT INTO hub_audit(actor_id,project_id,event,object_id,detail)
        SELECT actor_id,project_id,event,object_id,detail FROM hub_audit
        WHERE event='completed' AND object_id=%s""",
            (oid,),
        ).rowcount
        == 1
    )


@pytest.mark.parametrize(
    "change",
    [
        "boolean_only",
        "missing_observation",
        "wrong_observation",
        "other_case",
        "advanced",
        "unsafe",
        "manifest_changed",
        "duplicate_audit",
    ],
)
def test_reproduction_must_match_current_clean_base_before_task_creation(hub, change):
    h = hub
    iid, proof, access, _ = investigation_trial(h)
    if change == "boolean_only":
        proof.pop("reproduction_id")
        proof.pop("observation_digest")
    elif change == "missing_observation":
        proof.pop("observation_digest")
    elif change == "wrong_observation":
        proof["observation_digest"] = digest("different result")
    elif change == "other_case":
        proof["sanitized_case"] = digest("different case")
    elif change == "advanced":
        prepare(h, version=43)
    elif change == "duplicate_audit":
        with h.database.connect() as db:
            duplicate_completion(db, proof["reproduction_id"])
    else:
        with h.database.connect() as db:
            db.execute(
                """UPDATE hub_point SET manifest=manifest-%s::text
                WHERE id=(SELECT point_id FROM hub_base WHERE project_id=%s)""",
                ("synthetic_only" if change == "unsafe" else "disks", h.pid),
            )
    with h.database.connect() as db, db.transaction(), pytest.raises(Problem) as error:
        repair.authorize(db, access, iid, proof)
    assert error.value.code == (
        "stale" if change in ("advanced", "manifest_changed") else "reproduction"
    )
    assert not h.get(h.path + "/incidents/" + iid)["linked_task"]
    assert not h.get(h.path + "/tasks")["items"]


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
        ({"sanitized_case": "invalid"}, "Missing sanitized regression case"),
    ],
)
def test_bound_but_ineligible_proof_records_reason_and_can_be_corrected(hub, change, reason):
    h = hub
    iid, proof, access, _ = investigation_trial(h)
    path = h.path + "/incidents/" + iid
    with h.database.connect() as db, db.transaction():
        without_job = {
            k: v for k, v in proof.items() if k not in ("reproduction_id", "observation_digest")
        }
        assert repair.authorize(db, access, iid, without_job | change) is None
    incident = h.get(path)
    assert incident["reason"] == reason and incident["linked_task"] is None
    assert not h.get(h.path + "/tasks")["items"]

    with h.database.connect() as db, db.transaction():
        tid = repair.authorize(db, access, iid, proof)
        assert tid and repair.authorize(db, access, iid, proof) == tid
        assert db.execute(
            "SELECT incident_version,evidence_digest FROM hub_repair WHERE incident_id=%s", (iid,)
        ).fetchone() == {
            "incident_version": proof["version"],
            "evidence_digest": proof["evidence_digest"],
        }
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


def test_advancing_the_recommended_base_keeps_linked_repair_independent(hub):
    path, _, _ = approved_repair(hub)
    prepare(hub, version=43)
    assert advance(hub, path, "agent")["status"] == "testing"
    assert advance(hub, path, "qa")["status"] == "preparing_preview"


@pytest.mark.parametrize(
    "change",
    ["missing", "replacement", "duplicate_audit", "missing_audit", "legacy", "base", "manifest"],
)
def test_reproduction_drift_requires_manual_plan_review(hub, change):
    h = hub
    path, run_id, _ = approved_repair(h)
    if change == "manifest":
        prepare(h, version=43)
    with h.database.connect() as db, db.transaction():
        op = db.execute(
            "SELECT id,receipt FROM hub_operation WHERE project_id=%s AND kind='reproduce'",
            (h.pid,),
        ).fetchone()
        if change == "missing":
            db.execute("UPDATE hub_operation SET receipt=NULL WHERE id=%s", (op["id"],))
        elif change == "missing_audit":
            db.execute("DELETE FROM hub_audit WHERE event='completed' AND object_id=%s", (op["id"],))
        elif change == "duplicate_audit":
            duplicate_completion(db, op["id"])
        elif change == "legacy":
            db.execute(
                """UPDATE hub_repair SET reproduction_id=NULL,reproduction_digest=NULL
                WHERE reproduction_id=%s""",
                (op["id"],),
            )
        elif change == "base":
            db.execute("UPDATE hub_task SET base_version=43 WHERE run_id=%s", (run_id,))
        elif change == "manifest":
            assert (
                db.execute(
                    """UPDATE hub_point p SET manifest=p.manifest-'disks' FROM hub_task t
                WHERE t.run_id=%s AND p.project_id=t.project_id AND p.id=t.base_point""",
                    (run_id,),
                ).rowcount
                == 1
            )
        else:
            op["receipt"]["report"]["observed"] = digest("replacement")
            db.execute(
                "UPDATE hub_operation SET receipt=%s WHERE id=%s", (Jsonb(op["receipt"]), op["id"])
            )
            db.execute(
                """UPDATE hub_audit SET detail=jsonb_build_object('receipt_digest',%s::text)
                WHERE event='completed' AND object_id=%s""",
                (digest(op["receipt"]), op["id"]),
            )
    assert Worker(h.database, "test", {"agent": Driver(h)}).tick(run_id) is None
    task = h.get(path)
    assert task["status"] == "plan_review" and not task["candidates"]
    action(h, path, "approve_plan")
    assert advance(h, path, "agent")["status"] == "testing"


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


def test_unpinned_investigation_requires_manual_plan_approval(hub):
    h = hub
    iid, proof, access, _ = investigation_trial(h)
    with h.database.connect() as db, db.transaction():
        tid = repair.authorize(db, access, iid, proof)
        assert db.execute("DELETE FROM hub_point_pin WHERE owner_id=%s", (iid,)).rowcount
    path = h.path + "/tasks/" + tid
    task = advance(h, path, "fork")
    assert task["status"] == "plan_review" and "approve_plan" in task["actions"]
    action(h, path, "approve_plan")
    assert advance(h, path, "agent")["status"] == "testing"


@pytest.mark.parametrize("change", ["new_digest", "matched_drift", "missing_audit", "duplicate_audit"])
def test_replacement_diagnostics_cannot_authorize_original_edit(hub, change):
    h = hub
    path, run_id, _ = approved_repair(h)
    with h.database.connect() as db, db.transaction():
        op = db.execute(
            "SELECT id,receipt FROM hub_operation WHERE project_id=%s AND kind='investigate'",
            (h.pid,),
        ).fetchone()
        if change == "missing_audit":
            db.execute("DELETE FROM hub_audit WHERE event='completed' AND object_id=%s", (op["id"],))
        elif change == "duplicate_audit":
            duplicate_completion(db, op["id"])
        else:
            report = op["receipt"]["diagnostics"]
            if change == "new_digest":
                # Even a freshly audited replacement cannot reuse the previous grant.
                report["evidence_digest"] = digest("replacement")
                db.execute(
                    """UPDATE hub_audit SET detail=jsonb_build_object('receipt_digest',%s::text)
                    WHERE event='completed' AND object_id=%s""",
                    (digest(op["receipt"]), op["id"]),
                )
            else:
                report["clock_delta_ms"] += 1
            db.execute(
                "UPDATE hub_operation SET receipt=%s WHERE id=%s", (Jsonb(op["receipt"]), op["id"])
            )
            db.execute(
                """UPDATE hub_investigation SET diagnostics=%s
                WHERE incident_id=(SELECT id FROM hub_incident WHERE linked_task=%s)""",
                (Jsonb(report), path.split("/")[-1]),
            )
    assert Worker(h.database, "test", {"agent": Driver(h)}).tick(run_id) is None
    task = h.get(path)
    assert task["status"] == "plan_review" and not task["candidates"]
    assert "authorization changed" in task["reason"]


@pytest.mark.parametrize("failed", [False, True])
def test_lost_isolation_at_qa_blocks_preview_and_retry(hub, failed):
    h = hub
    path, _, _ = approved_repair(h)
    assert advance(h, path, "agent")["status"] == "testing"
    with h.database.connect() as db:
        db.execute("""UPDATE hub_environment SET observed='{"host":"DEV."}' WHERE id=%s""", (h.eid,))
    task = advance(h, path, "qa", fail=failed)
    assert task["status"] == ("failed" if failed else "passed")
    if failed:
        assert "authorization changed" in task["reason"]
    else:
        assert "share_preview" in task["actions"]
    with h.database.connect() as db:
        assert not db.execute(
            """SELECT 1 FROM hub_operation WHERE project_id=%s
            AND kind IN ('agent','preview') AND status='queued'""",
            (h.pid,),
        ).fetchone()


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


@pytest.mark.parametrize("change", ["gate", "legacy", "different_revision", "missing_receipt", "replay"])
def test_expired_approval_cancels_only_unstarted_preview(hub, change):
    h = hub
    path, _, access = approved_repair(h)
    advance(h, path, "agent")
    pending = advance(h, path, "qa")
    assert pending["status"] == "preparing_preview"
    with h.database.connect() as db, db.transaction():
        if change == "gate":
            lifecycle.enable(db, access, "investigation", False, "pause")
            lifecycle.enable(db, access, "investigation", True, "fresh approval required")
        elif change == "legacy":
            db.execute(
                "UPDATE hub_repair SET incident_version=NULL,evidence_digest=NULL WHERE task_id=%s",
                (pending["id"],),
            )
        elif change == "replay":
            db.execute(
                """UPDATE hub_operation SET receipt=receipt-'report'
                WHERE project_id=%s AND kind='reproduce'""",
                (h.pid,),
            )
        elif change == "different_revision":
            assert (
                db.execute(
                    """UPDATE hub_repair r SET incident_version=v.id FROM hub_revision v
                WHERE r.task_id=%s AND v.project_id=%s AND v.id<>r.incident_version""",
                    (pending["id"], h.pid),
                ).rowcount
                == 1
            )
        else:
            assert (
                db.execute(
                    """UPDATE hub_operation SET receipt=receipt-'diagnostics'
                WHERE project_id=%s AND kind='investigate'""",
                    (h.pid,),
                ).rowcount
                == 1
            )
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
