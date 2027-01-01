"""Contention and takeover against the real PostgreSQL task ledger."""

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import psycopg
import pytest
import test_order_loop as orders
import test_workstreams as w
from psycopg.conninfo import make_conninfo
from test_task_workflow import WorkerStopped, budget, expire

from durable import Conflict
from scripts import relay_worker

directory = w.directory
cloud = w.cloud
line = w.line


def submit(line):
    path, ref = w.approved(line)
    rid = w.post(line, path + "/run", ref, expect=(202,))["versions"][-1]["run_id"]
    return path, rid


def placement(line, rid):
    [row] = line.query("SELECT slot,turn,placed_node,status FROM fleet_jobs WHERE run_id=%s", rid)
    return row


def test_dead_worker_cannot_release_successor_or_reclaim_its_slot(line, monkeypatch):
    path, rid = submit(line)
    old = line.scheduler.workstreams
    peer = relay_worker.scheduler(line.database.url)
    leases = []
    entered, replaced, late, finish = (Event() for _ in range(4))

    def suspend(service, ready, resume):
        original = service.advance

        def paused(run_id, lease):
            leases.append(lease)
            ready.set()
            assert resume.wait(12)
            original(run_id, lease)

        monkeypatch.setattr(service, "advance", paused)

    suspend(old, entered, late)
    suspend(peer.workstreams, replaced, finish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(line.tick)
        try:
            assert entered.wait(10)
            initial = placement(line, rid)
            assert initial["slot"] == 1 and initial["placed_node"]
            assert line.query("SELECT pg_try_advisory_xact_lock(204186,1) AS free") == [{"free": True}]
            # No connection or session lock has to close before a peer can
            # inspect this slot. The active lease itself protects placement.
            line.scheduler.migrate()
            assert not peer.tick(1)
            assert placement(line, rid) == initial
            expire(line, rid)
            second = pool.submit(peer.tick)
            assert replaced.wait(10)
            current = placement(line, rid)
            assert current["slot"] == 1 and current["turn"] > initial["turn"]
            assert [lease.attempt for lease in leases] == [1, 2]
            assert leases[0].worker != leases[1].worker and leases[0].key == leases[1].key
            late.set()
            with pytest.raises(Conflict, match="lease expired or superseded"):
                first.result(timeout=10)
            with pytest.raises(Conflict):
                old.workflow.engine.complete(leases[0], {"stage": "tested"})
            assert placement(line, rid) == current
            assert not budget(line, rid)
        finally:
            late.set()
            finish.set()
        assert second.result(timeout=10)
    assert w.ledger(line, path)["stage"] == "tested"
    assert placement(line, rid)["slot"] is None
    assert [item["status"] for item in budget(line, rid)] == ["spent"] * 3
    assert len(line.query("SELECT 1 FROM fleet_events WHERE run_id=%s AND kind='release'", rid)) == 1


def test_other_slot_can_take_over_dead_host_with_only_one_node(line, monkeypatch):
    path, rid = submit(line)

    def lost(*args):
        raise WorkerStopped

    monkeypatch.setattr(line.scheduler.workstreams, "advance", lost)
    with pytest.raises(WorkerStopped):
        line.tick(2)
    peer = relay_worker.scheduler(line.database.url)
    assert not peer.tick(1)
    assert placement(line, rid)["slot"] == 2
    expire(line, rid)
    assert peer.tick(1)
    assert w.ledger(line, path)["stage"] == "tested"
    assert placement(line, rid)["slot"] is None
    run = peer.workstreams.workflow.engine.describe("atlas", rid)
    assert run["steps"]["evaluate"]["worker"] == peer.workstreams.workflow.worker + ".1"
    assert run["steps"]["evaluate"]["attempt"] == 2


def test_headless_worker_skips_providers_and_live_intents(line, monkeypatch):
    gate = orders.FakeGate([], line)
    monkeypatch.setattr(line.scheduler.workstreams, "order_gate", gate)
    vendor = line.new()
    stream = w.post(line, "", orders.BODY)
    gate.path = "/" + stream["id"]
    ref = w.binding(stream)
    w.post(line, gate.path + "/approve", ref)
    gate.arm(stream["id"], ref["digest"])
    live = w.post(line, gate.path + "/run", ref, expect=(202,))["versions"][-1]["run_id"]
    peer = relay_worker.scheduler(line.database.url)
    with pytest.raises(RuntimeError):
        peer.migrate()
    with pytest.raises(ValueError):
        relay_worker.scheduler(line.database.url, slot=4)
    assert not peer.tick()
    path, rid = submit(line)
    assert peer.tick()
    assert not peer.tick()
    assert w.ledger(line, path)["stage"] == "tested"
    assert placement(line, rid)["status"] == "completed"
    for other in (vendor, live):
        assert placement(line, other)["status"] == "queued"
        assert not budget(line, other)
    assert not gate.consumed and not gate.calls


def test_cli_process_serves_controller_without_migrating_or_exposing_dsn(line):
    path, rid = submit(line)
    dsn = make_conninfo(line.database.url, application_name="headless-smoke")
    peer = relay_worker.scheduler(dsn)
    with peer.database.connect() as db:
        assert db.execute("SHOW application_name").fetchone()["application_name"] == "headless-smoke"
        assert (
            db.execute("SHOW idle_in_transaction_session_timeout").fetchone()[
                "idle_in_transaction_session_timeout"
            ]
            != "0"
        )
    process = subprocess.Popen(
        [sys.executable, "-m", "scripts.relay_worker", "--slot", "1"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "RELAY_WORKER_DSN": dsn},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20
        while process.poll() is None and placement(line, rid)["status"] != "completed":
            assert time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            log, _ = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
    assert process.returncode == 0 and dsn not in log
    run = peer.workstreams.workflow.engine.describe("atlas", rid)
    assert "Ready " + run["steps"]["evaluate"]["worker"] in log
    assert w.ledger(line, path)["stage"] == "tested"


@pytest.mark.parametrize("interrupt", ["checkpoint", "settlement"])
def test_transient_database_error_keeps_local_work_recoverable(line, monkeypatch, interrupt):
    path, rid = submit(line)
    first = relay_worker.scheduler(line.database.url)
    engine = first.workstreams.workflow.engine
    original = engine.checkpoint

    def fail(*args, **kwargs):
        raise psycopg.OperationalError("interrupted local write")

    def checkpoint(lease, name, inputs, perform):
        if name == "B2":
            fail()
        return original(lease, name, inputs, perform)

    if interrupt == "checkpoint":
        monkeypatch.setattr(engine, "checkpoint", checkpoint)
    else:
        monkeypatch.setattr(engine, "complete", fail)
    with pytest.raises(psycopg.OperationalError):
        first.tick()
    assert w.ledger(line, path)["stage"] == "running"
    before = budget(line, rid)
    assert [row["status"] for row in before] == ["held"] * 3
    expire(line, rid)
    assert relay_worker.scheduler(line.database.url).tick()
    assert w.ledger(line, path)["stage"] == "tested"
    assert budget(line, rid) == [row | {"status": "spent"} for row in before]
    reused = {e["path"] for e in engine.history("atlas", rid) if e["kind"] == "reused"}
    expected = {"evaluate/A1", "evaluate/B1"}
    if interrupt == "settlement":
        expected.add("evaluate/B2")
    assert reused == expected


def test_transient_database_error_after_external_intent_stays_held(line, monkeypatch):
    class Uncertain(orders.FakeGate):
        def _call(self, prompt):
            self.calls.append(prompt)
            raise psycopg.OperationalError("lost acknowledgement")

    gate = Uncertain([], line)
    monkeypatch.setattr(line.scheduler.workstreams, "order_gate", gate)
    stream = w.post(line, "", orders.BODY)
    gate.path = "/" + stream["id"]
    ref = w.binding(stream)
    w.post(line, gate.path + "/approve", ref)
    gate.arm(stream["id"], ref["digest"])
    rid = w.post(line, gate.path + "/run", ref, expect=(202,))["versions"][-1]["run_id"]
    assert line.tick()
    assert w.ledger(line, gate.path)["stage"] == "held"
    assert [row["status"] for row in budget(line, rid)] == ["held"]
    assert not relay_worker.scheduler(line.database.url).tick()
    assert not line.tick()
    assert len(gate.calls) == 1


def test_postgres_releases_an_abandoned_placement_transaction_for_a_polling_peer(line):
    path, rid = submit(line)
    first = relay_worker.scheduler(line.database.url)
    stop = Event()
    db = first.database.connect()
    try:
        # Leave the client open with an uncommitted placement. The database
        # must roll it back even if no TCP disconnect ever arrives.
        db.execute("BEGIN")
        db.execute("SELECT pg_advisory_xact_lock(204185)")
        db.execute("UPDATE fleet_jobs SET slot=1 WHERE run_id=%s", (rid,))
        with ThreadPoolExecutor(max_workers=1) as pool:
            peer = pool.submit(relay_worker.serve, line.database.url, 1, stop)
            try:
                deadline = time.monotonic() + 18
                while not peer.done() and placement(line, rid)["status"] != "completed":
                    assert time.monotonic() < deadline
                    time.sleep(0.1)
            finally:
                stop.set()
            peer.result(timeout=5)
        assert w.ledger(line, path)["stage"] == "tested"
        assert placement(line, rid)["slot"] is None
        assert [row["status"] for row in budget(line, rid)] == ["spent"] * 3
    finally:
        db.close()
