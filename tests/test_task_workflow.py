"""Recover an approved Relay task using the PostgreSQL workflow scheduler."""

import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import test_order_loop as orders
import test_workstreams as w
from fastapi.testclient import TestClient
from test_cloud import Preview

from durable import Engine
from scripts import verify_workstream
from server import line_runtime
from server.app import application
from server.task_workflow import DECISION, QUEUE

directory = w.directory
cloud = w.cloud
line = w.line


class WorkerStopped(BaseException):
    """Emulate process loss, outside the handler's ordinary exception path."""


@contextmanager
def restarted(line):
    app = application(line.database.url, fleet=True, cloud=True, background=False, ci_folder=line.folder)
    with TestClient(app) as client:
        yield Preview(client, line.auth, line.database, line.folder)


def engine(q):
    return q.client.app.state.workstreams.workflow.engine


def expire(q, rid):
    changed = q.query(
        """UPDATE dw_steps SET due_at=clock_timestamp()-interval '1 second'
           WHERE run_id=%s AND path='evaluate' AND status='running'""",
        rid,
    )
    assert changed == 1


def budget(q, rid):
    return q.query(
        "SELECT operation_id,effect_key,status FROM reservations WHERE run_id=%s ORDER BY effect_key",
        rid,
    )


@pytest.fixture
def interrupted(line, monkeypatch):
    path, ref = w.approved(line)
    rid = w.post(line, path + "/run", ref, expect=(202,))["versions"][-1]["run_id"]
    original = Engine.checkpoint
    performed = []

    def checkpoint(self, lease, name, inputs, perform):
        def run():
            if name == "B2" and lease.attempt == 1:
                raise WorkerStopped
            performed.append(name)
            return perform()

        return original(self, lease, name, inputs, run)

    monkeypatch.setattr(Engine, "checkpoint", checkpoint)
    with pytest.raises(WorkerStopped):
        line.tick()
    before = engine(line).describe("atlas", rid)
    assert before["queue"] == QUEUE
    assert before["status"] == w.ledger(line, path)["stage"] == "running"
    assert before["steps"]["evaluate"]["attempt"] == 1
    assert sorted(performed) == ["A1", "B1"]
    for name in performed:
        step = before["steps"][f"evaluate/{name}"]
        assert step["status"] == "succeeded"
        assert step["input"]["source_sha256"] == step["output"]["sha256"]
    assert before["steps"]["evaluate/B2"]["status"] == "waiting"
    assert [row["status"] for row in budget(line, rid)] == ["held"] * 3
    return path, ref, rid, performed


def test_expired_task_recovers_only_unfinished_work_and_waits_for_selection(line, interrupted):
    path, ref, rid, performed = interrupted
    reservations = budget(line, rid)
    old = engine(line).describe("atlas", rid)["steps"]
    expire(line, rid)
    with restarted(line) as q:
        assert q.tick()
        v = w.ledger(q, path)
        assert v["stage"] == "tested" and v["run_id"] == rid
        assert v["spent"] == v["budget"] == 3
        assert budget(q, rid) == [row | {"status": "spent"} for row in reservations]
        assert sorted(performed) == ["A1", "B1", "B2"]
        run = engine(q).describe("atlas", rid)
        steps = run["steps"]
        assert steps["evaluate"]["worker"] != old["evaluate"]["worker"]
        assert steps["evaluate"]["attempt"] == 2
        assert steps["evaluate/B2"]["output"]["passed"] is True
        for name in ("evaluate/A1", "evaluate/B1"):
            assert steps[name] == old[name]
        reused = [e["path"] for e in engine(q).history("atlas", rid) if e["kind"] == "reused"]
        assert sorted(reused) == ["evaluate/A1", "evaluate/B1"]
        assert run["status"] == "running" and steps[DECISION]["status"] == "waiting"
        assert not q.tick()
        w.get(q, path + "/draft?version=1", expect=409)

    # The manual decision also survives a controller restart.
    with restarted(line) as q:
        choice = ref | {"branch": "B", "sha256": steps["evaluate/B2"]["output"]["sha256"]}
        w.post(q, path + "/select", choice, role="red", expect=(403,))
        assert engine(q).describe("atlas", rid)["steps"][DECISION]["status"] == "waiting"
        w.post(q, path + "/select", choice)
        assert engine(q).describe("atlas", rid)["status"] == "succeeded"
        files, record = verify_workstream.decode_record(w.get(q, path + "/draft?version=1").content)
        verify_workstream.verify_record(files, record)


def test_another_controller_cannot_steal_unexpired_lease(line, interrupted):
    path, _, rid, performed = interrupted
    before = engine(line).describe("atlas", rid)
    with restarted(line) as q:
        assert not q.tick(2)
        assert engine(q).describe("atlas", rid) == before
        assert w.ledger(q, path)["stage"] == "running"
        assert sorted(performed) == ["A1", "B1"]
        expire(q, rid)
        assert q.tick(2)
        assert w.ledger(q, path)["stage"] == "tested"
        assert sorted(performed) == ["A1", "B1", "B2"]


def test_takeover_can_extend_a_partial_reservation_prefix(line, monkeypatch):
    path, ref = w.approved(line)
    rid = w.post(line, path + "/run", ref, expect=(202,))["versions"][-1]["run_id"]

    def crash_before_repair(*args):
        raise WorkerStopped

    with monkeypatch.context() as patch:
        patch.setattr(line_runtime, "_repair_eligible", crash_before_repair)
        with pytest.raises(WorkerStopped):
            line.tick()
    prefix = budget(line, rid)
    assert [r["effect_key"] for r in prefix] == ["evaluate:A:1", "evaluate:B:1"]
    assert "evaluate/B2" not in engine(line).describe("atlas", rid)["steps"]
    expire(line, rid)
    with restarted(line) as q:
        assert q.tick()
        assert w.ledger(q, path)["stage"] == "tested"
        a, b, repair = budget(q, rid)
        assert [a, b] == [row | {"status": "spent"} for row in prefix]
        assert repair["effect_key"] == "evaluate:B:2" and repair["status"] == "spent"


def test_expired_task_cannot_resume_on_replaced_grant(line, interrupted):
    path, ref, rid, performed = interrupted
    reservations = budget(line, rid)
    line.configure(action="disconnect", pool_id="cluster", generation=1)
    line.configure(action="reconnect", pool_id="cluster", generation=2)
    expire(line, rid)
    with restarted(line) as q:
        q.tick()
        assert not q.tick()
        assert engine(q).describe("atlas", rid)["status"] == "held"
        assert w.ledger(q, path)["stage"] == "held"
        assert sorted(performed) == ["A1", "B1"]
        assert budget(q, rid) == reservations
        w.post(q, path + "/run", ref, expect=(409,))
        w.get(q, path + "/draft?version=1", expect=409)


def test_fleet_process_exit_before_settlement_recovers_slot_and_all_checks(line):
    path, ref = w.approved(line)
    rid = w.post(line, path + "/run", ref, expect=(202,))["versions"][-1]["run_id"]
    # The local fork driver has closed. Exit before the transaction that
    # settles the three reservations, without running Fleet's finally block.
    program = """
import os, sys
from pathlib import Path
from fastapi.testclient import TestClient
from server.app import application

def exit_before_settlement(*args):
    assert args[-2] is None, args[-2]
    os._exit(42)

app = application(sys.stdin.read(), fleet=True, cloud=True,
                  background=False, ci_folder=Path(sys.argv[1]))
with TestClient(app):
    app.state.workstreams.workflow.engine.lease_seconds = 1
    app.state.workstreams._finalize = exit_before_settlement
    app.state.fleet.tick(1)
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(line.folder)],
        cwd=Path(__file__).resolve().parents[1],
        input=line.database.url,
        text=True,
        timeout=30,
    )
    assert result.returncode == 42
    slot = "SELECT slot FROM fleet_jobs WHERE run_id=%s"
    assert line.query(slot, rid) == [{"slot": 1}]
    reservations = budget(line, rid)
    assert [row["status"] for row in reservations] == ["held"] * 3
    before = engine(line).describe("atlas", rid)["steps"]
    checkpoints = {"evaluate/A1", "evaluate/B1", "evaluate/B2"}
    assert all(before[p]["status"] == "succeeded" for p in checkpoints)

    # Poll normally. No database updates or simulated clock jumps.
    deadline = time.monotonic() + 10
    while not line.tick(1):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert line.query(slot, rid) == [{"slot": None}]
    assert w.ledger(line, path)["stage"] == "tested"
    after = engine(line).describe("atlas", rid)["steps"]
    assert after["evaluate"]["attempt"] == 2
    assert all(before[p] == after[p] for p in checkpoints)
    events = engine(line).history("atlas", rid)
    assert {e["path"] for e in events if e["kind"] == "reused"} == checkpoints
    assert budget(line, rid) == [row | {"status": "spent"} for row in reservations]


def test_abandoned_local_delivery_budget_is_bounded(line, interrupted, monkeypatch):
    path, _, rid, performed = interrupted
    reservations = budget(line, rid)

    def stop(*args):
        raise WorkerStopped

    monkeypatch.setattr(line_runtime, "execute", stop)
    for attempt in (2, 3):
        expire(line, rid)
        with pytest.raises(WorkerStopped):
            line.tick()
        assert engine(line).describe("atlas", rid)["steps"]["evaluate"]["attempt"] == attempt
    expire(line, rid)
    assert line.tick()
    assert not line.tick()
    assert w.ledger(line, path)["stage"] == "held"
    assert engine(line).describe("atlas", rid)["status"] == "held"
    assert budget(line, rid) == reservations
    assert sorted(performed) == ["A1", "B1"]


def test_external_intent_never_redispatches_on_worker_loss(line, monkeypatch):
    class LostReply(orders.FakeGate):
        def _call(self, prompt):
            assert w.ledger(line, self.path)["events"][-1]["kind"] == "agent_intent"
            self.calls.append(prompt)
            raise WorkerStopped

    gate = LostReply([], line)
    monkeypatch.setattr(line.client.app.state.workstreams, "order_gate", gate)
    stream = w.post(line, "", orders.BODY)
    gate.path = "/" + stream["id"]
    ref = w.binding(stream)
    w.post(line, gate.path + "/approve", ref)
    gate.arm(stream["id"], ref["digest"])
    rid = w.post(line, gate.path + "/run", ref, expect=(202,))["versions"][-1]["run_id"]
    with pytest.raises(WorkerStopped):
        line.tick()
    reservations = budget(line, rid)
    assert [row["status"] for row in reservations] == ["held"]
    expire(line, rid)
    assert line.tick()
    with restarted(line) as q:
        assert not q.tick()
        run = engine(q).describe("atlas", rid)
        assert run["status"] == w.ledger(q, gate.path)["stage"] == "held"
        assert run["steps"]["evaluate"]["attempt"] == len(gate.calls) == 1
        assert budget(q, rid) == reservations
