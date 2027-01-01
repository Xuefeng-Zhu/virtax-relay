"""Exercise capture scheduling and the member-visible record against a temporary ledger."""

import pytest
from psycopg.types.json import Jsonb
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_monitor import trial
from test_hub_pressure import GOOD
from test_hub_workspace_points import Inventory

from server.hub import monitor, operations
from server.hub.identity import Problem, grant
from server.hub.lifecycle import enable
from server.hub.points import Points
from server.hub.virtax import Virtax
from server.hub.worker import Worker


def status(h):
    rows = h.get(h.path + "/environments", token=h.dev)["items"]
    assert all("snapshot" not in row for row in rows if row["kind"] != "production")
    return next(row for row in rows if row["id"] == h.eid).get("snapshot")


def test_completed_slot_survives_point_reclamation_without_becoming_restorable(hub, monkeypatch):
    h = hub
    owner, start, _, _, _, worker = trial(h, scheduled=True)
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
    owner, start, *_ = trial(h, scheduled=True)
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


def alert(db, h, revision, now):
    return operations.observe(
        db,
        h.pid,
        dict(
            project_id=h.pid,
            environment_id=h.eid,
            service_id=h.sid,
            deployment_id=revision,
            at=now,
            id="exit",
            kind="process_exit",
        ),
    )


def test_default_has_no_periodic_jobs_or_false_gaps_but_pins_an_incident(hub, monkeypatch):
    h = hub
    owner, start, _, revision, probe, worker = trial(h)
    now = start + 3600
    monkeypatch.setattr(monitor, "_seconds", lambda db: now)
    for at in (start, start + 10, now):
        with h.database.connect() as db, db.transaction():
            plan = monitor.captures(db, owner, now=at, health=sample(h, at))
            assert plan["capture"] is None and plan["interval"] is None
            assert plan["planned"] == plan["covered"] == 0 and not plan["gaps"]
            assert not db.execute(
                "SELECT 1 FROM hub_capture WHERE environment_id=%s", (h.eid,)
            ).fetchone()
    report = status(h)
    assert report["mode"] == "incident" and report["interval_seconds"] is None
    assert report["planned"] == report["covered"] == report["gap_count"] == 0
    assert not report["gaps"] and not report["stale"]
    with h.database.connect() as db, db.transaction():
        iid = alert(db, h, revision, now)
        request = monitor.captures(db, owner, now=now)
        assert request["capture"] == dict(kind="incident", incident_id=iid)
        assert request["pins"][iid] == dict(before=None, additional=[])
    probe.now = now
    point = worker.tick(request["operation_id"])["receipt"]["point_id"]
    with h.database.connect() as db, db.transaction():
        later = monitor.captures(db, owner, now=now + 60)
        assert later["pins"][iid] == dict(before=None, additional=[point])
        assert later["capture"] is None and not later["gaps"]


@pytest.mark.parametrize("reenable", [False, True])
def test_old_queued_schedule_neither_dispatches_nor_delays_an_incident(hub, reenable):
    h = hub
    owner, start, _, revision, probe, worker = trial(h, scheduled=True)
    with h.database.connect() as db, db.transaction():
        old = monitor.captures(db, owner, now=start)["operation_id"]
        enable(db, owner, "rolling_snapshots", False, "disable")
        if reenable:
            enable(db, owner, "rolling_snapshots", True, "new choice")
        iid = alert(db, h, revision, start + 30)
        request = monitor.captures(db, owner, now=start + 30)
        assert request["capture"] == dict(kind="incident", incident_id=iid)
        assert not request["pending"] and not request["gaps"]
    worker.tick(old)
    with h.database.connect() as db:
        stale = db.execute("SELECT status FROM hub_operation WHERE id=%s", (old,)).fetchone()
        assert stale["status"] == "denied"
    probe.now = start + 30
    assert worker.tick(request["operation_id"])["status"] == "completed"


@pytest.mark.parametrize("change", ["disabled", "reopened", "old_ledger", "writer", "owner"])
def test_unsent_incident_survives_dispatch_rejection(hub, change):
    h = hub
    owner, now, _, revision, _, worker = trial(h)
    with h.database.connect() as db, db.transaction():
        iid = alert(db, h, revision, now)
        notify = monitor.respond(db, owner, iid, now=now)["notify"]
        old = monitor.captures(db, owner, now=now)["operation_id"]
    assert worker.tick(notify)["status"] == "completed"
    with h.database.connect() as db, db.transaction():
        if change == "writer":
            db.execute("UPDATE hub_environment SET generation=generation+1 WHERE id=%s", (h.eid,))
        elif change == "owner":
            db.execute("UPDATE hub_actor SET version=version+1 WHERE id=%s", (owner.actor_id,))
        else:
            enable(db, owner, "investigation", False, "maintenance")
            if change != "disabled":
                enable(db, owner, "investigation", True, "new authorization")
    assert worker.tick(old) is None
    with h.database.connect() as db, db.transaction():
        assert db.execute("SELECT status FROM hub_operation WHERE id=%s", (old,)).fetchone() == {
            "status": "denied"
        }
        if change == "old_ledger":
            # Before this repair the rejected attempt retained both bindings.
            db.execute("UPDATE hub_capture SET incident_id=%s WHERE operation_id=%s", (iid, old))
            db.execute("UPDATE hub_outbox SET status='dispatched' WHERE operation_id=%s", (old,))
        else:
            assert db.execute(
                "SELECT status FROM hub_outbox WHERE operation_id=%s", (old,)
            ).fetchone() == {"status": "queued"}
        if change == "disabled":
            assert monitor.captures(db, owner, now=now) is None
            enable(db, owner, "investigation", True, "new authorization")
        if change == "owner":
            with pytest.raises(Problem):
                monitor.captures(db, owner, now=now)
            owner = grant(db, h.owner, h.pid, "owner")
        assert alert(db, h, revision, now) == iid
        assert not monitor.respond(db, owner, iid, now=now)
        plan = monitor.captures(db, owner, now=now)
        assert plan["capture"] == dict(kind="incident", incident_id=iid)
        new = plan["operation_id"]
        assert new != old and monitor.captures(db, owner, now=now)["pending"] == [new]
    assert worker.tick(old) is None and worker.tick(notify) is None
    point = worker.tick(new)["receipt"]["point_id"]
    with h.database.connect() as db, db.transaction():
        result = monitor.captures(db, owner, now=now + 1)
        assert result["capture"] is None and result["pins"][iid]["additional"] == [point]
        assert db.execute(
            "SELECT action,operation_id FROM hub_outbox WHERE incident_id=%s AND status='confirmed' "
            "ORDER BY action",
            (iid,),
        ).fetchall() == [
            dict(action="capture", operation_id=new),
            dict(action="notify", operation_id=notify),
        ]


def test_denied_label_alone_does_not_allow_retry_of_an_uncertain_cut(hub):
    h = hub
    owner, now, _, revision, _, worker = trial(h)
    with h.database.connect() as db, db.transaction():
        iid = alert(db, h, revision, now)
        oid = monitor.captures(db, owner, now=now)["operation_id"]
    lease = worker.runner.claim("test", ["capture"], oid)
    assert lease
    with h.database.connect() as db, db.transaction():
        # A stale label contradicts a live lease. The outbox must stay bound.
        db.execute("UPDATE hub_operation SET status='denied' WHERE id=%s", (oid,))
        with pytest.raises(Problem):
            monitor.captures(db, owner, now=now)
        assert db.execute(
            """SELECT 1 FROM hub_outbox o JOIN hub_capture c USING (operation_id,incident_id)
            WHERE o.operation_id=%s AND o.incident_id=%s AND o.status='dispatched'""",
            (oid, iid),
        ).fetchone()


@pytest.mark.parametrize("acknowledged", [True, False])
def test_sent_incident_is_not_retried_when_an_epoch_changes(hub, acknowledged):
    h = hub
    owner, now, _, revision, probe, worker = trial(h)
    with h.database.connect() as db, db.transaction():
        iid = alert(db, h, revision, now)
        oid = monitor.captures(db, owner, now=now)["operation_id"]
    original, cuts = probe.apply, []

    def submit(op, guard):
        receipt = original(op, guard)
        cuts.append(receipt["point_id"])
        if not acknowledged:
            raise TimeoutError("lost receipt")
        return receipt

    probe.apply = submit
    assert worker.tick(oid)["status"] == ("completed" if acknowledged else "held")
    with h.database.connect() as db, db.transaction():
        enable(db, owner, "investigation", False, "maintenance")
        enable(db, owner, "investigation", True, "restart")
        plan = monitor.captures(db, owner, now=now + 1)
        assert plan["capture"] is None
        assert plan["pending"] == ([] if acknowledged else [oid])
        assert plan["pins"][iid]["additional"] == (cuts if acknowledged else [])
        assert db.execute("SELECT status FROM hub_outbox WHERE operation_id=%s", (oid,)).fetchone()[
            "status"
        ] == ("confirmed" if acknowledged else "dispatched")
    assert worker.tick(oid) is None and len(cuts) == 1


def attach_writer(db, h, lab):
    db.execute("""UPDATE hub_environment SET observed='{"host":"host-one"}' WHERE id=%s""", (h.eid,))
    db.execute(
        """INSERT INTO hub_resource(kind,external_id,environment_id,project_id,generation)
        VALUES ('vm',%s,%s,%s,1)""",
        (lab.source.id, h.eid, h.pid),
    )


@pytest.mark.parametrize("timing", ["before_cut", "after_send"])
def test_rolling_gate_is_checked_up_to_the_sdk_call_and_preserves_sent_receipts(hub, timing):
    h, lab = hub, Inventory()
    owner, _, _, revision, *_ = trial(h, scheduled=True)
    with h.database.connect() as db, db.transaction():
        attach_writer(db, h, lab)
        slot = monitor._seconds(db) // 10 * 10
        # Even a private trial without a health feed must enforce the gate.
        scheduled = monitor.captures(db, owner, now=slot)["operation_id"]
    changes = []

    def revoke():
        with h.database.connect() as db, db.transaction():
            enable(db, owner, "rolling_snapshots", False, "stop")
            changes.append(enable(db, owner, "rolling_snapshots", True, "fresh opt-in"))

    def placement(op, machine, action):
        if timing == "before_cut" and action == "create-point":
            revoke()
        return lab.placement_for(op, machine, action)

    if timing == "after_send":
        original = lab.client.machine.capture

        def sent(*args, **kwargs):
            point = original(*args, **kwargs)
            revoke()
            return point

        lab.client.machine.capture = sent
    platform = Virtax(h.database, lab.client, placement, lab.guest)
    worker = Worker(h.database, "capture", {"capture": Points(h.database, platform, None)})
    result = worker.tick(scheduled)
    assert len(changes) == 1 and worker.tick(scheduled) is None
    if timing == "after_send":
        assert result["status"] == "completed" and len(lab.cuts) == 1
    else:
        assert result == dict(id=scheduled, status="skipped", reason="rolling_disabled")
        assert not lab.cuts
    with h.database.connect() as db, db.transaction():
        now = monitor._seconds(db) + 1
        iid = alert(db, h, revision, now)
        plan = monitor.captures(db, owner, now=now)
        assert plan["capture"] == dict(kind="incident", incident_id=iid)
        assert plan["pins"][iid]["before"] == (result["receipt"]["point_id"] if lab.cuts else None)


def test_disabled_period_does_not_manufacture_gaps_or_lose_existing_evidence(hub):
    h = hub
    owner, start, _, revision, _, worker = trial(h, scheduled=True)
    with h.database.connect() as db, db.transaction():
        op = monitor.captures(db, owner, now=start)["operation_id"]
    before = worker.tick(op)["receipt"]["point_id"]
    with h.database.connect() as db, db.transaction():
        previous = monitor.captures(db, owner, now=start + 30, health={})
        assert previous["gaps"] == [start + 10, start + 20]
        enable(db, owner, "rolling_snapshots", False, "pause")
    assert status(h)["mode"] == "incident" and not status(h)["gaps"]
    with h.database.connect() as db, db.transaction():
        iid = alert(db, h, revision, start + 40)
        request = monitor.captures(db, owner, now=start + 40)
        assert request["pins"][iid]["before"] == before
        assert request["capture"] == dict(kind="incident", incident_id=iid)
        enable(db, owner, "rolling_snapshots", True, "resume")
    assert status(h) is None
    with h.database.connect() as db, db.transaction():
        resumed = monitor.captures(db, owner, now=start + 120)
        assert resumed["planned"] == 0 and not resumed["gaps"]
        assert resumed["pending"] == [request["operation_id"]]
        assert resumed["interval"] == 10 and resumed["capture"] is None


@pytest.mark.parametrize("bad", [dict(current_p99_ms=106), dict(timeout_delta_pp=0.011)])
def test_recovery_survives_monitor_restarts_and_does_not_fill_missed_slots(hub, bad, monkeypatch):
    h = hub
    owner, start, *_ = trial(h, scheduled=True)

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
    owner, _, _, _, _, worker = trial(h, scheduled=True)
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
    owner, _, _, _, _, worker = trial(h, scheduled=True)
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
        attach_writer(db, h, lab)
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
