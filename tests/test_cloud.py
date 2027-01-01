"""Two independent workspaces, real PostgreSQL/API and the local synthetic receiver."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_fleet import Queue

from server import receiver
from server.app import application
from server.db import DB
from server.local import postgres


class Preview(Queue):
    def new(self, account="red", expected=202, key=None, **changes):
        return super().new(account, expected, key, **({"pool_id": "cluster"} | changes))

    def profile(self, name="owner", expected=200):
        response = self.client.get("/api/workspace", headers=self.auth[name])
        assert response.status_code == expected, response.text
        return response.json()

    def configure(self, account="owner", expected=200, key=None, **intent):
        route = "members" if "operator_enabled" in intent else "compute"
        response = self.client.post(
            "/api/workspace/" + route,
            headers=self.auth[account] | {"Idempotency-Key": key or uuid4().hex},
            json=intent,
        )
        assert response.status_code == expected, response.text
        return response.json()

    def link(self, account="owner", pool="cluster", indices=(1,), **kw):
        tenant = self.auth[account]["X-Relay-Profile"].split("-")[0]
        return self.configure(
            account,
            action="link",
            pool_id=pool,
            nodes=[f"{tenant}-{pool}-{i}" for i in indices],
            generation=0,
            **kw,
        )

    def claim(self, slot):
        with self.database.connect() as db, db.transaction():
            return self.scheduler.claim(db, slot)


@pytest.fixture(scope="module")
def directory(tmp_path_factory):
    with postgres(tmp_path_factory.mktemp("byoc")) as url:
        yield DB(url)


@pytest.fixture
def cloud(directory, tmp_path, monkeypatch):
    folder = tmp_path / "receiver"
    monkeypatch.delenv("RELAY_OPERATORS_FILE", raising=False)
    app = application(directory.url, fleet=True, cloud=True, background=False, ci_folder=folder)
    with receiver.running(folder, directory.url), TestClient(app) as client:
        with directory.connect() as db:
            db.execute("TRUNCATE runs,fake_calls,fake_objects,compute_pools,cloud_requests CASCADE")
            db.execute("UPDATE cloud_workspaces SET operator_enabled=true")
        roles = {
            "owner": "atlas-owner",
            "red": "atlas-operator",
            "read": "atlas-viewer",
            "blue": "cedar-operator",
            "other": "cedar-owner",
            "observer": "cedar-viewer",
        }
        yield Preview(client, {k: {"X-Relay-Profile": v} for k, v in roles.items()}, directory, folder)


def test_explicit_role_and_resource_consent(cloud):
    q = cloud
    assert q.profile()["pools"] == []
    q.new(expected=409)
    for headers in (
        {},
        {"X-Relay-Profile": "atlas-admin"},
        {"Authorization": "Bearer invalid", **q.auth["owner"]},
        [("X-Relay-Profile", "atlas-owner"), ("X-Relay-Profile", "cedar-viewer")],
    ):
        assert q.client.get("/api/jobs", headers=headers).status_code == 401
    for role in ("red", "read"):
        q.link(role, expected=403)
        q.configure(role, expected=403, operator_enabled=False)
    for nodes, expected in (
        ([], 422),
        (["atlas-cluster-1"] * 2, 422),
        (["cedar-cluster-1"], 409),
        (["atlas-linux-1"], 409),
        (["unregistered"], 409),
    ):
        q.configure(action="link", pool_id="cluster", generation=0, nodes=nodes, expected=expected)
    q.link(pool="incompatible", expected=409)
    q.configure(
        action="link",
        pool_id="cluster",
        generation=0,
        nodes=["atlas-cluster-1"],
        url="http://host",
        expected=422,
    )
    q.link(indices=(2,))
    q.new(tenant="cedar", expected=422)
    q.new("read", expected=403)
    q.new("blue", expected=409)
    rid = q.new("owner")
    q.drain()
    detail = q.get(rid, "read")
    assert detail["job"]["placement"]["node_id"] == "atlas-cluster-2"
    assert not detail["job"]["actions"] and detail["run"]["tenant"] == "atlas"
    assert q.get(account="blue")["workspace"]["pools"] == []


def test_tenant_boundary_covers_receipts_artifact_and_legacy_api(cloud):
    q = cloud
    q.link()
    q.link("other")
    rid, binding = q.approved()
    q.action(rid, "publish", simulate="lost_ack", **binding)
    assert q.tick()
    q.advance_retry(rid)
    q.drain()
    assert q.get(rid)["job"]["receipt_id"]
    assert q.client.get(f"/api/runs/{rid}/artifact", headers=q.auth["read"]).status_code == 200
    for role in ("blue", "other", "observer"):
        for path in (f"/api/jobs/{rid}", f"/api/runs/{rid}", f"/api/runs/{rid}/artifact"):
            assert q.client.get(path, headers=q.auth[role]).status_code == 404
        assert rid not in q.client.get("/api/runs", headers=q.auth[role]).text
        assert rid not in json.dumps(q.get(account=role))
    q.action(rid, "cancel", account="other", expected=404)
    q.action(rid, "revoke", account="read", expected=403)
    q.post({"kind": "policy", "allowed": False}, path=f"/api/runs/{rid}/operations", expected=409)
    q.action(rid, "cleanup", account="owner")
    q.drain()
    assert q.get(rid)["run"]["budget"]["spent"] == 1


def test_request_replay_membership_and_stale_publication(cloud):
    q = cloud
    q.link(key="original-link")
    rid, binding = q.approved()
    q.action(rid, "publish", key="submitted-effect", **binding)
    q.configure(operator_enabled=False, key="owner-revoke")
    q.profile("red", 401)
    q.action(rid, "publish", key="submitted-effect", expected=401, **binding)
    q.drain()
    state = q.get(rid, "owner")
    assert state["run"]["policy"]["version"] == 2
    assert state["run"]["budget"]["spent"] == 0 and not state["run"]["receipts"]
    assert state["run"]["operations"][-2]["status"] == "denied"
    q.configure(operator_enabled=True)
    assert q.configure(operator_enabled=False, key="owner-revoke")["operator_enabled"]
    assert q.action(rid, "publish", key="submitted-effect", **binding) == rid
    assert "publish" not in q.get(rid)["job"]["actions"]
    q.action(rid, "publish", expected=409, **binding)


def test_disconnect_pause_and_same_run_reconnect(cloud):
    q = cloud
    q.link(key="link-first")
    rid = q.new(key="one-intent")
    q.drain()
    q.action(rid, "pause")
    q.drain()
    old = q.get(rid)["run"]
    assert all(r["phase"] == "hibernated" for r in old["branches"])
    q.configure(action="disconnect", pool_id="cluster", generation=1)
    q.action(rid, "resume", expected=409)
    assert q.new(key="one-intent") == rid
    assert q.link(key="link-first")["pools"][0]["status"] == "disconnected"
    q.configure(action="unlink", pool_id="cluster", generation=2, expected=409)
    q.configure(action="reconnect", pool_id="cluster", generation=1, expected=409)
    q.configure(action="reconnect", pool_id="cluster", generation=2)
    assert not q.tick() and q.get(rid)["job"]["status"] == "paused"
    q.action(rid, "resume")
    q.drain()
    state = q.get(rid)
    assert state["job"]["status"] == "review" and state["job"]["placement"]["generation"] == 3
    assert [(b["id"], b["generation"], b["state"]) for b in state["run"]["branches"]] == [
        (b["id"], b["generation"], b["state"]) for b in old["branches"]
    ]
    assert state["run"]["policy"]["version"] > old["policy"]["version"]
    assert state["run"]["budget"] == old["budget"]


@pytest.mark.parametrize("expired", [False, True])
def test_stale_links_cannot_dispatch_or_redirect(cloud, expired):
    q = cloud
    q.link()
    q.link(pool="linux")
    rid = q.new()
    if expired:
        q.query("UPDATE compute_pools SET last_seen=now()-interval '46 seconds' WHERE pool_id='cluster'")
    else:
        q.configure(action="stale", pool_id="cluster", generation=1)
    assert not q.tick()
    assert q.get(rid)["job"]["placement"]["status"] == "stale"
    q.new(expected=409)
    other = q.new(pool_id="linux")
    q.drain()
    assert q.get(other)["job"]["placement"]["node_id"] == "atlas-linux-1"
    assert q.get(rid)["job"]["status"] == "queued"
    q.configure(action="reconnect", pool_id="cluster", generation=1 if expired else 2)
    q.drain()
    assert q.get(rid)["job"]["status"] == "review"
    assert q.get(rid)["job"]["placement"]["node_id"] == "atlas-cluster-1"


def test_cleanup_unlink_relink_does_not_revive_or_rebind_old_jobs(cloud):
    q = cloud
    q.link()
    rid = q.new()
    assert q.tick()
    q.configure(action="disconnect", pool_id="cluster", generation=1)
    q.action(rid, "cancel")
    q.drain()
    assert q.get(rid)["job"]["status"] == "cancelled"
    q.configure(action="unlink", pool_id="cluster", generation=2)
    q.new(expected=409)
    q.configure(action="link", pool_id="cluster", nodes=["atlas-cluster-2"], generation=3)
    fresh = q.new()
    q.drain()
    assert q.get(fresh)["job"]["placement"]["node_id"] == "atlas-cluster-2"
    assert q.get(rid)["job"]["placement"]["node_id"] == "atlas-cluster-1"


def test_parallel_workspace_admission_and_pool_contention(cloud):
    q = cloud
    with ThreadPoolExecutor(4) as executor:
        states = list(executor.map(lambda _: q.link(key="single-link"), range(4)))
        assert {s["pools"][0]["generation"] for s in states} == {1}
        ids = set(executor.map(lambda _: q.new(key="submit-once"), range(4)))
    assert len(ids) == 1
    q.link("other", key="single-link")
    other = q.new("blue", key="submit-once")
    assert other not in ids
    q.new()
    with ThreadPoolExecutor(3) as executor:
        leases = list(executor.map(q.claim, (1, 2, 3)))
    assert leases.count(None) == 1 and other in leases
    atlas = q.get()
    assert atlas["capacity"]["used"] == 1 and atlas["workspace"]["pools"][0]["used"] == 1
    assert other not in json.dumps(atlas)
    assert q.get(account="blue")["capacity"]["used"] == 1
    q.scheduler.migrate()
    q.drain()
    assert len(q.query("SELECT * FROM operations WHERE kind='start'")) == 3


def test_second_node_claim_replaces_history_without_transient_double_booking(cloud):
    q = cloud
    q.link(indices=(1, 2))
    a, b = q.new(), q.new()
    assert q.tick()
    assert q.claim(2) == b
    assert q.claim(1) == a
    nodes = q.profile()["pools"][0]["nodes"]
    assert [n["active_run_id"] for n in nodes] == [b, a]


def test_priority_lanes_are_pool_scoped_and_do_not_wake_human_holds(cloud):
    q = cloud
    q.link()
    q.link(pool="linux")
    a = q.new(priority="batch", task="duration", model="fixture")
    b = q.new(priority="batch", task="duration", model="fixture", pool_id="linux")
    assert q.tick()
    assert q.tick()
    assert all(q.get(r)["job"]["intermission"]["phase"] == "allocated" for r in (a, b))
    q.action(a, "pause")
    q.drain()
    assert q.get(a)["job"]["status"] == "paused"
    urgent = q.new(priority="urgent", task="duration", model="fixture", pool_id="linux")
    q.tick()
    assert q.get(a)["job"]["status"] == "paused"
    assert q.get(urgent)["job"]["placement"]["pool_id"] == "linux"
    assert not q.get(a)["job"]["intermission"]["peer_id"]


def test_configured_identity_cannot_switch_role_or_workspace(tmp_path, monkeypatch):
    path = tmp_path / "mock.json"
    path.write_text(
        json.dumps(
            {
                "synthetic": {
                    "tenant": "atlas",
                    "role": "viewer",
                    "token_sha256": hashlib.sha256(b"local-test-only").hexdigest(),
                }
            }
        )
    )
    path.chmod(0o600)
    monkeypatch.setenv("RELAY_OPERATORS_FILE", str(path))
    with (
        postgres(tmp_path / "locked") as url,
        TestClient(
            application(url, cloud=True, fleet=True, background=False, ci_folder=tmp_path)
        ) as client,
    ):
        for profile, status in (("atlas-viewer", 200), ("atlas-owner", 401), ("cedar-viewer", 401)):
            headers = {"X-Relay-Profile": profile, "Authorization": "Bearer local-test-only"}
            assert client.get("/api/workspace", headers=headers).status_code == status
        assert client.get("/api/jobs", headers={"X-Relay-Profile": "atlas-owner"}).status_code == 401


def test_separate_ledger_cannot_reopen_without_workspace_gate(cloud):
    with (
        pytest.raises(RuntimeError, match="workspace ledger"),
        TestClient(
            application(cloud.database.url, fleet=True, background=False, ci_folder=cloud.folder)
        ),
    ):
        pytest.fail("Cloud ledger was accepted as an anonymous queue")


def test_retry_cannot_cross_owner_identity(cloud):
    q = cloud
    q.link("other")
    key = "relay.ui1:atlas:owner:retry-key"
    q.configure("other", key=key, operator_enabled=False, expected=401)
    q.configure("other", key=key, action="disconnect", pool_id="cluster", generation=1, expected=401)
    assert q.profile("blue")["pools"][0]["status"] == "ready"


@pytest.mark.parametrize("barrier", ["revoke", "disconnect", "timeout"])
def test_delayed_publication_rechecks_receiver_authority(cloud, monkeypatch, barrier):
    q = cloud
    q.link()
    rid, binding = q.approved()
    send = receiver.request
    seen = []

    def delay(folder, method, path, body=None):
        if method != "POST":
            return send(folder, method, path, body)
        assert q.get(rid)["run"]["budget"]["held"] == 1
        if barrier == "revoke":
            q.configure(operator_enabled=False)
        elif barrier == "disconnect":
            q.configure(action="disconnect", pool_id="cluster", generation=1)
        else:
            q.query("UPDATE compute_pools SET last_seen=now()-interval '60 seconds'")
        result = send(folder, method, path, body)
        seen.append(result[0])
        return result

    monkeypatch.setattr(receiver, "request", delay)
    q.action(rid, "publish", **binding)
    q.drain()
    assert seen == [403] and not receiver.audit(q.folder)
    assert q.get(rid, "owner")["run"]["budget"] == dict(limit=1, spent=0, held=0)


def test_disconnected_cleanup_never_launches_an_unattempted_replacement(cloud):
    q = cloud
    q.link()
    rid = q.new()
    q.drain()
    branch = q.get(rid)["run"]["branches"][-1]
    q.action(rid, "worker_loss", branch_id=branch["id"], generation=branch["generation"])
    q.configure(action="disconnect", pool_id="cluster", generation=1)
    q.action(rid, "cancel")
    q.drain()
    state = q.get(rid)
    assert state["job"]["status"] == "cancelled"
    loss = next(o for o in state["run"]["operations"] if o["kind"] == "worker_loss")
    assert (
        loss["status"] == "denied" and loss["attempts"] == 0 and loss["result"]["safe_to_drain"] is False
    )
    assert not q.query("SELECT 1 FROM fake_calls WHERE operation_id=%s", loss["id"])
    assert not q.query("SELECT 1 FROM fake_objects")


def test_pool_generation_fences_stale_ui_but_not_idempotent_replay(cloud):
    q = cloud
    q.link()
    rid = q.new(pool_generation=1, key="generation-bound")
    q.configure(action="disconnect", pool_id="cluster", generation=1)
    q.configure(action="reconnect", pool_id="cluster", generation=2)
    q.new(pool_generation=1, expected=409)
    assert q.new(pool_generation=1, key="generation-bound") == rid
    q.new(pool_generation=3, key="generation-bound", expected=409)
    assert q.new(pool_generation=3) != rid


@pytest.mark.parametrize("fault", ["lost_ack", "unknown"])
def test_readback_after_disconnect_keeps_receipt_or_hold(cloud, monkeypatch, fault):
    q = cloud
    q.link()
    rid, exact = q.approved()
    calls = []
    send = receiver.request

    def count(folder, method, path, body=None):
        if method == "POST" or path.startswith("/effects/"):
            calls.append(method)
        return send(folder, method, path, body)

    monkeypatch.setattr(receiver, "request", count)
    q.action(rid, "publish", simulate=fault, key="publish-once", **exact)
    assert q.tick()
    q.configure(action="disconnect", pool_id="cluster", generation=1)
    q.advance_retry(rid)
    q.drain()
    state = q.get(rid)["run"]
    spent = int(fault == "lost_ack")
    assert len(state["receipts"]) == spent
    assert state["budget"] == dict(limit=1, spent=spent, held=1 - spent)
    assert calls == ["POST", "GET"]
    q.action(rid, "publish", simulate=fault, key="publish-once", **exact)
    assert not q.tick() and calls == ["POST", "GET"]
    assert len(receiver.audit(q.folder)) == 1
