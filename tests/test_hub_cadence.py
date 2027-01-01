"""Exercise capture scheduling and the member-visible record against a temporary ledger."""

import pytest
from psycopg.types.json import Jsonb
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial
from test_hub_pressure import GOOD
from test_hub_workspace_points import Inventory

from server.hub import monitor, operations
from server.hub.points import Points
from server.hub.virtax import Virtax
from server.hub.worker import Worker


def status(h):
    rows = h.get(h.path + "/environments", token=h.dev)["items"]
    assert all("snapshot" not in row for row in rows if row["kind"] != "production")
    return next(row for row in rows if row["id"] == h.eid).get("snapshot")


def test_completed_slot_survives_point_reclamation_without_becoming_restorable(hub, monkeypatch):
    h = hub
    owner, start, _, _, _, worker = trial(h)
    assert status(h) is None
    with h.database.connect() as db, db.transaction():
        first = monitor.captures(db, owner, now=start)
    point = worker.tick(first["operation_id"])["receipt"]["point_id"]
    with h.database.connect() as db, db.transaction():
        db.execute("UPDATE hub_point SET status='removed',expires_at=now() WHERE id=%s", (point,))
        assessment = monitor.captures(db, owner, now=start + 39, health={})
        assert assessment["covered"] == 1 and not assessment["keep"]
    monkeypatch.setattr(monitor, "_seconds", lambda db: start + 40)
    assert status(h) == dict(
        mode="pause",
        reason="missing_sample",
        interval_seconds=60,
        observed_at=start + 39,
        stale=False,
        planned=3,
        covered=1,
        gap_count=1,
        gaps=[dict(start=start + 10, end=start + 30)],
    )
    monkeypatch.setattr(monitor, "_seconds", lambda db: start + 50)
    assert status(h)["stale"] is True


def test_status_bounds_history_and_fences_old_writer(hub, monkeypatch):
    h = hub
    owner, start, *_ = trial(h)
    sample = dict(GOOD, environment_id=h.eid, observed_at=start - 8)
    monkeypatch.setattr(monitor, "_seconds", lambda db: start)
    with h.database.connect() as db, db.transaction():
        monitor.captures(db, owner, now=start, health=sample)
        db.execute(
            "UPDATE hub_monitor SET gaps=%s,planned=60 WHERE environment_id=%s",
            (Jsonb(list(range(start - 600, start, 20))), h.eid),
        )
    report = status(h)
    assert report["mode"] == "normal" and not report["stale"]
    assert report["covered"] == report["gap_count"] == 30 and len(report["gaps"]) == 20
    assert report["gaps"][0] == dict(start=start - 20, end=start - 10)
    monkeypatch.setattr(monitor, "_seconds", lambda db: start + 3)
    assert status(h)["stale"] is True
    monkeypatch.setattr(monitor, "_seconds", lambda db: start)
    with h.database.connect() as db:
        db.execute("UPDATE hub_environment SET generation=generation+1 WHERE id=%s", (h.eid,))
    assert status(h)["stale"] is True


def sample(h, now, **parts):
    return dict(GOOD, environment_id=h.eid, observed_at=now, **parts)


@pytest.mark.parametrize("bad", [dict(current_p99_ms=106), dict(timeout_delta_pp=0.011)])
def test_recovery_survives_monitor_restarts_and_does_not_fill_missed_slots(hub, bad, monkeypatch):
    h = hub
    owner, start, *_ = trial(h)

    def plan(t, **fields):
        with h.database.connect() as db, db.transaction():
            return monitor.captures(db, owner, now=t, health=sample(h, t, **fields))

    assert plan(start, **bad)["capture_mode"] == "pause"
    for t in range(start + 1, start + 61, 10):
        row = plan(t)
        assert row["pause_reason"] == "latency_recovery" and not row["capture"]
    # A second veto resets the entire streak and also blocks the minute boundary.
    assert plan(start + 59, **bad)["capture_mode"] == "pause"
    for t in range(start + 60, start + 120, 10):
        row = plan(t)
        assert row["pause_reason"] == "latency_recovery" and not row["capture"]
    monkeypatch.setattr(monitor, "_seconds", lambda db: start + 110)
    assert status(h)["reason"] == "latency_recovery"
    probe = plan(start + 120)
    assert probe["pause_reason"] == "latency_probe" and probe["interval"] == 60
    assert probe["capture"] == dict(kind="scheduled", slot=start + 120)
    assert probe["gaps"] == list(range(start, start + 120, 10))
    # No receipt yet. A scheduled intent alone never restores the original frequency.
    assert plan(start + 130)["pause_reason"] == "latency_probe"


def test_scheduled_intent_queued_before_a_veto_cannot_run_after_one_good_sample(hub):
    h = hub
    owner, _, _, _, _, worker = trial(h)
    with h.database.connect() as db, db.transaction():
        now = monitor._seconds(db)
        slot = now // 10 * 10
        pending = monitor.captures(db, owner, now=slot, health=sample(h, slot))
        monitor.captures(db, owner, now=now, health=sample(h, now, current_p99_ms=200))
        monitor.captures(db, owner, now=now, health=sample(h, now))
    reply = worker.tick(pending["operation_id"])
    assert reply["status"] == "skipped"
    assert reply["reason"] in {"reduced_cadence", "latency_recovery", "expired_slot"}


def test_delayed_capture_never_runs_as_a_catchup(hub):
    h = hub
    owner, _, _, _, _, worker = trial(h)
    with h.database.connect() as db, db.transaction():
        old = monitor._seconds(db) // 10 * 10 - 30
        op = monitor.captures(db, owner, now=old, health=sample(h, old))["operation_id"]
        now = monitor._seconds(db)
        assert not monitor.captures(db, owner, now=now, health=sample(h, now))["capture"]
    assert worker.tick(op) == dict(id=op, status="skipped", reason="expired_slot")
    assert worker.tick(op) is None
    with h.database.connect() as db, db.transaction():
        now = monitor._seconds(db)
        result = monitor.captures(db, owner, now=now, health=sample(h, now))
        assert result["capture"]["slot"] == now // 10 * 10 and result["operation_id"] != op
        assert old in result["gaps"] and not result["covered"]


@pytest.mark.parametrize("timing", ["queue", "last_check", "after_send", "lost_reply"])
def test_pressure_at_each_side_of_sdk_dispatch(hub, timing):
    h = hub
    owner, _, _, rid, *_ = trial(h)
    lab = Inventory()
    with h.database.connect() as db, db.transaction():
        db.execute("""UPDATE hub_environment SET observed='{"host":"host-one"}' WHERE id=%s""", (h.eid,))
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,environment_id,project_id,generation)
            VALUES ('vm',%s,%s,%s,1)""",
            (lab.source.id, h.eid, h.pid),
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
                id="pressure",
                kind="process_exit",
            ),
        )
        request = monitor.captures(db, owner, now=now, health=sample(h, now))
        assert request["capture"]["incident_id"] == iid
        op = request["operation_id"]

    def pause():
        with h.database.connect() as db, db.transaction():
            now = monitor._seconds(db)
            result = monitor.captures(db, owner, now=now, health=sample(h, now, current_p99_ms=520))
            assert result["capture_mode"] == "pause" and not result["capture"]

    def placement(operation, machine, action):
        if timing == "last_check" and action == "create-point":
            pause()
        return lab.placement_for(operation, machine, action)

    if timing == "queue":
        pause()
    if timing in ("after_send", "lost_reply"):
        original = lab.client.machine.capture

        def slow(*args, **kwargs):
            response = original(*args, **kwargs)
            pause()
            if timing == "lost_reply":
                raise TimeoutError("capture acknowledgement lost")
            return response

        lab.client.machine.capture = slow
    platform = Virtax(h.database, lab.client, placement, lab.guest)
    worker = Worker(h.database, "capture", {"capture": Points(h.database, platform, None)})
    result = worker.tick(op)
    if timing == "lost_reply":
        assert result["status"] == "held" and len(lab.cuts) == 1
        assert worker.tick(op) is None
    elif timing == "after_send":
        assert result["status"] == "completed" and len(lab.cuts) == 1
    else:
        assert result == dict(id=op, status="skipped", reason="paused") and not lab.cuts
    with h.database.connect() as db, db.transaction():
        now = monitor._seconds(db)
        next_plan = monitor.captures(db, owner, now=now, health=sample(h, now))
    if timing == "lost_reply":
        assert not next_plan["capture"] and op in next_plan["pending"]
        return
    if timing == "after_send":
        assert next_plan["pins"][iid]["additional"] == [result["receipt"]["point_id"]]
        return
    assert next_plan["capture"] == dict(kind="incident", incident_id=iid)
    assert next_plan["operation_id"] != op and worker.tick(op) is None
    worker = Worker(
        h.database,
        "retry",
        {
            "capture": Points(
                h.database, Virtax(h.database, lab.client, lab.placement_for, lab.guest), None
            )
        },
    )
    assert worker.tick(next_plan["operation_id"])["status"] == "completed"
    assert len(lab.cuts) == 1
