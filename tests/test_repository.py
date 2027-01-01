"""Public-repository API contracts. No terminal daemon or real agent in these tests."""

import re
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
from uuid import uuid4

import pytest
import test_cloud
from fastapi.testclient import TestClient

from server import repository
from server.app import application
from server.controller import Conflict

directory = test_cloud.directory
cloud = test_cloud.cloud
ROOT = "/api/repository"
BRIEF = dict(
    repo="vercel/ms",
    revision="1c6264b795492e8fdecbc82cb8802fcfbfc08d26",
    request="Support fortnight and fortnights as 14 days each, including the shorthand fn.",
    examples=[
        dict(input="2 fortnights", expected=2419200000),
        dict(input="-0.5fn", expected=-604800000),
    ],
    pool_id="cluster",
    pool_generation=1,
    consent=True,
)


def get(q, path="", role="owner", expected=200):
    response = q.client.get(ROOT + path, headers=q.auth[role])
    assert response.status_code == expected, response.text
    return response


def post(q, key=None, role="owner", expected=(200, 202), origin="http://testserver", **changes):
    tenant, actor = q.auth[role]["X-Relay-Profile"].split("-")
    key = key or f"relay.ui1:{tenant}:{actor}:{uuid4()}"
    headers = q.auth[role] | {"Idempotency-Key": key, "Origin": origin}
    response = q.client.post(ROOT, headers=headers, json=BRIEF | changes)
    assert response.status_code in expected, response.text
    return response.json().get("id")


@pytest.fixture
def repo(cloud):
    # test_cloud starts the real HTTP app with background=False. Enable only
    # admission here and call confirm with an explicit test double every time.
    cloud.query("TRUNCATE repo_runs")
    controller = cloud.client.app.state.repository
    assert not get(cloud).json()["enabled"]
    cloud.link()
    controller.enabled = True
    return cloud, controller


def test_opt_in_identity_and_exact_public_scope(repo):
    q, controller = repo
    controller.enabled = False
    post(q, expected=(403, 409))
    controller.enabled = True
    assert q.client.get(ROOT).status_code == 401
    for role in ("red", "read"):
        post(q, role=role, expected=(403,))
    post(q, origin="https://example.invalid", expected=(403,))
    post(q, key=f"relay.ui1:cedar:owner:{uuid4()}", expected=(401, 403))
    post(q, key=uuid4().hex, expected=(401, 403))
    post(q, pool_generation=2, expected=(409,))
    first, second = BRIEF["examples"]
    for change in (
        dict(repo="other/repo"),
        dict(revision="0" * 40),
        dict(request="Support another unrelated feature."),
        dict(consent=False),
        dict(consent=1),
        dict(command="unsupported"),
        dict(examples=[first, first]),
        dict(examples=[first, second | dict(expected=True)]),
        dict(examples=[first, second | dict(input="1 hour")]),
        dict(examples=[first, second | dict(extra="unsupported")]),
    ):
        post(q, expected=(422,), **change)
    assert not get(q).json()["runs"]


def test_one_intent_one_confirmation_and_tenant_scoped_draft(repo, monkeypatch):
    q, controller = repo
    key = f"relay.ui1:atlas:owner:{uuid4()}"
    with ThreadPoolExecutor(max_workers=2) as workers:
        rid, replay = workers.map(lambda _: post(q, key), range(2))
    assert rid == replay and re.fullmatch(r"ra_[0-9a-f]{32}", rid)
    assert len(get(q).json()["runs"]) == 1
    assert get(q, f"/{rid}").json()["status"] == "awaiting_agent"
    get(q, f"/{rid}/draft", expected=409)
    post(q, key, request=BRIEF["request"] + " Add tests.", expected=(409,))
    post(q, expected=(409,))
    result = {"passed": True, "agent": {"model": "test-double"}}
    runner = Mock(return_value=result)
    controller.confirm(rid, f"RUN {rid}", runner=runner)
    assert post(q, key) == rid
    post(q, expected=(409,))
    with pytest.raises(Conflict):
        controller.confirm(rid, f"RUN {rid}", runner=runner)
    runner.assert_called_once_with(BRIEF)
    row = get(q, f"/{rid}").json()
    assert row["status"] == "verified" and row["result"] == result
    # Exercise routing and authorization separately from archive construction.
    archive = Mock(return_value=b"fixture bundle")
    monkeypatch.setattr(repository, "bundle", archive)
    for role in ("other", "observer"):
        assert rid not in get(q, role=role).text
        get(q, f"/{rid}", role, 404)
        get(q, f"/{rid}/draft", role, 404)
    archive.assert_not_called()
    draft = get(q, f"/{rid}/draft")
    assert draft.content == archive.return_value and "attachment" in draft.headers["content-disposition"]
    assert archive.call_args.args[0]["id"] == rid


@pytest.mark.parametrize("reason", ["wrong_id", "disconnected", "reconnected"])
def test_exact_confirmation_and_original_grant_required(repo, reason):
    q, controller = repo
    rid = post(q)
    if reason != "wrong_id":
        q.configure(action="disconnect", pool_id="cluster", generation=1)
        if reason == "reconnected":
            q.configure(action="reconnect", pool_id="cluster", generation=2)
    runner = Mock()
    controller.confirm(rid, "RUN " + (rid[:10] if reason == "wrong_id" else rid), runner=runner)
    runner.assert_not_called()
    assert get(q, f"/{rid}").json()["status"] == "held"
    get(q, f"/{rid}/draft", expected=409)


@pytest.mark.parametrize("outcome", ["unknown", "grant_changed", "rejected"])
def test_no_download_or_repeat_after_unsuccessful_attempt(repo, outcome):
    q, controller = repo
    key = f"relay.ui1:atlas:owner:{uuid4()}"
    rid = post(q, key)
    observed = []

    def simulate(body):
        observed.append(get(q, f"/{rid}").json()["status"])
        if outcome == "unknown":
            raise TimeoutError("private runner diagnostic")
        if outcome == "grant_changed":
            q.configure(action="disconnect", pool_id="cluster", generation=1)
            q.configure(action="reconnect", pool_id="cluster", generation=2)
        return {"passed": outcome != "rejected"}

    runner = Mock(side_effect=simulate)
    controller.confirm(rid, f"RUN {rid}", runner=runner)
    assert observed == ["running"]
    if outcome == "grant_changed":
        assert q.profile()["pools"][0]["generation"] == 3
    response = get(q, f"/{rid}")
    assert "private runner diagnostic" not in response.text
    assert response.json()["status"] == ("rejected" if outcome == "rejected" else "held")
    get(q, f"/{rid}/draft", expected=409)
    if outcome != "grant_changed":
        assert post(q, key) == rid
    runner.assert_called_once_with(BRIEF)


@pytest.mark.parametrize("running", [False, True])
def test_restart_holds_unfinished_intent_without_redispatch(repo, running):
    q, _ = repo
    key = f"relay.ui1:atlas:owner:{uuid4()}"
    rid = post(q, key)
    if running:
        q.query("UPDATE repo_runs SET status='running' WHERE id=%s", rid)
    app = application(q.database.url, fleet=True, cloud=True, background=False, ci_folder=q.folder)
    with TestClient(app) as client:
        assert not client.get(ROOT, headers=q.auth["owner"]).json()["enabled"]
        assert client.get(f"{ROOT}/{rid}", headers=q.auth["owner"]).json()["status"] == "held"
        app.state.repository.enabled = True
        headers = q.auth["owner"] | {"Idempotency-Key": key, "Origin": "http://testserver"}
        assert client.post(ROOT, headers=headers, json=BRIEF).json() == {"id": rid}
        runner = Mock()
        with pytest.raises(Conflict):
            app.state.repository.confirm(rid, f"RUN {rid}", runner=runner)
        runner.assert_not_called()
