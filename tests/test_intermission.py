"""Intermission enters via Fleet's public actions and crash-safe operation ledger."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import permutations

import pytest

from server.actions import Denied
from server.intermission_policy import Candidate, Resources, choose_victim
from server.provider import ReviewRequired

pytest_plugins = ("test_fleet",)

SIZE = Resources(2, 1024)
ZERO = Resources(0, 0)
OWNER = Candidate("job", SIZE, 5_000, 500, 750)


@pytest.mark.parametrize(
    "free,slack,overrides",
    [
        (SIZE, 0, {}),
        (ZERO, 5_000, {}),
        (ZERO, 100, dict(remaining_ms=1250)),
        (ZERO, 100, dict(lost_ms=3750)),
        (ZERO, 100, dict(interruptions=1)),
        (ZERO, 0, dict(size=Resources(1, 8192))),
        (ZERO, 0, dict(size=Resources(8, 512))),
        (ZERO, 0, dict(wake_ms=-1)),
    ],
)
def test_priority_alone_cannot_force_an_interruption(free, slack, overrides):
    assert choose_victim(SIZE, free, [replace(OWNER, **overrides)], slack_ms=slack) is None


def test_deterministic_lowest_total_cost_then_fit_then_id():
    a = replace(OWNER, run_id="a", size=Resources(1, 768))
    b = replace(a, run_id="b")
    c = replace(OWNER, run_id="c", sleep_ms=100, lost_ms=600)
    d = replace(OWNER, run_id="0", size=Resources(4, 768))
    for candidates in permutations([c, b, d, a]):
        assert choose_victim(SIZE, Resources(1, 256), list(candidates), slack_ms=100) == a
    # Another sufficient owner finishing soon is cheaper than interrupting a.
    assert not choose_victim(
        SIZE, ZERO, [OWNER, replace(OWNER, run_id="short", remaining_ms=90)], slack_ms=0
    )


def new(q, priority="batch", **fields):
    return q.new(task="duration", model="fixture", priority=priority, **fields)


def ready(q):
    rid = new(q)
    for _ in range(3):
        assert q.tick()
    assert info(q, rid)["completed"] == 1
    return rid


def info(q, rid):
    return q.get(rid)["job"]["intermission"]


def advance(q):
    # Only accelerate the local pacing interval, never alter a provider result.
    q.query("UPDATE intermission SET due=now() WHERE phase='allocated'")
    return q.tick()


def until(q, rid, state):
    for _ in range(50):
        if q.get(rid)["job"]["status"] == state:
            return
        advance(q)
    pytest.fail("did not reach " + state)


def test_opt_in_only_and_idempotent_across_migration(lab):
    lab.new(priority="batch", expected=422)
    new(lab, priority="super", expected=422)
    new(lab, account="agent", expected=403)
    rid = new(lab, key="test-intent")
    lab.scheduler.migrate(scoped=True)
    assert new(lab, key="test-intent") == rid
    new(lab, "urgent", key="test-intent", expected=409)
    other = lab.new()
    assert "intermission" not in lab.get(other)["job"]
    assert "priority" not in lab.get(other)["job"]["manifest"]
    assert not lab.query("SELECT * FROM intermission WHERE run_id=%s", other)
    lab.get(rid, "blue", 404)


def test_short_remaining_work_and_unrelated_approval_are_left_alone(lab):
    normal = lab.new()
    lab.drain()
    before = lab.get(normal)
    low = ready(lab)
    for _ in range(14):
        assert advance(lab)
    high = new(lab, "urgent")
    assert not lab.tick()
    assert "cost" in info(lab, high)["reason"]
    until(lab, high, "completed")
    assert info(lab, low)["interruptions"] == 0
    assert lab.get(normal) == before


def test_two_urgents_only_one_reservation_then_bounded_resume(lab):
    low = ready(lab)
    with ThreadPoolExecutor(2) as pool:
        urgent = set(pool.map(lambda _: new(lab, "urgent"), range(2)))
        list(pool.map(lab.tick, [1, 2]))
    first = info(lab, low)["peer_id"]
    assert first in urgent
    (second,) = urgent - {first}
    assert info(lab, second)["phase"] == "waiting"
    assert info(lab, low)["phase"] == "suspended"
    assert not lab.query("SELECT * FROM resources WHERE run_id=%s", second)
    until(lab, first, "completed")
    assert advance(lab)
    assert info(lab, low)["phase"] == "allocated"
    assert info(lab, second)["phase"] == "waiting"
    until(lab, second, "completed")
    assert info(lab, low)["interruptions"] == 1
    assert not lab.query("SELECT * FROM fake_objects")
    assert len(lab.query("SELECT * FROM operations WHERE kind='hibernate'")) == 1


def test_other_tenant_uses_its_own_allocation(lab):
    low = ready(lab)
    high = new(lab, "urgent", account="blue")
    lab.tick()
    assert lab.get(high, "blue")["job"]["intermission"]["phase"] == "allocated"
    assert info(lab, low)["interruptions"] == 0
    assert "peer_id" in info(lab, low) and info(lab, low)["peer_id"] is None


@pytest.mark.parametrize("aged", [False, True])
def test_aging_promotes_a_waiter_before_an_unbounded_stream(lab, aged):
    low = new(lab)
    if aged:
        lab.query("UPDATE intermission SET waiting_since=now()-interval '11 seconds'")
    urgent = new(lab, "urgent")
    assert lab.tick()
    assert info(lab, low if aged else urgent)["phase"] == "allocated"
    assert info(lab, urgent if aged else low)["phase"] == "waiting"


@pytest.mark.parametrize("when", ["waiting", "active", "displaced"])
def test_operator_pause_never_auto_resumes(lab, when):
    low = new(lab) if when == "waiting" else ready(lab)
    if when == "displaced":
        high = new(lab, "urgent")
        assert lab.tick()
        assert info(lab, low)["phase"] == "suspended"
    lab.action(low, "pause")
    if when != "displaced":
        high = new(lab, "urgent")
    until(lab, high, "completed")
    lab.scheduler.migrate(scoped=True)
    assert not advance(lab)
    assert lab.get(low)["job"]["status"] == "paused"
    assert not lab.query("SELECT * FROM operations WHERE run_id=%s AND kind='wake'", low)
    lab.action(low, "resume")
    until(lab, low, "completed")
    assert info(lab, low)["completed"] == 16


@pytest.mark.parametrize("state", ["held", "sent", "pending", "review"])
def test_no_handoff_across_a_write_or_unknown_reservation(lab, state):
    low = ready(lab)
    # Plant an external operation at the storage boundary. These sweeps do
    # not offer publish through the API, even to an operator.
    lab.query(
        """INSERT INTO operations(id,run_id,request_key,kind,params,status)
              VALUES('op_fault',%s,'write','publish','{}',%s)""",
        low,
        state if state in ("pending", "review") else "succeeded",
    )
    if state in ("held", "sent"):
        lab.query("INSERT INTO reservations VALUES('op_fault',%s,'ci/publish',1,%s)", low, state)
    high = new(lab, "urgent")
    assert not advance(lab)
    assert info(lab, high)["phase"] == "waiting"
    assert not lab.query("SELECT * FROM operations WHERE kind='hibernate'")


def test_lost_hibernate_ack_restart_same_intent_preserves_current_authority(lab, monkeypatch):
    low = ready(lab)
    prior = lab.get(low)["run"]["branches"][0]
    high = new(lab, "urgent")
    adapter = lab.scheduler.worker.adapter
    original = adapter.apply
    attempts = []

    def drop(kind, oid, args, *, recover):
        result = original(kind, oid, args, recover=recover)
        if kind == "hibernate":
            attempts.append((oid, recover))
            if not recover:
                raise TimeoutError
        return result

    monkeypatch.setattr(adapter, "apply", drop)
    # Crash between durable operation and Fleet settlement.
    with lab.database.connect() as db, db.transaction():
        assert lab.scheduler.claim(db, 1) == low
    assert lab.scheduler.worker.tick(run_id=low)
    assert info(lab, low)["phase"] == "suspending"
    assert not lab.query("SELECT * FROM resources WHERE run_id=%s", high)
    lab.action(low, "revoke")
    lab.scheduler.migrate(scoped=True)
    lab.advance_retry(low)
    assert lab.tick()
    assert attempts == [(attempts[0][0], False), (attempts[0][0], True)]
    assert info(lab, low)["phase"] == "suspended"
    until(lab, high, "completed")
    assert lab.tick()
    later = lab.get(low)["run"]
    assert later["branches"][0] == prior
    wake = later["operations"][-1]["result"]
    assert not wake["allowed"] and wake["policy_version"] == 2
    assert wake["budget"] == later["budget"] == {"held": 0, "limit": 1, "spent": 0}
    assert not later["receipts"] and not later["reservations"]
    until(lab, low, "completed")


@pytest.mark.parametrize("failure", ["denied", "cancel", "expired"])
def test_urgent_does_not_strand_displaced_owner(lab, monkeypatch, failure):
    low = ready(lab)
    high = new(lab, "urgent")
    assert lab.tick() and info(lab, low)["phase"] == "suspended"
    if failure == "denied":
        adapter = lab.scheduler.worker.adapter
        original = adapter.apply

        def deny(kind, oid, args, *, recover):
            if kind == "start":
                raise Denied("Rejected before creation")
            return original(kind, oid, args, recover=recover)

        monkeypatch.setattr(adapter, "apply", deny)
        until(lab, high, "blocked")
    elif failure == "cancel":
        lab.action(high, "cancel")
        until(lab, high, "cancelled")
    else:
        lab.query("UPDATE runs SET deadline_at=now()-interval '1 second' WHERE id=%s", high)
        until(lab, high, "expired")
    until(lab, low, "completed")
    assert info(lab, low)["interruptions"] == 1
    assert info(lab, high)["phase"] == "released"


@pytest.mark.parametrize("failure", ["hibernate", "wake", "start", "false_release"])
def test_unknown_phase_retains_capacity_and_stops_without_blind_retry(lab, monkeypatch, failure):
    low = ready(lab)
    high = new(lab, "urgent")
    adapter = lab.scheduler.worker.adapter
    original = adapter.apply
    calls = []

    def fail(kind, oid, args, *, recover):
        if kind == failure:
            calls.append(oid)
            raise ReviewRequired("Phase unknown")
        if failure == "false_release" and kind == "hibernate":
            calls.append(oid)
            return dict(machine_id=args["machine_id"], phase="hibernated", worker_id=None)
        return original(kind, oid, args, recover=recover)

    monkeypatch.setattr(adapter, "apply", fail)
    owner = high if failure == "start" else low
    until(lab, owner, "blocked")
    assert info(lab, owner)["phase"] == "blocked"
    assert not advance(lab)
    assert len(calls) == 1
    if failure in ("hibernate", "false_release"):
        assert not lab.query("SELECT * FROM resources WHERE run_id=%s", high)
    if failure == "start":
        assert info(lab, low)["phase"] == "suspended"
        assert not lab.query("SELECT * FROM operations WHERE kind='wake'")


@pytest.mark.parametrize("field", ["generation", "owner_op"])
def test_preemption_binding_must_match_at_dispatch_and_after_restart(lab, field):
    low = ready(lab)
    high = new(lab, "urgent")
    bad = "generation+1" if field == "generation" else "NULL"
    lab.query(f"UPDATE intermission SET {field}={bad} WHERE run_id=%s", low)
    lab.scheduler.migrate(scoped=True)
    assert advance(lab)
    assert lab.get(low)["job"]["status"] == "blocked"
    assert info(lab, high)["phase"] == "waiting"
    assert not lab.query("SELECT * FROM operations WHERE kind='hibernate'")


def test_persistent_start_receipt_lost_after_commit_retains_reservation(lab, monkeypatch):
    low = ready(lab)
    high = new(lab, "urgent")
    assert lab.tick()
    adapter = lab.scheduler.worker.adapter
    original = adapter.apply

    def bad_reply(kind, oid, args, *, recover):
        result = original(kind, oid, args, recover=recover)
        if kind == "start":
            raise ReviewRequired("Unreadable allocation identity")
        return result

    monkeypatch.setattr(adapter, "apply", bad_reply)
    assert lab.tick()
    assert info(lab, high)["phase"] == "blocked"
    lab.action(high, "cancel")
    assert lab.tick()
    assert lab.get(high)["job"]["status"] == "blocked"
    assert info(lab, low)["phase"] == "suspended"
    assert not lab.tick()


def test_cancelled_during_handoff_never_runs_start_twice(lab):
    low = ready(lab)
    high = new(lab, "urgent")
    with lab.database.connect() as db, db.transaction():
        assert lab.scheduler.claim(db, 1) == low
    lab.action(high, "cancel")
    lab.scheduler.migrate(scoped=True)
    until(lab, low, "completed")
    assert not lab.query(
        "SELECT * FROM operations WHERE run_id=%s AND kind='start' AND attempts>0", high
    )
    assert not lab.query("SELECT * FROM fake_objects")


def test_late_manual_hold_after_wake_reservation_releases_without_start(lab):
    from server import intermission

    low = ready(lab)
    high = new(lab, "urgent")
    assert lab.tick()
    until(lab, high, "completed")
    with lab.database.connect() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(204185)")
        intermission.plan(db, True)
    assert info(lab, low)["phase"] == "resuming"
    lab.action(low, "pause")
    assert not lab.tick()
    assert lab.get(low)["job"]["status"] == "paused"
    assert info(lab, low)["phase"] == "suspended"
    assert not lab.query("SELECT * FROM operations WHERE kind='wake'")


def test_revoke_while_asleep_visible_at_wake_with_nonzero_budget_history(lab):
    low = ready(lab)
    high = new(lab, "urgent")
    assert lab.tick()
    assert info(lab, low)["phase"] == "suspended"
    # This compute-only job has no effect action. Add a historical, settled
    # synthetic entry to exercise the nonzero accounting seen on wake.
    lab.query(
        """INSERT INTO operations(id,run_id,request_key,kind,params,status)
              VALUES('op_settled',%s,'delivered','effect','{}','succeeded')""",
        low,
    )
    lab.query("INSERT INTO reservations VALUES('op_settled',%s,'fixture',1,'spent')", low)
    lab.query("""INSERT INTO receipts VALUES('rec_demo',%s,'fixture','op_settled',1,now())""", low)
    lab.action(low, "revoke")
    until(lab, high, "completed")
    assert lab.tick()
    run = lab.get(low)["run"]
    wake = run["operations"][-1]["result"]
    assert wake["budget"] == run["budget"] == dict(limit=1, spent=1, held=0)
    assert not wake["allowed"] and wake["receipt_count"] == 1 and wake["policy_version"] == 2


def test_operator_hold_supersedes_unsent_wake_after_restart(lab):
    low = ready(lab)
    high = new(lab, "urgent")
    assert lab.tick()
    until(lab, high, "completed")
    with lab.database.connect() as db, db.transaction():
        assert lab.scheduler.claim(db, 1) == low
    lab.scheduler.migrate(scoped=True)
    lab.action(low, "pause")
    lab.tick()
    assert lab.get(low)["job"]["status"] == "paused"
    assert info(lab, low)["phase"] == "suspended"
    assert lab.query("SELECT status,attempts FROM operations WHERE kind='wake'") == [
        dict(status="denied", attempts=0)
    ]
    lab.action(low, "resume")
    until(lab, low, "completed")
    assert len(lab.query("SELECT * FROM operations WHERE kind='wake' AND attempts=1")) == 1


def test_long_shutdown_cannot_block_expiry_and_other_tenants(lab):
    stale = new(lab)
    lab.query("UPDATE intermission SET waiting_since=now()-interval '25 days'")
    lab.query("UPDATE runs SET deadline_at=now()-interval '1 day'")
    lab.scheduler.migrate(scoped=True)
    other = lab.new(account="blue")
    lab.drain()
    assert lab.get(stale)["job"]["status"] == "expired"
    assert lab.get(other, "blue")["job"]["status"] == "review"


def test_live_claim_withdrawn_by_pause_before_dispatch(lab, monkeypatch):
    low = ready(lab)
    new(lab, "urgent")
    assert lab.tick()
    high = info(lab, low)["peer_id"]
    until(lab, high, "completed")
    dispatch = lab.scheduler.worker.tick

    def pause(*, run_id):
        assert run_id == low
        lab.action(low, "pause")
        return dispatch(run_id=run_id)

    monkeypatch.setattr(lab.scheduler.worker, "tick", pause)
    assert lab.tick()
    state = lab.get(low)
    assert state["job"]["status"] == "paused" and state["job"]["slot"] is None
    assert state["run"]["branches"][0]["phase"] == "hibernated"
    assert not lab.query("SELECT * FROM operations WHERE kind='wake' AND attempts>0")


def test_manual_pause_reconciles_a_started_wake_without_a_second_send(lab, monkeypatch):
    low = ready(lab)
    high = new(lab, "urgent")
    assert lab.tick()
    until(lab, high, "completed")
    adapter = lab.scheduler.worker.adapter
    original = adapter.apply
    calls = []

    def lost(kind, oid, args, *, recover):
        response = original(kind, oid, args, recover=recover)
        if kind == "wake":
            calls.append((oid, recover))
            if not recover:
                raise TimeoutError
        return response

    monkeypatch.setattr(adapter, "apply", lost)
    assert lab.tick()
    lab.action(low, "pause")
    assert lab.get(low)["job"]["status"] == "pausing"
    lab.advance_retry(low)
    until(lab, low, "paused")
    assert calls == [(calls[0][0], False), (calls[0][0], True)]
    assert not lab.tick()
    assert lab.get(low)["run"]["branches"][0]["phase"] == "hibernated"
