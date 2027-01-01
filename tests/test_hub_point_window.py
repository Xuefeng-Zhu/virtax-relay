"""PostgreSQL checks for retention and the evidence used to restore an investigation."""

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial

from server.hub import investigation, monitor, operations, retention
from server.hub.identity import Problem
from server.hub.lifecycle import enable, fork, point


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


def test_full_day_preserves_slot_evidence_as_three_retention_tiers_expire(hub):
    """An accelerated PostgreSQL ledger, not 24 hours of hardware observations."""
    h = hub
    access, now, _, rid, probe, worker = trial(h, scheduled=True)
    start = (now + 899) // 900 * 900
    end = start + 86400
    original = _capture(h, access, probe, worker, start)
    incident = _alert(h, rid, start + 4)
    with h.database.connect() as db, db.transaction(force_rollback=True):
        # Expand a worker receipt into historical slots without allocating VMs.
        db.execute(
            """INSERT INTO hub_point(id,project_id,environment_id,generation,revision_id,
                                      manifest,captured_at,status)
            SELECT p.id||s,p.project_id,p.environment_id,p.generation,p.revision_id,
                   p.manifest,to_timestamp(s),p.status
            FROM hub_point p CROSS JOIN generate_series(%s::bigint,%s::bigint,10) s WHERE p.id=%s""",
            (start + 10, end - 10, original),
        )
        db.execute(
            """INSERT INTO hub_operation(id,project_id,actor_id,actor_version,member_version,kind,
            request_key,digest,environment_id,generation,intent,status,feature_epoch,receipt,created_at)
            SELECT o.id||s,o.project_id,o.actor_id,o.actor_version,o.member_version,o.kind,
                'slot/'||o.environment_id||'/'||s,o.digest,o.environment_id,o.generation,
                o.intent||jsonb_build_object('slot',s),o.status,o.feature_epoch,
                o.receipt||jsonb_build_object('point_id',c.point_id||s),to_timestamp(s)
            FROM hub_capture c JOIN hub_operation o ON c.operation_id=o.id
            CROSS JOIN generate_series(%s::bigint,%s::bigint,10) s WHERE c.point_id=%s""",
            (start + 10, end - 10, original),
        )
        db.execute(
            """INSERT INTO hub_capture(operation_id,environment_id,kind,slot,point_id)
            SELECT operation_id||s,environment_id,kind,s,point_id||s
            FROM hub_capture CROSS JOIN generate_series(%s::bigint,%s::bigint,10) s WHERE point_id=%s""",
            (start + 10, end - 10, original),
        )
        result = monitor.captures(db, access, now=end + 1, health={})
        assert result["planned"] == result["covered"] == 8640 and result["gaps"] == []
        assert result["pins"][incident]["before"] == original
        # The latest slot in each UTC bucket wins. Each new tier starts with
        # a partial bucket at exactly five minutes / one hour before 'end'.
        ages = {300, 3600, *range(10, 300, 10), *range(310, 3600, 60), *range(3610, 86400, 900)}
        expected = {original, *(original + str(end - age) for age in ages)}
        assert set(result["keep"]) == expected
        assert len(result["release"]) == 8640 - len(expected)
        remaining = db.execute(
            "SELECT id FROM hub_point WHERE environment_id=%s AND expires_at IS NULL", (h.eid,)
        ).fetchall()
        assert {r["id"] for r in remaining} == expected
        # The archived timing records must still prove every slot. When the
        # window advances the one genuinely missed slot is visible exactly once.
        jobs = retention.collect(db, h.pid)
        assert {r["point_id"] for r in jobs} == set(result["release"])
        assert len({r["request_key"] for r in jobs}) == len(jobs)
        retry = monitor.captures(db, access, now=end + 9, health={})
        assert retry["covered"] == 8640 and retry["release"] == []
        later = monitor.captures(db, access, now=end + 11, health={})
        assert later["covered"] == 8639 and later["gaps"] == [end]
        assert original in later["keep"]


def test_stalled_removal_cannot_starve_other_expired_points(hub):
    h = hub
    access, start, _, _, probe, worker = trial(h, scheduled=True)
    points = {_capture(h, access, probe, worker, start + dt) for dt in (0, 10, 20)}
    with h.database.connect() as db, db.transaction():
        result = monitor.captures(db, access, now=start + 86500, health={})
        assert set(result["release"]) == points
        jobs = retention.collect(db, h.pid)
    keys = {job["point_id"]: job["request_key"] for job in jobs}
    stalled = jobs[0]["point_id"]
    seen, removed = [], []

    class Storage:
        def lookup(self, pid, snap, key):
            assert pid == h.pid and keys[snap] == key
            seen.append(snap)
            if snap == stalled:
                raise TimeoutError()

        def remove(self, pid, snap, key):
            assert snap != stalled and snap not in removed
            removed.append(snap)
            return dict(project_id=pid, point_id=snap, request_key=key, removed=True)

    for _ in range(2):
        with pytest.raises(TimeoutError):
            retention.reclaim(h.database, access, Storage())
    assert seen[0] == seen[-1] == stalled
    assert set(removed) == points - {stalled}
    with h.database.connect() as db, db.transaction():
        assert retention.collect(db, h.pid) == [jobs[0]]


def test_expiry_skips_a_new_borrower_and_an_in_flight_pin(hub):
    h = hub
    access, start, _, _, probe, worker = trial(h, scheduled=True)
    borrowed = _capture(h, access, probe, worker, start)
    protected = _capture(h, access, probe, worker, start + 10)
    with h.database.connect() as db, db.transaction():
        fork_id = fork(db, h.pid, "investigation", "Read-only investigation", borrowed)
    with h.database.connect() as other, other.transaction():
        retention.pin(other, h.pid, protected, "independent", "manual")
        with h.database.connect() as db, db.transaction():
            db.execute("SET LOCAL lock_timeout='2s'")
            result = monitor.captures(db, access, now=start + 86420, health={})
            assert set(result["keep"]) == {borrowed, protected} and not result["release"]
            assert retention.collect(db, h.pid) == []
    with h.database.connect() as db, db.transaction():
        assert point(db, h.pid, borrowed)["expires_at"] is None
        assert point(db, h.pid, protected)["expires_at"] is None
        db.execute("UPDATE hub_environment SET status='retired' WHERE id=%s", (fork_id,))
        result = monitor.captures(db, access, now=start + 86421, health={})
        assert result["keep"] == [protected] and result["release"] == [borrowed]
        assert [j["point_id"] for j in retention.collect(db, h.pid)] == [borrowed]
