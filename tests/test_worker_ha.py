"""Distributed worker entry points, clock choice, and failover on private PostgreSQL."""

import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

import pytest
import test_workstreams as w
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from test_cloud import Preview
from test_durable_engine import activity, eventually

from durable import Conflict, Engine
from durable.worker import worker_dsn
from scripts import relay_worker
from server import __main__ as cli
from server.db import DB
from server.local import postgres


@pytest.fixture(scope="module")
def cluster(tmp_path_factory):
    with postgres(tmp_path_factory.mktemp("worker-ha")) as url:
        Engine(url).migrate()
        yield url


def test_stalled_claim_response_cannot_enter_handler(cluster):
    engine = Engine(cluster, queue=uuid4().hex, lease_seconds=0.3)
    rid = engine.start("team", "submit", {"steps": {"a": activity("a", attempts=2, backoff=0)}})
    lease = engine.claim("first", ["a"])
    second = eventually(lambda: engine.claim("second", ["a"]))
    engine.complete(second, "accepted")
    with pytest.raises(Conflict):
        with engine.maintain(lease):
            pytest.fail("stale handler started after a peer completed")
    assert engine.describe("team", rid)["output"] == {"a": "accepted"}


def test_busy_run_does_not_block_an_unrelated_host(cluster):
    engine = Engine(worker_dsn(cluster), queue=uuid4().hex)
    flow = {"steps": {"call": activity("call")}}
    first, second = [engine.start("team", key, flow) for key in ("first", "second")]
    hit, stop = Event(), Event()

    def record(ctx, value):
        assert ctx.lease.run_id == second
        stop.set()
        hit.set()
        return 7

    with DB(cluster).connect() as db, db.transaction():
        db.execute("SELECT 1 FROM dw_runs WHERE id=%s FOR UPDATE", (first,))
        worker = Thread(target=engine.serve, args=("peer", {"call": record}, stop))
        worker.start()
        try:
            assert hit.wait(2)
        finally:
            stop.set()
            worker.join(timeout=5)
    assert engine.describe("team", first)["steps"]["call"]["status"] == "ready"
    assert engine.describe("team", second)["output"] == {"call": 7}


def test_standalone_workers_resume_after_hard_exit(cluster, tmp_path):
    queue = uuid4().hex
    engine = Engine(cluster, queue=queue)
    (tmp_path / "tasks.py").write_text(
        """
import os
def read(ctx, value):
    def once():
        assert ctx.attempt == 1
        return value + 1
    result = ctx.checkpoint("read", value, once)
    if ctx.attempt == 1:
        os._exit(42)
    return result
ACTIVITIES = {"read.v1": read}
"""
    )
    rid = engine.start(
        "team", "request", {"steps": {"read": activity("read.v1", attempts=2, backoff=0)}}, 41
    )
    cmd = [
        sys.executable,
        "-m",
        "durable.worker",
        "--handlers",
        "tasks",
        "--queue",
        queue,
        "--lease-seconds",
        "1",
    ]
    env = {**os.environ, "PYTHONPATH": str(tmp_path), "DURABLE_DATABASE_URL": cluster}
    cwd = Path(__file__).resolve().parents[1]
    first = subprocess.run(cmd, env=env, cwd=cwd, timeout=10, capture_output=True, text=True)
    assert first.returncode == 42
    peer = subprocess.Popen(cmd, env=env, cwd=cwd, stderr=subprocess.PIPE, text=True)
    try:
        eventually(lambda: engine.describe("team", rid)["status"] == "succeeded", timeout=10)
    finally:
        if peer.poll() is None:
            peer.terminate()
        try:
            _, logs = peer.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            peer.kill()
            peer.wait()
            raise
    assert peer.returncode == 0 and cluster not in logs + first.stderr
    run = engine.describe("team", rid)
    assert run["output"] == {"read": 42}
    assert run["steps"]["read/read"]["worker"] != run["steps"]["read"]["worker"]


def test_task_controller_and_peer_use_one_database_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    for key in ("RELAY_OPERATORS_FILE", "RELAY_DATABASE_URL", "RELAY_CI_TEST_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sys, "argv", ["server", "--cloud", "--task-controller"])
    with postgres(tmp_path / "store") as url:
        monkeypatch.setenv("RELAY_CONTROLLER_DSN", url)
        params = conninfo_to_dict(worker_dsn(url))
        assert params["target_session_attrs"] == "read-write"
        assert "idle_in_transaction_session_timeout" in params["options"]
        db = DB(url)
        auth = {
            "owner": {"X-Relay-Profile": "atlas-owner"},
            "red": {"X-Relay-Profile": "atlas-operator"},
        }

        def serve(app, **opts):
            assert opts["host"] == "127.0.0.1"
            with TestClient(app) as client:
                q = Preview(client, auth, db, tmp_path)
                q.link()
                path, ref = w.approved(q)
                rid = w.post(q, path + "/run", ref)["versions"][-1]["run_id"]
                time.sleep(0.35)
                assert w.ledger(q, path)["stage"] == "queued"
                peer = relay_worker.scheduler(make_conninfo(url, options="-c timezone=Asia/Tokyo"))
                # A different client timezone must not stamp out-of-order events.
                with db.connect() as conn:
                    start = conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]
                assert peer.tick()
                v = w.ledger(q, path)
                assert v["stage"] == "tested"
                times = [datetime.fromisoformat(e["at"]) for e in v["events"]]
                assert all(t.utcoffset() == timedelta(0) for t in times)
                assert times == sorted(times) and times[-1] >= start.astimezone(timezone.utc)
                step = Engine(url, queue="relay.workstreams.v1").describe("atlas", rid)
                assert step["steps"]["evaluate"]["worker"].startswith(peer.workstreams.workflow.worker)

        monkeypatch.setattr(cli.uvicorn, "run", serve)
        cli.main()
        assert "RELAY_CONTROLLER_DSN" not in os.environ


def test_controller_mode_requires_deliberate_opt_in(monkeypatch):
    monkeypatch.delenv("RELAY_CONTROLLER_DSN", raising=False)
    monkeypatch.setattr(sys, "argv", ["server", "--cloud", "--task-controller"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
