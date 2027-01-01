"""PostgreSQL checks for retention and the evidence used to restore an investigation."""

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial

from server.hub import investigation, monitor, operations, retention
from server.hub.identity import Problem
from server.hub.lifecycle import enable


def _capture(h, access, probe, worker, at):
    with h.database.connect() as db, db.transaction():
        plan = monitor.captures(db, access, now=at)
    probe.now = at
    return worker.tick(plan["operation_id"])["receipt"]["point_id"]


def _alert(h, rid, at, event="down"):
    with h.database.connect() as db, db.transaction():
        return operations.observe(
            db,
            h.pid,
            dict(
                id=event,
                at=at,
                kind="host_down",
                project_id=h.pid,
                environment_id=h.eid,
                service_id=h.sid,
                deployment_id=rid,
            ),
        )


def test_expired_media_does_not_erase_the_oldest_completed_slot(hub):
    h = hub
    access, start, _, _, probe, worker = trial(h, scheduled=True)
    snap = _capture(h, access, probe, worker, start)
    with h.database.connect() as db, db.transaction():
        day = start + 86400
        at_boundary = monitor.captures(db, access, now=day, health={})
        assert at_boundary["release"] == [snap]
        jobs = retention.collect(db, h.pid)
        assert [j["point_id"] for j in jobs] == [snap]
        for second in (1, 9, 10):
            result = monitor.captures(db, access, now=day + second, health={})
            assert result["planned"] == 8640
            assert result["covered"] == int(second < 10)
            assert result["gaps"][0] == start + 10
            assert not result["release"]


def test_reopening_at_same_boundary_does_not_credit_an_earlier_grant(hub):
    h = hub
    access, start, _, _, probe, worker = trial(h, scheduled=True)
    old = _capture(h, access, probe, worker, start)
    with h.database.connect() as db, db.transaction():
        enable(db, access, "rolling_snapshots", False, "pause")
        enable(db, access, "rolling_snapshots", True, "reopen")
        first = monitor.captures(db, access, now=start)
        assert old in first["keep"] and first["capture"] is None
        result = monitor.captures(db, access, now=start + 10)
        assert result["planned"] == 1 and result["gaps"] == [start]
        assert result["capture"] == {"kind": "scheduled", "slot": start + 10}


@pytest.mark.parametrize("phase", ["before_response", "queued", "diagnosed"])
def test_late_observation_changes_the_last_pre_incident_point(hub, phase):
    h = hub
    access, start, node, rid, probe, worker = trial(h, scheduled=True)
    earlier = _capture(h, access, probe, worker, start)
    later = _capture(h, access, probe, worker, start + 10)
    iid = _alert(h, rid, start + 12)
    with h.database.connect() as db, db.transaction():
        plan = monitor.captures(db, access, now=start + 13, health={})
        assert plan["pins"][iid] == {"before": later, "additional": []}
        if phase != "before_response":
            job = monitor.respond(db, access, iid, nodes=[node], now=start + 14)["investigate"]
    if phase == "diagnosed":
        evidence = worker.tick(job)["receipt"]["diagnostics"]["evidence_digest"]
        with h.database.connect() as db:
            assert investigation.evidence(db, h.pid, iid, evidence)
    assert iid == _alert(h, rid, start + 4, "earlier")
    if phase == "diagnosed":
        with h.database.connect() as db, pytest.raises(Problem, match="evidence"):
            investigation.evidence(db, h.pid, iid, evidence)
        return
    if phase == "queued":
        assert worker.tick(job) is None
    with h.database.connect() as db, db.transaction():
        # The response lane can run before the next capture evaluation.
        assert "investigate" not in monitor.respond(db, access, iid, nodes=[node], now=start + 15)
        plan = monitor.captures(db, access, now=start + 16, health={})
        assert plan["pins"][iid] == {"before": earlier, "additional": []}
        job = monitor.respond(db, access, iid, nodes=[node], now=start + 17)["investigate"]
    assert worker.tick(job)["receipt"]["point_id"] == earlier
