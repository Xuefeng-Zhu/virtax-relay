"""Exercise Point dispatch and crash recovery without importing a Virtax SDK."""

from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest

from durable import Conflict, Engine, PointActivity, graph
from server.local import postgres

POINT = {
    "kind": "activity",
    "name": "compute",
    "attempts": 2,
    "backoff": 0,
    "checkpoint": "virtax-point",
}
FLOW = {"steps": {"job": POINT}, "output": {"$ref": "steps.job"}}


@pytest.fixture(scope="module")
def url(tmp_path_factory):
    with postgres(tmp_path_factory.mktemp("points")) as url:
        Engine(url).migrate()
        yield url


@pytest.fixture
def engine(url):
    return Engine(url, queue=uuid4().hex)


def prepare(ctx):
    return {
        "ready": True,
        "tenant": ctx.lease.tenant,
        "workflow_id": ctx.lease.run_id,
        "path": ctx.lease.path,
        "point_id": "shared",
        "machine_id": "vm-b",
        "disk_id": "disk-b",
        "worker_id": "b",
        "branch_id": "branch",
        "generation": 1,
        "state": {"marker": "in-memory", "sha256": "a" * 64, "progress": 2},
    }


def restore(ctx, point):
    return {
        "machine_id": "vm-a",
        "disk_id": "disk-a",
        "worker_id": "a",
        "branch_id": point["branch_id"],
        "generation": point["generation"] + 1,
        "state": point["state"].copy(),
    }


class LostWorker(BaseException):
    """Leave the lease running, as a crash would, without reporting an error."""


def crash(engine, rid, handler, worker="b"):
    with pytest.raises(LostWorker):
        engine.tick(worker, {"compute": handler})
    # Advance just this lease past its deadline without a wall-clock sleep.
    with psycopg.connect(engine.database) as db:
        changed = db.execute(
            """UPDATE dw_steps SET due_at=clock_timestamp()
               WHERE run_id=%s AND path='job' AND worker=%s AND status='running'""",
            (rid, worker),
        )
        assert changed.rowcount == 1


@pytest.mark.parametrize(
    "node",
    [
        {**POINT, "attempts": 1},
        {**POINT, "attempts": 3},
        {**POINT, "checkpoint": "unknown"},
        {"kind": "signal", "name": "compute", "checkpoint": "virtax-point"},
    ],
)
def test_invalid_point_policy(node):
    with pytest.raises(ValueError):
        graph.validate({"steps": {"job": node}})


def test_dispatch_requires_matching_registration_even_with_the_same_name(engine):
    point = engine.start("atlas", "point", FLOW)
    plain = engine.start("atlas", "plain", {"steps": {"job": {"kind": "activity", "name": "compute"}}})
    assert engine.claim("plain", ["compute"], run_id=point) is None
    handler = PointActivity(Mock(side_effect=prepare), Mock(), Mock(return_value="original"))
    assert engine.tick("point", {"compute": handler})
    assert not engine.tick("point", {"compute": handler})
    assert engine.describe("atlas", plain)["steps"]["job"]["attempt"] == 0
    assert engine.tick("plain", {"compute": lambda ctx, value: "ordinary"})
    assert engine.describe("atlas", plain)["output"] == {"job": "ordinary"}
    assert engine.describe("atlas", point)["output"] == "original"
    handler.prepare.assert_called_once()
    handler.restore.assert_not_called()
    _, _, receipt, guest = handler.resume.call_args.args
    assert guest == receipt


def test_takeover_reuses_committed_point_and_fences_stale_owner(engine):
    rid = engine.start("atlas", "takeover", FLOW, {"job": 7})
    first = PointActivity(Mock(side_effect=prepare), Mock(), Mock(side_effect=LostWorker))
    crash(engine, rid, first)
    old, _, receipt, _ = first.resume.call_args.args
    # A plain worker can notice a timeout but cannot cold-start this delivery.
    plain = Mock()
    engine.tick("plain", {"compute": plain})
    plain.assert_not_called()
    standby = Engine(engine.database, queue=engine.queue)
    standby.migrate()
    second = PointActivity(Mock(), Mock(side_effect=restore), Mock(return_value="done"))
    assert standby.tick("a", {"compute": second})
    second.prepare.assert_not_called()
    current, inputs, point, guest = second.resume.call_args.args
    second.restore.assert_called_once_with(current, receipt)
    assert current.key == old.key and current.attempt == 2
    assert inputs == {"job": 7} and point == receipt and guest == restore(current, receipt)
    with pytest.raises(Conflict):
        old.heartbeat()
    with pytest.raises(Conflict):
        engine.complete(old.lease, "stale")
    run = engine.describe("atlas", rid)
    assert run["status"] == "succeeded" and run["output"] == "done"
    assert run["steps"]["job"]["checkpoint_mode"] == "virtax-point"
    assert run["steps"]["job/@virtax-point"]["worker"] == "b"
    assert run["steps"]["job/@virtax-restore"]["worker"] == "a"
    assert [e["path"] for e in engine.history("atlas", rid) if e["kind"] == "reused"] == [
        "job/@virtax-point"
    ]


@pytest.mark.parametrize("phase", ["prepare", "restore"])
def test_crash_during_native_operation_holds_without_repeating_it(engine, phase):
    rid = engine.start("atlas", phase, FLOW)
    handler = PointActivity(
        Mock(side_effect=LostWorker if phase == "prepare" else prepare),
        Mock(side_effect=LostWorker),
        Mock(side_effect=LostWorker),
    )
    crash(engine, rid, handler)
    if phase == "restore":
        crash(engine, rid, handler, worker="a")
    assert engine.tick("replacement", {"compute": handler})
    assert not engine.tick("another", {"compute": handler})
    assert engine.describe("atlas", rid)["status"] == "held"
    handler.prepare.assert_called_once()
    assert handler.restore.call_count == handler.resume.call_count == (1 if phase == "restore" else 0)


@pytest.mark.parametrize("phase", ["prepare", "resume", "restore"])
def test_provider_failure_is_held_even_if_retries_remain(engine, phase):
    rid = engine.start("atlas", phase, FLOW)
    if phase == "restore":
        crash(engine, rid, PointActivity(prepare, restore, Mock(side_effect=LostWorker)))
    handler = PointActivity(Mock(side_effect=prepare), Mock(side_effect=restore), Mock())
    operation = getattr(handler, phase)
    operation.side_effect = TimeoutError("RPC outcome unknown")
    assert engine.tick("a" if phase == "restore" else "b", {"compute": handler})
    assert not engine.tick("replacement", {"compute": handler})
    operation.assert_called_once()
    run = engine.describe("atlas", rid)
    assert run["status"] == "held" and run["steps"]["job"]["reconcilable"]
    assert run["error"] == "UnknownOutcome"


@pytest.mark.parametrize("field", ["ready", "tenant", "workflow_id", "path", "point_id"])
def test_unverified_or_foreign_point_cannot_be_committed(engine, field):
    rid = engine.start("atlas", "foreign", FLOW)
    invalid = {"ready": False, "point_id": ""}.get(field, "foreign")
    handler = PointActivity(lambda ctx: {**prepare(ctx), field: invalid}, Mock(), Mock())
    assert engine.tick("b", {"compute": handler})
    run = engine.describe("atlas", rid)
    assert run["status"] == "held" and run["steps"]["job/@virtax-point"]["output"] is None
    handler.resume.assert_not_called()


@pytest.mark.parametrize(
    "field",
    ["machine_id", "worker_id", "disk_id", "branch_id", "generation", "marker", "sha256", "progress"],
)
def test_wrong_placement_or_state_does_not_continue(engine, field):
    rid = engine.start("atlas", "mismatch", FLOW)
    crash(engine, rid, PointActivity(prepare, restore, Mock(side_effect=LostWorker)))

    def mismatch(ctx, point):
        target = restore(ctx, point)
        if field == "progress":
            target["state"][field] = 2.0  # Equal in Python, distinct JSON encodings.
        elif field in target["state"]:
            point["state"][field] = target["state"][field] = "different"
        elif field == "branch_id":
            target[field] = "foreign"
        else:
            target[field] = point[field]
        return target

    handler = PointActivity(Mock(), mismatch, Mock())
    assert engine.tick("a", {"compute": handler})
    assert engine.describe("atlas", rid)["status"] == "held"
    handler.resume.assert_not_called()


def test_user_checkpoint_cannot_shadow_point_receipts(engine):
    engine.start("atlas", "plain", {"steps": {"job": {"kind": "activity", "name": "compute"}}})
    lease = engine.claim("plain", ["compute"])
    for name in ("@virtax-point", "@virtax-restore"):
        with pytest.raises(ValueError):
            engine.checkpoint(lease, name, {}, lambda: pytest.fail("reserved receipt was replaced"))
