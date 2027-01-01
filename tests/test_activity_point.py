"""Private PostgreSQL, local SDK double, no cluster or cloud credentials."""

from unittest.mock import Mock

import pytest
from test_pair_pool import Adapter

from durable import Conflict as StaleLease
from durable import Engine, UnknownOutcome
from server.activity_point import ActivityPoint
from server.controller import Conflict
from server.db import DB
from server.local import postgres
from server.pair_pool import SOURCE, TARGET


@pytest.fixture
def pool(tmp_path):
    with postgres(tmp_path / "pg") as url:
        db = DB(url)
        engine = Engine(db)
        engine.migrate()
        adapter = Adapter(db)
        bridge = ActivityPoint(db, adapter)
        yield db, engine, bridge, adapter


def start(engine):
    step = dict(kind="activity", name="edit", attempts=2, backoff=0, checkpoint="virtax-point")
    return engine.start("atlas", "request", {"steps": {"edit": step}})


@pytest.fixture
def lab(pool):
    db, engine, bridge, adapter = pool
    start(engine)

    def claim(worker):
        with db.connect() as conn, conn.transaction():
            lease, _ = engine._dispatch(conn, worker, [], points=["edit"])
            return lease

    first = claim("host-a")
    with engine.maintain(first) as ctx:
        checkpoint = engine._checkpoint(
            first,
            "@virtax-point",
            {"activity": "edit", "input": first.input},
            lambda: bridge.prepare(ctx),
        )
    engine.fail(first, RuntimeError("worker lost"))
    second = claim("host-b")
    with engine.maintain(second) as next_ctx:
        yield db, bridge, adapter, ctx, next_ctx, checkpoint


def test_healthy_source_finishes_in_place(pool):
    _, engine, bridge, adapter = pool
    rid = start(engine)
    assert engine.tick("host-a", {"edit": bridge.handler()})
    run = engine.describe("atlas", rid)
    assert run["status"] == "succeeded"
    checkpoint = run["steps"]["edit/@virtax-point"]["output"]
    final = run["steps"]["edit"]["output"]
    assert final["generation"] == 1
    assert final["machine_id"] == checkpoint["machine_id"]
    assert final["state"]["marker"] == checkpoint["state"]["marker"]
    assert final["state"]["progress"] == 3 and final["state"]["passed"] == 8
    assert "restore" not in adapter.calls
    assert not any(bridge.cleanup(checkpoint).values())
    assert adapter.calls.count("destroy") == 2


def test_plain_activity_cannot_opt_in_from_handler(pool):
    _, engine, bridge, adapter = pool
    engine.start("atlas", "plain", {"steps": {"edit": dict(kind="activity", name="edit")}})
    with engine.maintain(engine.claim("host-a", ["edit"])) as ctx:
        with pytest.raises(Conflict, match="Inactive"):
            bridge.prepare(ctx)
    assert not adapter.calls


def test_expired_lease_without_confirmed_host_loss_cannot_restore(lab, monkeypatch):
    _, bridge, adapter, _, ctx, checkpoint = lab
    clock = Mock()
    clock.monotonic.side_effect = [0, 126]
    monkeypatch.setattr("server.activity_point.time", clock)
    with pytest.raises(UnknownOutcome, match="Source loss"):
        bridge.handler().restore(ctx, checkpoint)
    assert "restore" not in adapter.calls


def test_continue_on_another_machine_once(lab):
    db, bridge, adapter, old, ctx, checkpoint = lab
    assert checkpoint["ready"] and checkpoint["worker_id"] == SOURCE
    state = checkpoint["state"]
    assert (state["strategy"], state["progress"], state["passed"], state["total"]) == ("quick", 2, 6, 8)
    with pytest.raises(Conflict, match="confirmed source loss"):
        bridge.restore(ctx, checkpoint)
    adapter.failed = True
    with pytest.raises(StaleLease):
        bridge.restore(old, checkpoint)
    with pytest.raises(Conflict, match="receipt"):
        bridge.restore(ctx, dict(checkpoint, point_id="foreign"))
    bridge = ActivityPoint(db, adapter)
    restored = bridge.restore(ctx, checkpoint)
    assert restored["worker_id"] == TARGET and restored["generation"] == 2
    assert restored["state"] == state
    assert all(restored[k] != checkpoint[k] for k in ("machine_id", "disk_id"))
    assert bridge.restore(ctx, checkpoint) == restored
    with pytest.raises(Conflict, match="receipt"):
        bridge.finish(ctx, checkpoint, dict(restored, machine_id=checkpoint["machine_id"]))
    final = bridge.finish(ctx, checkpoint, restored)
    assert final["state"]["marker"] == state["marker"]
    assert final["state"]["sha256"] != state["sha256"]
    assert final["state"]["progress"] == 3
    assert final["state"]["passed"] == final["state"]["total"] == 8
    assert bridge.finish(ctx, checkpoint, restored) == final
    assert adapter.calls == ["start", "mutate", "inspect", "checkpoint", "restore", "mutate"]
    ctx.engine.complete(ctx.lease, final)
    with pytest.raises(Conflict, match="rejoin"):
        bridge.cleanup(checkpoint)
    adapter.failed = False
    with pytest.raises(Conflict, match="receipt"):
        bridge.cleanup(dict(checkpoint, point_id="foreign"))
    assert not any(bridge.cleanup(checkpoint).values())
    assert not any(bridge.cleanup(checkpoint).values())
    assert adapter.calls.count("destroy") == 3
    with db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM resources WHERE NOT destroyed").fetchone()
        assert not conn.execute("SELECT 1 FROM reservations").fetchone()


def test_refuse_policy_and_lineage_changes(lab):
    db, bridge, adapter, _, ctx, checkpoint = lab
    adapter.failed = True
    with db.connect() as conn:
        conn.execute("UPDATE branches SET generation=3")
        with pytest.raises(Conflict, match="Stale Activity"):
            bridge.restore(ctx, checkpoint)
        conn.execute(
            "INSERT INTO policies(run_id,version,allowed) VALUES (%s,3,true)", (checkpoint["run_id"],)
        )
        with pytest.raises(Conflict, match="policy"):
            bridge.restore(ctx, checkpoint)
    assert "restore" not in adapter.calls


def test_damaged_guest_is_held_without_continuation(lab, monkeypatch):
    _, bridge, adapter, _, ctx, checkpoint = lab
    adapter.failed = True
    delegate = adapter.apply

    def altered(kind, *args, **kwargs):
        result = delegate(kind, *args, **kwargs)
        if kind == "restore":
            result["state"]["marker"] = "unexpected"
        return result

    monkeypatch.setattr(adapter, "apply", altered)
    with pytest.raises(UnknownOutcome, match="requires review"):
        bridge.restore(ctx, checkpoint)
    assert adapter.calls[-1] == "restore"
    assert adapter.calls.count("mutate") == 1
    adapter.failed = False
    with pytest.raises(Conflict, match="still active"):
        bridge.cleanup(checkpoint)
    ctx.engine.fail(ctx.lease, UnknownOutcome())
    assert not any(bridge.cleanup(checkpoint).values())
    assert adapter.calls.count("destroy") == 3
