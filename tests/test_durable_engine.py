"""Exercise the standalone engine on private PostgreSQL, without a Relay app or a provider."""

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from uuid import uuid4

import pytest

from durable import Conflict, Engine, UnknownOutcome
from server.db import DB
from server.local import postgres


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    with postgres(tmp_path_factory.mktemp("durable")) as url:
        db = DB(url)
        Engine(db).migrate()
        yield db


@pytest.fixture
def queue():
    return "test_" + uuid4().hex


@pytest.fixture
def engine(database, queue):
    return Engine(database, queue=queue, lease_seconds=1)


def activity(name, **options):
    return {"kind": "activity", "name": name, **options}


def ref(path):
    return {"$ref": path}


def eventually(check, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.03)
    pytest.fail("Workflow did not advance before the deadline")


def test_concurrent_start_binds_input_and_definition_per_tenant(engine, database, queue):
    flow = {"steps": {"call": activity("work")}}
    with ThreadPoolExecutor(max_workers=5) as pool:
        ids = list(pool.map(lambda _: engine.start("atlas", "same", flow, {"n": 1}), range(5)))
    assert len(set(ids)) == 1
    with pytest.raises(Conflict):
        engine.start("atlas", "same", flow, {"n": 2})
    with pytest.raises(Conflict):
        engine.start("atlas", "same", {"steps": {"call": activity("other")}}, {"n": 1})
    with pytest.raises(KeyError):
        engine.describe("cedar", ids[0])
    other = engine.start("cedar", "same", flow, {"n": 1})
    assert other != ids[0]
    assert Engine(database, queue=queue + "_other").claim("other", ["work"]) is None
    assert engine.claim("unrelated", ["other"]) is None
    with ThreadPoolExecutor(max_workers=5) as pool:
        leases = list(pool.map(lambda i: engine.claim(f"worker-{i}", ["work"]), range(5)))
    assert sorted(lease.run_id for lease in leases if lease) == sorted([ids[0], other])


def test_enqueue_and_history_share_callers_transaction(engine, database):
    flow = {"steps": {"review": {"kind": "approval", "name": "release"}}}
    with database.connect() as db, db.transaction(force_rollback=True):
        rolled_back = engine.start("atlas", "outer", flow, db=db)
    with pytest.raises(KeyError):
        engine.describe("atlas", rolled_back)
    with database.connect() as db, db.transaction():
        run = engine.start("atlas", "outer", flow, db=db)
    before = engine.history("atlas", run)
    assert run != rolled_back and before[0]["kind"] == "started"
    with pytest.raises(KeyError):
        engine.history("cedar", run)
    with pytest.raises(KeyError):
        engine.approve("cedar", run, "review", "choice", "owner", True)
    engine.approve("atlas", run, "review", "choice", "owner", True)
    after = engine.history("atlas", run, after=before[-1]["seq"])
    assert before + after == engine.history("atlas", run)
    assert after[-1]["kind"] == "succeeded"


def test_worker_crash_reclaims_only_unfinished_work(engine, database, queue):
    flow = {
        "steps": {
            "prepare": activity("prepare"),
            "send": activity("send", after=["prepare"], input=ref("steps.prepare"), attempts=2),
        },
        "output": ref("steps.send"),
    }
    run = engine.start("atlas", "order", flow, {})
    assert engine.tick("first", {"prepare": lambda ctx, value: {"order": 42}})
    program = """
import os, sys
from durable import Engine
from server.db import DB
def crash(ctx, payload):
    assert payload == {"order": 42} and ctx.attempt == 1
    ctx.checkpoint("lookup", payload, lambda: {"product": "sample"})
    ctx.heartbeat()
    print(ctx.key, flush=True)
    os._exit(42)
Engine(DB(sys.argv[1]), queue=sys.argv[2], lease_seconds=1).tick("crashed", {"send": crash})
"""
    crashed = subprocess.run(
        [sys.executable, "-c", program, database.url, queue],
        cwd=Path(__file__).resolve().parents[1],
        stdout=subprocess.PIPE,
        text=True,
        timeout=15,
    )
    assert crashed.returncode == 42
    restarted = Engine(database, queue=queue)
    restarted.migrate()
    resumed = eventually(lambda: restarted.claim("second", ["prepare", "send"]))
    assert (resumed.run_id, resumed.path, resumed.attempt) == (run, "send", 2)
    assert resumed.key == crashed.stdout.strip() and resumed.input == {"order": 42}

    def never_repeat():
        pytest.fail("Committed checkpoint replayed")

    with pytest.raises(Conflict):
        restarted.checkpoint(resumed, "lookup", {"order": 43}, never_repeat)
    assert restarted.checkpoint(resumed, "lookup", resumed.input, never_repeat) == {"product": "sample"}
    restarted.complete(resumed, "sent")
    record = restarted.describe("atlas", run)
    assert record["status"] == "succeeded" and record["output"] == "sent"
    assert record["steps"]["prepare"]["attempt"] == 1
    assert restarted.claim("third", ["prepare", "send"]) is None


def test_expired_owner_is_fenced_even_if_worker_name_is_reused(engine):
    flow = {"steps": {"read": activity("fetch", attempts=2)}}
    run = engine.start("atlas", "fence", flow, {})
    old = engine.claim("same-worker", ["fetch"])
    new = eventually(lambda: engine.claim("same-worker", ["fetch"]))
    assert old.key == new.key and new.attempt == 2
    with pytest.raises(Conflict):
        engine.heartbeat(old)
    with pytest.raises(Conflict):
        engine.complete(old, "stale")
    engine.complete(new, "current")
    assert engine.describe("atlas", run)["steps"]["read"]["output"] == "current"


def test_heartbeat_keeps_lease_during_slow_activity(engine, database, queue):
    run = engine.start("atlas", "long", {"steps": {"slow": activity("wait", attempts=2)}}, {})
    started, release = Event(), Event()

    def slow(ctx, payload):
        started.set()
        assert release.wait(10)
        return "finished"

    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(engine.tick, "one", {"wait": slow})
        try:
            assert started.wait(5)
            time.sleep(1.3)
            assert Engine(database, queue=queue).claim("two", ["wait"]) is None
        finally:
            release.set()
        assert running.result()
    assert engine.describe("atlas", run)["status"] == "succeeded"


def test_parallel_branches_rendezvous_before_join(engine):
    flow = {
        "steps": {
            "left": activity("branch", input="L"),
            "right": activity("branch", input="R"),
            "join": activity(
                "collect", after=["left", "right"], input=[ref("steps.left"), ref("steps.right")]
            ),
        },
        "output": ref("steps.join"),
    }
    run = engine.start("atlas", "pair", flow, {})
    both = Barrier(2, timeout=5)

    def branch(ctx, value):
        both.wait()
        assert engine.claim("early", ["collect"]) is None
        return value.lower()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(lambda worker: engine.tick(worker, {"branch": branch}), ["one", "two"]))
    assert engine.tick("joiner", {"collect": lambda ctx, values: "".join(values)})
    assert engine.describe("atlas", run)["output"] == "lr"


def test_backoff_and_retry_budget_survive_restart(engine, database, queue):
    flow = {"steps": {"check": activity("verify", attempts=2, backoff=0.4)}}
    run = engine.start("atlas", "retry", flow, {})
    calls = []

    def failing(ctx, payload):
        calls.append((ctx.key, ctx.attempt, time.monotonic()))
        raise RuntimeError("retryable failure")

    assert engine.tick("first", {"verify": failing})
    restarted = Engine(database, queue=queue)
    eventually(lambda: restarted.tick("second", {"verify": failing}))
    assert [attempt for _, attempt, _ in calls] == [1, 2]
    assert calls[0][0] == calls[1][0] and calls[1][2] - calls[0][2] >= 0.39
    assert restarted.describe("atlas", run)["status"] == "failed"
    assert restarted.claim("third", ["verify"]) is None


def test_uncertain_outcomes_are_never_blindly_retried(engine):
    def unknown(ctx, payload):
        raise UnknownOutcome("no receipt")

    flow = {"steps": {"send": activity("dispatch", attempts=3)}}
    uncertain = engine.start("atlas", "uncertain", flow, {})
    assert engine.tick("one", {"dispatch": unknown})
    assert engine.describe("atlas", uncertain)["status"] == "held"
    single = engine.start("atlas", "once", {"steps": {"send": activity("dispatch")}}, {})
    assert engine.claim("lost", ["dispatch"]).run_id == single

    def held():
        assert engine.claim("replacement", ["dispatch"]) is None
        return engine.describe("atlas", single)["status"] == "held"

    eventually(held)


def test_reconcile_joins_verified_receipts_without_redispatch(engine, database, queue):
    flow = {
        "steps": {
            "left": activity("send"),
            "right": activity("send"),
            "join": activity(
                "archive", after=["left", "right"], input=[ref("steps.left"), ref("steps.right")]
            ),
        }
    }
    run = engine.start("atlas", "receipts", flow, {})
    leases = [engine.claim(f"worker-{i}", ["send"]) for i in range(2)]
    for lease in leases:
        engine.fail(lease, UnknownOutcome("lost reply"))
    fresh = Engine(database, queue=queue)
    with pytest.raises(KeyError):
        fresh.reconcile("cedar", run, "left", "receipt1", "operator", "A")
    with pytest.raises(Conflict):
        fresh.reconcile("atlas", run, "join", "receipt1", "operator", "A")
    for _ in range(2):
        fresh.reconcile("atlas", run, "left", "receipt1", "operator", "A")
    assert fresh.describe("atlas", run)["status"] == "held"
    assert fresh.claim("third", ["send", "archive"]) is None
    with pytest.raises(Conflict):
        fresh.reconcile("atlas", run, "left", "receipt1", "operator", "changed")
    with pytest.raises(Conflict):
        fresh.reconcile("atlas", run, "right", "receipt1", "operator", "A")
    fresh.reconcile("atlas", run, "right", "receipt2", "operator", "B")
    join = fresh.claim("third", ["send", "archive"])
    assert join.path == "join" and join.input == ["A", "B"]
    fresh.complete(join, "stored")
    assert fresh.describe("atlas", run)["status"] == "succeeded"
    verified = [e["path"] for e in fresh.history("atlas", run) if e["kind"] == "reconciled"]
    assert verified == ["left", "right"]


def test_timer_buffered_signals_and_approval_survive_postgres_restart(tmp_path):
    flow = {
        "steps": {
            "delay": {"kind": "sleep", "seconds": 0.4},
            "first": {"kind": "signal", "name": "reply", "after": ["delay"]},
            "second": {"kind": "signal", "name": "reply", "after": ["first"]},
            "review": {"kind": "approval", "name": "accept", "after": ["second"]},
        }
    }
    with postgres(tmp_path) as url:
        engine = Engine(DB(url))
        engine.migrate()
        before = time.monotonic()
        run = engine.start("atlas", "notify", flow, {})
        engine.signal("atlas", run, "reply", "event1", "one")
        with pytest.raises(Conflict):
            engine.approve("atlas", run, "review", "early", "owner", True)

    with postgres(tmp_path) as url:
        restarted = Engine(DB(url))
        restarted.migrate()
        restarted.signal("atlas", run, "reply", "event1", "one")
        with pytest.raises(Conflict):
            restarted.signal("atlas", run, "reply", "event1", "changed")

        def waiting_for_second():
            restarted.tick("timer", {})
            return restarted.describe("atlas", run)["steps"].get("second", {}).get("status") == "waiting"

        eventually(waiting_for_second)
        assert time.monotonic() - before >= 0.39
        restarted.signal("atlas", run, "reply", "event2", "two")
        assert restarted.describe("atlas", run)["steps"]["review"]["status"] == "waiting"
        for _ in range(2):
            restarted.approve("atlas", run, "review", "decision", "owner", True)
        with pytest.raises(Conflict):
            restarted.approve("atlas", run, "review", "decision", "owner", False)
        record = restarted.describe("atlas", run)
        assert record["status"] == "succeeded"
        assert [record["output"][key] for key in ("first", "second")] == ["one", "two"]
        assert record["output"]["review"] == {"actor": "owner", "approved": True}


def test_rejection_prevents_downstream_dispatch(engine):
    flow = {
        "steps": {
            "review": {"kind": "approval", "name": "release"},
            "publish": activity("deliver", after=["review"]),
        }
    }
    run = engine.start("atlas", "deny", flow, {})
    engine.approve("atlas", run, "review", "decision", "owner", False)
    assert engine.describe("atlas", run)["status"] == "failed"
    assert engine.claim("worker", ["deliver"]) is None


def test_nested_approval_binds_full_path(engine):
    flow = {"steps": {"review": {"kind": "approval", "name": "accept"}}}
    name = "sub_" + "x" * 57
    for _ in range(3):
        flow = {"steps": {name: {"kind": "child", "workflow": flow}}}
    run = engine.start("atlas", "nested-review", flow, {})
    with pytest.raises(Conflict):
        engine.approve("atlas", run, "review", "wrong", "owner", True)
    path = f"{name}/{name}/{name}/review"
    assert len(path) == 192
    engine.approve("atlas", run, path, "accepted", "owner", True)
    assert engine.describe("atlas", run)["status"] == "succeeded"


def test_nested_scopes_resume_between_iterations_with_distinct_activity_keys(engine, database, queue):
    body = {"steps": {"inc": activity("add", input=ref("input.value"))}, "output": ref("steps.inc")}
    repeat = {"kind": "repeat", "times": 3, "body": body, "input": ref("input.start")}
    choose = {
        "kind": "if",
        "condition": {"$eq": [ref("input.mode"), "count"]},
        "then": {"steps": {"loop": repeat}, "output": ref("steps.loop")},
        "else": {"steps": {"wrong": activity("unexpected")}},
    }
    child = {"steps": {"choice": choose}, "output": ref("steps.choice")}
    flow = {"steps": {"nested": {"kind": "child", "workflow": child}}, "output": ref("steps.nested")}
    run = engine.start("atlas", "loop", flow, {"start": 10, "mode": "count"})
    keys = set()
    for i in range(3):
        fresh = Engine(database, queue=queue)
        lease = fresh.claim("next", ["add", "unexpected"])
        assert lease.name == "add" and lease.input == 10 + i and lease.attempt == 1
        keys.add(lease.key)
        fresh.complete(lease, lease.input + 1)
    assert len(keys) == 3
    assert engine.describe("atlas", run)["output"] == 13


@pytest.mark.parametrize("unknown_first", [False, True])
def test_failure_does_not_lose_a_parallel_receipt_or_unlock_a_join(engine, unknown_first):
    run = engine.start(
        "atlas",
        "fail",
        {
            "steps": {
                "send": activity("send"),
                "check": activity("test"),
                "join": activity("join", after=["send", "check"]),
            }
        },
    )
    send = engine.claim("w1", ["send"])
    check = engine.claim("w2", ["test"])
    if unknown_first:
        engine.fail(send, UnknownOutcome())
    engine.fail(check, RuntimeError())
    with pytest.raises(Conflict):
        engine.complete(send, "late")
    engine.reconcile("atlas", run, "send", "rcpt-1", "owner", {"confirmed": True})
    current = engine.describe("atlas", run)
    assert current["status"] == "failed" and "join" not in current["steps"]
    assert current["steps"]["send"]["output"] == {"confirmed": True}
    assert not engine.tick("w3", {"join": lambda *_: pytest.fail("unreachable")})


def test_unserializable_effect_result_and_withdrawn_authority_do_not_retry(engine):
    flow = {"steps": {"send": activity("send", attempts=3, backoff=0)}}
    rid = engine.start("atlas", "bad-output", flow)
    assert engine.tick("one", {"send": lambda *_: object()})
    assert engine.describe("atlas", rid)["status"] == "held"
    revoked = engine.start("atlas", "revoked", flow)
    lease = engine.claim("two", ["send"])
    engine.stop("atlas", revoked, "grant revoked", held=True)
    with pytest.raises(Conflict):
        engine.complete(lease, True)
    with pytest.raises(Conflict):
        engine.reconcile("atlas", revoked, "send", "key", "owner", True)
    assert engine.claim("three", ["send"]) is None


@pytest.mark.parametrize("held", [False, True])
def test_stop_during_unknown_outcome_cannot_be_undone_by_a_receipt(engine, held):
    flow = {"steps": {"send": activity("send"), "next": activity("next", after=["send"])}}
    rid = engine.start("atlas", "withdraw", flow)
    engine.fail(engine.claim("worker", ["send"]), UnknownOutcome())
    assert engine.describe("atlas", rid)["status"] == "held"
    engine.stop("atlas", rid, "grant withdrawn", held=held)
    if held:
        with pytest.raises(Conflict):
            engine.reconcile("atlas", rid, "send", "proof", "owner", True)
    else:
        engine.reconcile("atlas", rid, "send", "proof", "owner", True)
    current = engine.describe("atlas", rid)
    assert current["status"] == ("held" if held else "failed")
    assert "next" not in current["steps"]
    assert engine.claim("other", ["next"]) is None
