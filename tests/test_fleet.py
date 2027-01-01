"""Exercise the queue and authorization through HTTP with controlled dispatch barriers."""

import hashlib
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from server import jobs, receiver
from server.app import application
from server.db import DB
from server.local import postgres
from server.provider import ReviewRequired

SPEC = dict(title="Cap parking fees", task="fee", model="recorded", budget=1, deadline_seconds=120)


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    with postgres(tmp_path_factory.mktemp("fleet")) as url:
        yield DB(url)


@pytest.fixture
def lab(database, tmp_path, monkeypatch):
    folder = tmp_path / "receiver"
    path = tmp_path / "operators.json"
    path.touch(mode=0o600)
    users = {}
    credentials = {}
    for name in ["red", "blue", "green", "amber", "agent", "read"]:
        token = secrets.token_urlsafe()
        credentials[name] = {"Authorization": "Bearer " + token}
        role = name if name in ("read", "agent") else "operator"
        users[name] = dict(
            tenant=name if role == "operator" else "red",
            role=role,
            token_sha256=hashlib.sha256(token.encode()).hexdigest(),
        )
    path.write_text(json.dumps(users))
    monkeypatch.setenv("RELAY_OPERATORS_FILE", str(path))
    app = application(database.url, fleet=True, ci_folder=folder, background=False)
    with receiver.running(folder, database.url), TestClient(app) as client:
        with database.connect() as db:
            db.execute("TRUNCATE runs,fake_objects,fake_calls CASCADE")
        yield Queue(client, credentials, database, folder)


class Queue:
    def __init__(self, client, auth, database, folder):
        self.client, self.auth, self.database, self.folder = client, auth, database, folder
        self.scheduler = client.app.state.fleet
        self.tick = self.scheduler.tick

    def post(self, body, path="/api/jobs", account="red", expected=202, key=None):
        response = self.client.post(
            path, json=body, headers={**self.auth[account], "Idempotency-Key": key or uuid4().hex}
        )
        assert response.status_code == expected, response.text
        return response.json().get("id")

    def new(self, account="red", expected=202, key=None, **changes):
        return self.post(SPEC | changes, account=account, expected=expected, key=key)

    def action(self, rid, action, account="red", expected=202, key=None, **fields):
        return self.post(
            dict(action=action, **fields), "/api/jobs/" + rid + "/actions", account, expected, key
        )

    def get(self, rid="", account="red", expected=200):
        response = self.client.get("/api/jobs" + ("/" + rid if rid else ""), headers=self.auth[account])
        assert response.status_code == expected, response.text
        return response.json()

    def query(self, sql, *params):
        with self.database.connect() as db:
            cursor = db.execute(sql, params)
            return cursor.fetchall() if cursor.description else cursor.rowcount

    def drain(self):
        for i in range(90):
            if not self.tick():
                return
        pytest.fail("Queue did not settle")

    def advance_retry(self, rid):
        assert (
            self.query(
                "UPDATE operations SET next_attempt=now() WHERE run_id=%s AND status='pending'", rid
            )
            == 1
        )

    def approved(self):
        rid = self.new()
        self.drain()
        run = self.get(rid)["run"]
        b = run["branches"][-1]
        exact = dict(branch_id=b["id"], generation=b["generation"], artifact_sha256=b["state"]["sha256"])
        self.action(rid, "select", **exact)
        self.drain()
        exact.update(policy_version=1, base_revision=run["ci"]["base_revision"])
        self.action(rid, "approve", **exact)
        self.drain()
        op = self.get(rid)["run"]["operations"][-1]
        assert op["kind"] == "approve" and op["status"] == "succeeded"
        return rid, exact | dict(approval_id=op["id"])


@pytest.mark.parametrize(
    "changes",
    [
        {"task": "repo"},
        {"model": "paid"},
        {"task": "duration"},
        {"budget": True},
        {"budget": 0},
        {"budget": 3},
        {"deadline_seconds": 59},
        {"deadline_seconds": 3601},
        {"title": "  "},
        {"title": "bad\x00input"},
        {"title": "x" * 65},
        {"artifact": "../../file"},
        {"workspace": "https://invalid.example"},
        {"shell": "anything"},
        {"oracle": "pytest"},
        {"expression": "1"},
    ],
)
def test_closed_manifest(changes):
    with pytest.raises(ValueError):
        jobs.Manifest(**(SPEC | changes))


def test_no_model_fallback_or_arbitrary_paths(lab, monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "ARCHIVE", tmp_path / "trial")
    lab.new(expected=409)
    jobs.ARCHIVE.write_text("{}")
    lab.new(expected=409)
    lab.new(model="fixture", workspace="custom", expected=422)
    lab.post(dict(provider="emulator"), path="/api/runs", expected=409)
    assert not lab.get()["jobs"]
    assert not lab.query("SELECT id FROM runs")


def test_distinct_tenants_roles_retries_and_closed_lifecycle(lab):
    assert lab.client.get("/api/jobs").status_code == 401
    key = uuid4().hex
    with ThreadPoolExecutor(4) as pool:
        ids = set(pool.map(lambda _: lab.new(key=key), range(4)))
    assert len(ids) == 1
    rid = ids.pop()
    assert lab.new("blue", key=key) != rid
    lab.new("read", key=key, expected=403)
    lab.new(key=key, title="Different intent", expected=409)
    lab.get(rid, "blue", 404)
    lab.action(rid, "cancel", "blue", 404)
    lab.action(rid, "revoke", "agent", 403)
    lab.action(rid, "pause", "read", 403)
    lab.new("agent", task="duration", model="fixture", expected=403)
    scoped = lab.new(task="duration", model="fixture")
    lab.get(scoped, "agent", 404)
    assert lab.get(rid, "read")["job"]["actions"] == []
    assert lab.get(rid, "agent")["job"]["actions"] == []
    lab.action(rid, "cancel", generation=1, expected=422)
    lab.post(dict(kind="policy", allowed=False), path=f"/api/runs/{rid}/operations", expected=409)
    lab.action(rid, "cancel", key="cancel-once")
    assert lab.action(rid, "cancel", key="cancel-once") == rid
    lab.action(scoped, "cancel", key="cancel-once", expected=409)


def test_ledger_cannot_reopen_unscoped_or_bypass_queue(lab, monkeypatch):
    monkeypatch.delenv("RELAY_OPERATORS_FILE")
    with (
        pytest.raises(RuntimeError, match="scoped"),
        TestClient(application(lab.database.url, fleet=True, ci_folder=lab.folder, background=False)),
    ):
        pytest.fail()
    with (
        pytest.raises(RuntimeError, match="requires --fleet"),
        TestClient(application(lab.database.url, background=False)),
    ):
        pytest.fail()


def test_parallel_admission_and_global_backpressure(lab):
    def try_submit(i):
        return lab.client.post(
            "/api/jobs", json=SPEC, headers={**lab.auth["red"], "Idempotency-Key": f"intent-{i:02}"}
        )

    with ThreadPoolExecutor(6) as pool:
        outcomes = list(pool.map(try_submit, range(12)))
    assert sorted(r.status_code for r in outcomes) == [202] * 8 + [429] * 4
    assert all(r.headers["Retry-After"] == "5" for r in outcomes if r.status_code == 429)
    accepted = next(r for r in outcomes if r.status_code == 202)
    rid = accepted.json()["id"]
    assert lab.new(key=accepted.request.headers["Idempotency-Key"]) == rid
    for account in ("blue", "green"):
        for _ in range(8):
            lab.new(account)
    lab.new("amber", expected=429)
    assert len(lab.query("SELECT * FROM runs")) == 24
    lab.action(rid, "cancel")
    lab.new(expected=429)
    # Concurrent arrivals do not necessarily commit in submission order.
    for _ in range(24):
        assert lab.tick()
        if lab.get(rid)["job"]["status"] == "cancelled":
            break
    assert lab.get(rid)["job"]["status"] == "cancelled"
    assert lab.get(rid)["run"]["operations"][0]["attempts"] == 0
    assert lab.new("amber")


def test_round_robin_tenants_and_runs(lab):
    r1, r2, r3, b1 = lab.new(), lab.new(), lab.new(), lab.new("blue")
    for _ in range(6):
        assert lab.tick()
    turns = lab.query("SELECT run_id FROM fleet_events WHERE kind='dispatch' ORDER BY seq")
    assert [t["run_id"] for t in turns] == [r1, b1, r2, b1, r3, b1]
    assert lab.get()["capacity"]["used"] == 0


def test_slots_and_tenant_limit_while_provider_is_in_flight(lab, monkeypatch):
    calls = []
    observed = [Event() for _ in range(3)]
    release = Event()
    adapter = lab.scheduler.worker.adapter
    real = adapter.apply

    def hold(kind, oid, args, **kw):
        calls.append(args["run_id"])
        observed[len(calls) - 1].set()
        assert release.wait(12)
        return real(kind, oid, args, **kw)

    monkeypatch.setattr(adapter, "apply", hold)
    a, b, c = lab.new(), lab.new(), lab.new()
    with ThreadPoolExecutor(3) as pool:
        try:
            one = pool.submit(lab.tick, 1)
            assert observed[0].wait(5)
            assert not lab.tick(1)
            two = pool.submit(lab.tick, 2)
            assert observed[1].wait(5)
            assert not lab.tick(3)
            d = lab.new("blue")
            three = pool.submit(lab.tick, 3)
            assert observed[2].wait(5)
            assert calls == [a, b, d]
            report = lab.get()["capacity"]
            assert (report["used"], report["tenant_used"], report["per_run"]) == (3, 2, 1)
            assert lab.get(c)["job"]["queue_position"] == 1
            with pytest.raises(ValueError):
                lab.tick(4)
            lab.action(b, "cancel")
        finally:
            release.set()
        assert one.result() and two.result() and three.result()
    monkeypatch.setattr(adapter, "apply", real)
    lab.drain()
    assert lab.get(b)["job"]["status"] == "cancelled"
    assert lab.get(b)["run"]["resources"][0]["destroyed"]
    assert lab.get(a)["job"]["status"] == "review"


@pytest.mark.parametrize("cut", [0, 3, 6, 9])
def test_pause_around_provider_boundaries_and_resume(lab, cut):
    rid = lab.new()
    for _ in range(cut):
        assert lab.tick()
    lab.action(rid, "pause")
    lab.drain()
    parked = lab.get(rid)
    assert parked["job"]["status"] == "paused"
    assert parked["job"]["slot"] is None
    assert all(b["phase"] == "hibernated" and b["worker_id"] is None for b in parked["run"]["branches"])
    lab.action(rid, "revoke")
    lab.action(rid, "resume")
    lab.drain()
    data = lab.get(rid)
    assert data["job"]["status"] == "review"
    assert [b["state"]["passed"] for b in data["run"]["branches"]] == [2, 7, 9]
    assert not data["run"]["policy"]["allowed"]
    assert len(data["run"]["checkpoints"]) == 3
    assert all(b["phase"] == "running" for b in data["run"]["branches"])
    assert [o["kind"] for o in data["run"]["operations"]].count("mutate") == 2
    with pytest.raises(psycopg.Error, match="Append-only"):
        lab.query("DELETE FROM fleet_events WHERE run_id=%s", rid)


@pytest.mark.parametrize("lost_ready", [False, True])
def test_exact_point_or_manual_review_fence(lab, lost_ready):
    rid = lab.new()
    lab.drain()
    data = lab.get(rid)["run"]
    candidate = data["branches"][-1]
    point = data["checkpoints"][-1]
    failed = data["branches"][1]
    lab.action(
        rid,
        "select",
        branch_id=failed["id"],
        generation=1,
        artifact_sha256=failed["state"]["sha256"],
        expected=409,
    )
    branch = dict(branch_id=candidate["id"], generation=1)
    lab.action(rid, "select", **branch, artifact_sha256="0" * 64, expected=409)
    if lost_ready:
        lab.query(
            """UPDATE fake_objects SET data=jsonb_set(data,'{shared_ready}','false') WHERE id=%s""",
            point["point_id"],
        )
    lab.action(rid, "revoke")
    lab.action(rid, "worker_loss", **branch)
    assert lab.get(rid)["run"]["branches"][-1]["phase"] == "uncertain"
    lab.drain()
    after = lab.get(rid)
    assert not after["run"]["policy"]["allowed"]
    assert not after["run"]["receipts"]
    loss = next(o for o in after["run"]["operations"] if o["kind"] == "worker_loss")
    report = loss["result"]
    assert report["safe_to_drain"] is False
    assert loss["elapsed_ms"] >= 0
    if lost_ready:
        assert not report["shared_ready"] and report["checkpoint_id"] is None
        assert after["job"]["status"] == "blocked"
        assert "cancel" in after["job"]["actions"] and "select" not in after["job"]["actions"]
        assert after["run"]["branches"][-1]["phase"] == "uncertain"
    else:
        assert report["point_id"] == point["point_id"]
        assert report["replay_gap"] == 1
        assert report["lost_work"][0]["sha256"] == candidate["state"]["sha256"]
        fresh = after["run"]["branches"][-1]
        assert fresh["generation"] == 2 and fresh["worker_id"] != candidate["worker_id"]
        assert fresh["state"] == candidate["state"]
        assert "worker_loss" not in after["job"]["actions"]
        lab.action(rid, "select", **branch, artifact_sha256=fresh["state"]["sha256"], expected=409)
        lab.action(
            rid, "select", branch_id=fresh["id"], generation=2, artifact_sha256=fresh["state"]["sha256"]
        )
        lab.drain()
        assert lab.get(rid)["run"]["selected"]["generation"] == 2
    lab.action(rid, "cancel")
    lab.drain()
    assert not lab.query("SELECT * FROM fake_objects")


@pytest.mark.parametrize("after_commit", [True, False])
def test_reclaim_slot_without_second_start(lab, after_commit):
    rid = lab.new()
    with lab.database.connect() as db, db.transaction():
        assert lab.scheduler.claim(db, 1) == rid
    if after_commit:
        assert lab.scheduler.worker.tick(run_id=rid)
    # Drop session before settle and adopt on next lease or startup.
    if after_commit:
        lab.scheduler.migrate(scoped=True)
    lab.drain()
    data = lab.get(rid)
    assert data["job"]["status"] == "review" and data["job"]["slot"] is None
    assert any(e["kind"] == "restart" for e in data["events"])
    assert [o["attempts"] for o in data["run"]["operations"] if o["kind"] == "start"] == [1]
    assert len(data["run"]["resources"]) == 6


@pytest.mark.parametrize("pause", [True, False])
def test_deadline_revokes_and_cleans_even_idle_jobs(lab, pause):
    rid = lab.new()
    if pause:
        lab.action(rid, "pause")
    lab.drain()
    lab.query("UPDATE runs SET deadline_at=now() WHERE id=%s", rid)
    lab.action(rid, "grant", expected=409)
    lab.drain()
    end = lab.get(rid)
    assert end["job"]["status"] == "expired"
    assert not end["run"]["policy"]["allowed"]
    assert end["job"]["actions"] == []
    assert not lab.query("SELECT * FROM fake_objects")


@pytest.mark.parametrize("barrier", ["cancel", "deadline", "revoke"])
def test_fence_after_reservation_before_receiver_acceptance(lab, monkeypatch, barrier):
    rid, exact = lab.approved()
    send = receiver.request
    replies = []

    def intercept(folder, method, path, body=None):
        if method == "POST":
            assert lab.get(rid)["run"]["budget"]["held"] == 1
            if barrier == "deadline":
                lab.query("UPDATE runs SET deadline_at=now() WHERE id=%s", rid)
            else:
                lab.action(rid, barrier)
            reply = send(folder, method, path, body)
            replies.append(reply[0])
            return reply
        return send(folder, method, path, body)

    monkeypatch.setattr(receiver, "request", intercept)
    lab.action(rid, "publish", **exact)
    lab.drain()
    after = lab.get(rid)
    assert replies == [403]
    assert not after["run"]["receipts"] and not after["run"]["policy"]["allowed"]
    assert after["run"]["budget"] == dict(limit=1, spent=0, held=0)
    assert (
        after["job"]["status"]
        == {"deadline": "expired", "cancel": "cancelled", "revoke": "review"}[barrier]
    )


@pytest.mark.parametrize("fault", ["normal", "lost_ack", "unknown"])
def test_publish_then_cleanup_is_accounted_after_lost_reply(lab, monkeypatch, fault):
    rid, exact = lab.approved()
    sent = []
    real = receiver.request

    def observed(folder, method, path, body=None):
        if method == "POST":
            sent.append(body["operation_id"])
        return real(folder, method, path, body)

    monkeypatch.setattr(receiver, "request", observed)
    key = uuid4().hex
    lab.action(rid, "publish", **exact, key=key, simulate=fault)
    assert lab.tick()
    if fault != "normal":
        assert lab.get(rid)["run"]["budget"]["held"] == 1
        assert lab.get(rid)["job"]["slot"] is None
        lab.advance_retry(rid)
        assert lab.tick()
    lab.action(rid, "publish", **exact, key=key, simulate=fault)
    lab.action(rid, "publish", **exact, simulate=fault, expected=409)
    before = lab.get(rid)
    unclear = fault == "unknown"
    assert before["job"]["status"] == ("blocked" if unclear else "published")
    if fault == "lost_ack":
        assert before["run"]["operations"][-1]["result"]["lookup"]
    lab.action(rid, "cancel" if unclear else "cleanup")
    lab.drain()
    if unclear:
        assert lab.get(rid)["job"]["actions"] == ["reconcile"]
        lab.action(rid, "reconcile")
        lab.drain()
    final = lab.get(rid)
    assert final["job"]["status"] == ("cancelled" if unclear else "completed")
    assert all(r["destroyed"] for r in final["run"]["resources"])
    assert final["run"]["budget"] == dict(limit=1, spent=int(not unclear), held=int(unclear))
    assert len(final["run"]["receipts"]) == int(not unclear)
    # Inbox visibility is independent of permission to reconcile the effect.
    for role in ("red", "read", "agent"):
        [entry] = lab.get(account=role)["jobs"]
        assert entry["unresolved"] is unclear
        assert entry["receipt_id"] == (None if unclear else final["run"]["receipts"][0]["id"])
        if role != "red":
            assert not entry["actions"]
    assert not lab.get(account="blue")["jobs"]
    assert len(sent) == 1
    content = lab.client.get("/api/runs/" + rid + "/artifact", headers=lab.auth["read"]).content
    assert hashlib.sha256(content).hexdigest() == exact["artifact_sha256"]
    assert lab.client.get("/api/runs/" + rid + "/artifact", headers=lab.auth["blue"]).status_code == 404


def test_only_scoped_emulator_has_fleet_dispatch(lab):
    with pytest.raises(ValueError):
        application(lab.database.url, provider="virtax", fleet=True, ci_folder=lab.folder)
    with pytest.raises(ValueError):
        application(lab.database.url, fleet=True)
    with pytest.raises(ValueError):
        application(lab.database.url, fleet=True, ci_folder=lab.folder, fleet_slots=0)


def test_cannot_overbook_by_reactivating_archived_receipt(lab):
    rid, exact = lab.approved()
    lab.action(rid, "publish", **exact, simulate="unknown")
    assert lab.tick()
    lab.advance_retry(rid)
    lab.drain()
    lab.action(rid, "cancel")
    lab.drain()
    for _ in range(8):
        lab.new()
    lab.action(rid, "reconcile", expected=429)
    assert lab.get(rid)["job"]["status"] == "cancelled"
    assert lab.get(rid)["run"]["budget"]["held"] == 1


@pytest.mark.parametrize("fault", ["unknown", "lost_ack"])
def test_lookup_cannot_clear_blocked_cleanup(lab, monkeypatch, fault):
    rid, exact = lab.approved()
    send = receiver.request
    calls = []

    def observe(folder, method, path, body=None):
        if method == "POST" or path.startswith("/effects/"):
            calls.append(method)
            if fault == "lost_ack" and calls == ["POST", "GET"]:
                raise OSError("First lookup unavailable")
        return send(folder, method, path, body)

    monkeypatch.setattr(receiver, "request", observe)
    lab.action(rid, "publish", **exact, simulate=fault)
    assert lab.tick()
    lab.advance_retry(rid)
    lab.drain()
    assert lab.get(rid)["run"]["budget"]["held"] == 1

    def fail_removal(kind, oid, args, **kw):
        assert kind == "destroy"
        raise ReviewRequired("Deletion not confirmed")

    monkeypatch.setattr(lab.scheduler.worker.adapter, "apply", fail_removal)
    lab.action(rid, "cancel")
    lab.drain()
    before = lab.get(rid)
    assert before["job"]["status"] == "blocked"
    assert any(r["removing"] and not r["destroyed"] for r in before["run"]["resources"])
    lab.action(rid, "reconcile")
    lab.drain()
    after = lab.get(rid)
    assert after["job"]["status"] == "blocked"
    assert after["job"]["stage"] != "Resources released"
    assert after["run"]["resources"] == before["run"]["resources"]
    assert lab.get()["capacity"]["active"] == 1
    new_ops = after["run"]["operations"][len(before["run"]["operations"]) :]
    assert [op["kind"] for op in new_ops] == ["reconcile_ci"]
    imported = int(fault == "lost_ack")
    assert after["run"]["budget"] == dict(limit=1, spent=imported, held=1 - imported)
    assert len(after["run"]["receipts"]) == imported
    assert calls == ["POST", "GET", "GET"]
    assert len(receiver.audit(lab.folder)) == 1


def test_ui_retry_cannot_recreate_a_job_in_another_workspace_or_role(lab):
    key = "relay.ui1:red:operator:" + str(uuid4())
    rid = lab.new(key=key)
    assert lab.new(key=key) == rid
    lab.new("blue", key=key, expected=401)
    lab.new("agent", key=key, expected=401)
    lab.action(rid, "pause", key="relay.ui1:blue:operator:" + str(uuid4()), expected=401)
    assert not lab.get(account="blue")["jobs"]
    assert len(lab.get()["jobs"]) == 1
    assert lab.get(rid)["job"]["status"] == "queued"
