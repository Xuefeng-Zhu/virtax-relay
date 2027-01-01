"""Real Hub API + PostgreSQL checks for independent business impact reviews."""

from threading import Event
from types import SimpleNamespace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import Business, action, observe, prepare

from server.hub import impact, operations
from server.hub.identity import Problem, digest
from server.hub.orchestrator import Controller
from server.hub.worker import Worker


def analysis(request, items=None):
    return dict(
        request_digest=digest(request),
        action="reconcile_order",
        complete=True,
        items=request["objects"] if items is None else items,
    )


def refresh(h, iid, reader=analysis):
    return impact.refresh(h.database, h.owner, h.pid, iid, reader)


def report(h, number):
    with h.database.connect() as db, db.transaction():
        return operations.observe(
            db,
            h.pid,
            dict(
                id="event-" + number,
                kind="missing_order",
                object_id=number,
                service_id=h.sid,
                environment_id=h.eid,
                project_id=h.pid,
                deployment_id="v42",
                at=501,
            ),
        )


def proposal(h):
    prepare(h)
    iid = observe(h)
    assert refresh(h, iid)
    (review,) = h.get("")["reviews"]
    return iid, h.path + "/incidents/" + iid, review["id"]


@pytest.mark.parametrize(
    "fault", ["missing", "foreign", "duplicate", "digest", "action", "timeout", "changed_input"]
)
def test_unknown_impact_requires_a_new_observation(hub, fault):
    h = hub
    iid, path, review = proposal(h)

    def reader(req):
        if fault == "timeout":
            raise TimeoutError
        if fault == "changed_input":
            req["objects"].append("new")
        return analysis(req) | {
            "missing": dict(complete=False),
            "foreign": dict(items=["other"]),
            "duplicate": dict(items=["1", "1"]),
            "digest": dict(request_digest=digest("different")),
            "action": dict(action="reconcile_refund"),
        }.get(fault, {})

    with pytest.raises((Problem, TimeoutError)):
        refresh(h, iid, reader)
    assert "approve_compensation" not in h.get(path)["actions"]
    action(h, path, "approve_compensation", 409, review_id=review)
    assert refresh(h, iid)
    assert "approve_compensation" in h.get(path)["actions"]
    assert [r["id"] for r in h.get("")["reviews"]] == [review]


@pytest.mark.parametrize("change", ["generation", "signal", "gate", "service"])
def test_changed_context_fences_stale_approval_and_late_reader(hub, change):
    h = hub
    iid, path, review = proposal(h)

    def racing(req):
        if change == "signal":
            assert report(h, "private-17") == iid
        with h.database.connect() as db, db.transaction():
            if change == "generation":
                db.execute("UPDATE hub_environment SET generation=generation+1 WHERE id=%s", (h.eid,))
            if change == "service":
                db.execute("UPDATE hub_service SET version=version+1 WHERE id=%s", (h.sid,))
            if change == "gate":
                db.execute(
                    "UPDATE hub_feature SET epoch=epoch+1 WHERE project_id=%s AND feature='compensation'",
                    (h.pid,),
                )
        return analysis(req, ["1"])

    assert refresh(h, iid, racing) is None
    action(h, path, "approve_compensation", 409, review_id=review)
    assert "private-17" not in str(h.get(path))
    assert refresh(h, iid)
    assert h.get(path)["compensation_count"] == (17 if change == "signal" else 16)
    if change == "signal":
        action(h, path, "approve_compensation", 409, review_id=review)
    assert refresh(h, iid, lambda req: analysis(req, []))
    assert not h.get("")["reviews"] and h.get(path)["compensation_status"] is None


def test_completed_requeues_do_not_prove_recovery(hub):
    h = hub
    iid, path, review = proposal(h)
    business = Business(True)

    def adapter(scope, incident):
        assert scope == (h.pid, h.eid, 1) and incident == iid
        return business

    runner = Worker(
        h.database, "business", {"compensate": operations.Compensation(h.database, adapter_for=adapter)}
    )
    assert runner.tick() is None and not business.calls
    action(h, path, "approve_compensation", review_id=review)
    result = runner.tick()
    assert result["status"] == "held"
    assert refresh(h, iid, lambda *_: pytest.fail("analysis while uncertain")) is None
    assert runner.reconcile(h.pid, result["id"]) is None
    business.unknown = False
    assert runner.reconcile(h.pid, result["id"])["reconciled"]
    assert runner.tick()["status"] == "completed" and len(business.calls) == 16
    assert any("before closing" in line for line in h.get(path)["evidence"])
    with pytest.raises(Problem):
        refresh(h, iid)

    def resolve():
        with h.database.connect() as db, db.transaction():
            operations.resolve(
                db,
                h.pid,
                iid,
                dict(
                    incident_id=iid,
                    production_version=h.get(path)["production_version"],
                    original_case=True,
                    new_orders=True,
                    backlog=True,
                ),
            )

    with pytest.raises(Problem):
        resolve()
    refresh(h, iid, lambda req: analysis(req, []))
    resolve()
    action(h, path, "close")
    assert h.get(path)["status"] == "closed" and runner.tick() is None


@pytest.mark.parametrize("continuation", [False, True])
def test_revoked_before_dispatch_requires_fresh_analysis_and_new_approval(hub, continuation):
    h = hub
    iid, path, review = proposal(h)
    business = Business(continuation)
    worker = Worker(h.database, "queue", {"compensate": operations.Compensation(h.database, business)})
    action(h, path, "approve_compensation", review_id=review)
    if continuation:
        held = worker.tick()
        assert held["status"] == "held"
        business.unknown = False
        assert worker.reconcile(h.pid, held["id"])["reconciled"]
    sent = set(business.calls.values())
    assert bool(sent) == continuation

    def gate(enabled):
        with h.database.connect() as db:
            db.execute(
                """UPDATE hub_feature SET epoch=epoch+1,enabled=%s
                WHERE project_id=%s AND feature='compensation'""",
                (enabled, h.pid),
            )

    gate(False)
    assert worker.tick() is None and set(business.calls.values()) == sent
    assert h.get(path)["compensation_status"] == "review"
    (replacement,) = h.get("")["reviews"]
    assert review != replacement["id"] and h.get(path)["compensation_count"] == 16 - len(sent)
    gate(True)
    assert "approve_compensation" not in h.get(path)["actions"]
    action(h, path, "approve_compensation", 409, review_id=replacement["id"])
    assert refresh(h, iid, lambda req: analysis(req, sorted(set(req["objects"]) - sent)))
    action(h, path, "approve_compensation", 409, review_id=review)
    assert worker.tick() is None and set(business.calls.values()) == sent
    action(h, path, "approve_compensation", review_id=replacement["id"])
    assert worker.tick()["status"] == "completed"
    assert len(business.calls) == 16 and not h.get("")["reviews"]


@pytest.mark.parametrize("change", ["item", "remove", "after_approval"])
def test_row_drift_cannot_redirect_an_approved_write(hub, change):
    h = hub
    iid, path, review = proposal(h)
    if change == "after_approval":
        action(h, path, "approve_compensation", review_id=review)
    with h.database.connect() as db, db.transaction():
        if change == "remove":
            db.execute("DELETE FROM hub_compensation WHERE incident_id=%s AND item_id='1'", (iid,))
        else:
            db.execute(
                "UPDATE hub_compensation SET item_id='new' WHERE incident_id=%s AND item_id='1'", (iid,)
            )
    if change != "after_approval":
        action(h, path, "approve_compensation", 409, review_id=review)
    business = Business(False)
    worker = Worker(h.database, "scope", {"compensate": operations.Compensation(h.database, business)})
    result = worker.tick()
    assert (not result or result["status"] == "held") and not business.calls


def test_controller_reads_without_blocking_or_executing_business_writes(hub):
    h = hub
    prepare(h)
    iid = observe(h)
    started, release = Event(), Event()

    def reader(req):
        started.set()
        assert release.wait(5)
        return analysis(req)

    controller = Controller(
        h.database,
        h.owner,
        h.pid,
        {},
        worker_id="impact",
        impact_reader=reader,
        telemetry=SimpleNamespace(signals=lambda _: [], nodes=lambda _: [], overloaded=lambda _: True),
    )
    try:
        controller.tick()
        assert started.wait(3)
        controller.tick()
        assert not h.get("")["reviews"]
        assert report(h, "17") == iid
        release.set()
        assert controller.wait_idle(4) and not h.get("")["reviews"]
        controller._next_impact = 0
        controller.tick()
        assert controller.wait_idle(4) and not controller.errors
        (review,) = h.get("")["reviews"]
        assert review["target_id"] == iid and review["kind"] == "compensation"
        assert h.get(h.path + "/incidents/" + iid)["compensation_count"] == 17
    finally:
        release.set()
        controller.close()
