"""Exercise scoped HTTP requests against a private PostgreSQL and emulator."""

import hashlib
import json
import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server.app import application
from server.db import DB
from server.local import postgres


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    with postgres(tmp_path_factory.mktemp("access")) as url:
        db = DB(url)
        db.migrate()
        yield db


@pytest.fixture
def accounts(database, tmp_path, monkeypatch):
    with database.connect() as db:
        db.execute("TRUNCATE runs, fake_calls, fake_objects CASCADE")
    path = tmp_path / "operators.json"
    path.touch(mode=0o600)
    users = {}
    headers = {}
    for name, tenant, role in [
        ("alice", "red", "operator"),
        ("bob", "blue", "operator"),
        ("reader", "red", "read"),
        ("agent", "red", "agent"),
    ]:
        token = secrets.token_urlsafe()
        headers[name] = {"Authorization": "Bearer " + token}
        users[name] = dict(
            tenant=tenant, role=role, token_sha256=hashlib.sha256(token.encode()).hexdigest()
        )
    path.write_text(json.dumps(users))
    monkeypatch.setenv("RELAY_OPERATORS_FILE", str(path))
    return path, users, headers


def post(client, auth, path="/api/runs", *, expect=202, key=None, **body):
    response = client.post(
        path,
        headers={**auth, "Idempotency-Key": key or uuid4().hex},
        json=body or {"provider": "emulator"},
    )
    assert response.status_code == expect, response.text
    return response.json()


def test_revocation_applies_to_next_request_and_retries(database, accounts):
    path, users, headers = accounts
    alice = headers["alice"]
    with TestClient(application(database.url, background=False)) as client:
        for auth in (
            {},
            {"Authorization": "Bearer " + users["alice"]["token_sha256"]},
            list(alice.items()) + list(headers["bob"].items()),
        ):
            response = client.get("/api/controller", headers=auth)
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"
        post(client, {}, expect=401)
        assert client.get("/api/controller", headers=alice).status_code == 200
        post(client, alice, key="original")
        users["alice"]["role"] = "read"
        path.write_text(json.dumps(users))
        post(client, alice, key="original", expect=403)
        assert client.get("/api/runs", headers=alice).json()["role"] == "read"
        del users["alice"]
        path.write_text(json.dumps(users))
        assert client.get("/api/runs", headers=alice).status_code == 401
        assert client.get("/api/runs", headers=headers["reader"]).status_code == 200


def test_unconfigured_preload_skips_pending_scoped_runs(database, accounts, monkeypatch):
    _, _, headers = accounts
    with TestClient(application(database.url, background=False, preload=True)) as client:
        post(client, headers["agent"], provider="emulator", task="fee")
    monkeypatch.delenv("RELAY_OPERATORS_FILE")
    with TestClient(application(database.url, background=False, preload=True)) as local:
        assert local.get("/api/runs").json()["runs"] == []
        with database.connect() as db:
            assert db.execute("SELECT status FROM operations").fetchall() == [{"status": "queued"}]


def test_broken_operator_file_never_opens_local_access(database, accounts):
    path, users, headers = accounts
    with TestClient(application(database.url, background=False)) as client:

        def unavailable():
            response = client.get("/api/runs", headers=headers["alice"])
            assert response.status_code == 503
            assert response.json() == {"detail": "Operator configuration unavailable"}
            post(client, {}, expect=503)

        path.chmod(0o644)
        unavailable()
        path.chmod(0o600)
        target = path.rename(path.with_suffix(".private"))
        unavailable()
        path.symlink_to(target)
        unavailable()
        path.unlink()
        path.touch(mode=0o600)
        for bad in (
            "{",
            '{"alice": {}, "alice": {}}',
            json.dumps({**users, "alias": users["alice"]}),
            json.dumps({"alice": users["alice"] | {"role": "admin"}}),
            json.dumps({"alice": users["alice"] | {"tenant": None}}),
        ):
            path.write_text(bad)
            unavailable()


def test_start_key_scope_and_local_restart(database, accounts, monkeypatch):
    path, _, headers = accounts
    monkeypatch.delenv("RELAY_OPERATORS_FILE")
    with TestClient(application(database.url, background=False)) as local:
        legacy = post(local, {}, key="shared-key")
        legacy_path = "/api/runs/" + legacy["run_id"]
        post(local, {}, provider="emulator", task="fee", expect=403)
        post(
            local,
            {},
            legacy_path + "/operations",
            kind="mutate",
            branch_id="main",
            generation=1,
            expression="minutes",
            expect=403,
        )

    monkeypatch.setenv("RELAY_OPERATORS_FILE", str(path))
    with TestClient(application(database.url, background=False, preload=True)) as client:
        for name in ("alice", "bob"):
            assert client.get("/api/runs", headers=headers[name]).json()["runs"] == []
        red = post(client, headers["alice"], key="shared-key")
        blue = post(client, headers["bob"], key="shared-key")
        assert len({op["run_id"] for op in (legacy, red, blue)}) == 3
        assert post(client, headers["alice"], key="shared-key")["id"] == red["id"]
        red_path = "/api/runs/" + red["run_id"]
        for inaccessible, actor in [(legacy_path, "alice"), (red_path, "bob"), (red_path, "agent")]:
            auth = headers[actor]
            assert client.get(inaccessible, headers=auth).status_code == 404
            post(
                client,
                auth,
                inaccessible + "/operations",
                kind="inspect",
                branch_id="main",
                generation=1,
                expect=404,
            )
        listing = client.get("/api/runs", headers=headers["reader"]).json()
        assert listing["tenant"] == "red"
        assert [item["id"] for item in listing["runs"]] == [red["run_id"]]

    monkeypatch.delenv("RELAY_OPERATORS_FILE")
    with TestClient(application(database.url, background=False)) as local:
        assert [item["id"] for item in local.get("/api/runs").json()["runs"]] == [legacy["run_id"]]
        assert local.get("/api/runs", headers=headers["alice"]).status_code == 401
        assert local.get(red_path).status_code == 404
        post(local, {}, red_path + "/operations", kind="policy", allowed=False, expect=404)


def test_fee_agent_can_branch_and_rewind(database, accounts):
    _, _, headers = accounts
    agent = headers["agent"]
    with TestClient(application(database.url, background=False)) as client:
        path = "/api/runs/" + post(client, agent, provider="emulator", task="fee")["run_id"]
        tick = client.app.state.worker.tick
        assert tick()
        main = client.get(path, headers=agent).json()["branches"][0]["id"]

        def step(kind, **fields):
            post(client, agent, path + "/operations", kind=kind, branch_id=main, generation=1, **fields)
            assert tick()
            op = client.get(path, headers=agent).json()["operations"][-1]
            assert op["status"] == "succeeded"
            return op["result"]

        cp = step("checkpoint")["checkpoint_id"]
        step("fork", name="candidate", checkpoint_id=cp)
        step("inspect")
        step("hibernate")
        step("wake")
        step("restore", checkpoint_id=cp)


def test_fee_agent_can_propose_only_operator_can_select(database, accounts, monkeypatch):
    _, _, headers = accounts
    agent, operator, reader = headers["agent"], headers["alice"], headers["reader"]
    with TestClient(application(database.url, background=False)) as client:
        post(client, reader, expect=403)
        post(client, agent, expect=403)
        op = post(client, agent, provider="emulator", task="fee")
        path = "/api/runs/" + op["run_id"]
        ops = path + "/operations"
        tick = client.app.state.worker.tick
        assert tick()
        run = client.get(path, headers=agent).json()
        branch = dict(branch_id=run["branches"][0]["id"], generation=1)
        assert run["task"] == "fee"
        assert client.get("/api/runs", headers=agent).json()["runs"][0]["task"] == "fee"
        for denied in (
            dict(kind="select", **branch),
            dict(kind="move", worker_id="local-02", **branch),
            dict(kind="effect", effect_key="charge", **branch),
            dict(kind="policy", allowed=False),
            dict(kind="destroy", resource_id=run["resources"][0]["id"]),
        ):
            post(client, agent, ops, **denied, expect=403)
        post(client, reader, ops, kind="inspect", **branch, expect=403)
        post(
            client, agent, ops, kind="mutate", expression="125 * min(8, (minutes + 14) // 30)", **branch
        )
        assert tick()
        post(client, operator, ops, kind="select", **branch)
        assert tick()
        snapshot = client.get(path, headers=reader)
        assert [op["kind"] for op in snapshot.json()["operations"]] == ["start", "mutate", "select"]
        assert agent["Authorization"].split()[1] not in snapshot.text
        artifact = client.get(path + "/artifact", headers=reader)
        assert artifact.status_code == 200
        assert artifact.headers["content-disposition"] == 'attachment; filename="fee.py"'
        assert artifact.text == snapshot.json()["selected"]["source"]
        assert client.get(path + "/artifact", headers=headers["bob"]).status_code == 404
        assert client.get(path + "/artifact").status_code == 401
    monkeypatch.delenv("RELAY_OPERATORS_FILE")
    with TestClient(application(database.url, background=False)) as local:
        assert local.get(path + "/artifact").status_code == 404


def test_ci_lookup_scope_and_target_outage(database, accounts, tmp_path):
    # An unreachable receiver must never advertise the initial HEAD as current.
    _, _, headers = accounts
    app = application(database.url, background=False, ci_folder=tmp_path / "absent")
    with TestClient(app) as client:
        alice = headers["alice"]
        started = post(client, alice)
        path = "/api/runs/" + started["run_id"]
        assert app.state.worker.tick()
        state = client.get(path, headers=alice).json()
        assert state["ci"] == {"base_revision": None, "synthetic": True}
        target = dict(
            kind="reconcile_ci",
            branch_id=state["branches"][0]["id"],
            generation=1,
            publication_id=started["id"],
        )
        for user, code in (("reader", 403), ("agent", 403), ("bob", 404)):
            post(client, headers[user], path + "/operations", **target, expect=code)
        for extra in ({"publication_id": None}, {"simulate": "normal"}, {"generation": 0}):
            post(client, alice, path + "/operations", **(target | extra), expect=422)
        assert len(client.get(path, headers=alice).json()["operations"]) == 1
