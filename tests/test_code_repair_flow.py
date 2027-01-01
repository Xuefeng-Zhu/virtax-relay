"""Code repair over the local API. Only generation is doubled, not Node or persistence."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
from zipfile import ZipFile

import pytest
import test_cloud
import test_repository
from fastapi.testclient import TestClient
from test_repository import BRIEF, ROOT, get, post

from server import code_repair, repo_agent
from server.app import application
from server.controller import Conflict

directory = test_cloud.directory
cloud = test_cloud.cloud
repo = test_repository.repo
EXAMPLE = {"input": "2ftn", "expected": 2419200000}
CODE = dict(kind="code", max_attempts=3, examples=[*BRIEF["examples"], EXAMPLE])
AGENT = dict(
    model="mistral-5-0-flash",
    version="3.2.9",
    cost_usd=0,
    steps=2,
    elapsed_ms=1,
    usage=dict(input_tokens=7, cached_input_tokens=0, output_tokens=3, total_tokens=10),
)


@pytest.fixture
def drafts():
    # The historical patch works for the old brief. The new user example exposes a real omission.
    with ZipFile(Path(__file__).resolve().parents[1] / "examples/ms/draft.zip") as archive:
        first = archive.read("index.js").decode()
    repaired = first.replace("|fn|", "|fn|ftn|").replace(
        "    case 'fn':", "    case 'fn':\n    case 'ftn':"
    )
    return first, repaired


@pytest.fixture(autouse=True)
def agent(monkeypatch):
    monkeypatch.delenv("RELAY_PUBLIC_AGENT", raising=False)
    stub = Mock()
    monkeypatch.setattr(repo_agent, "generate", stub)
    monkeypatch.setattr(code_repair, "generate", stub, raising=False)
    return stub


def confirm(controller, rid):
    def legacy(*args, **kwargs):
        pytest.fail("A repair brief was sent to the single-shot agent")

    return controller.confirm(rid, "RUN " + rid, runner=legacy)


def answer(body, source):
    return code_repair.assess(body, source) | {"agent": AGENT}


def test_bounded_code_request_requires_scoped_owner_and_explicit_consent(repo, agent):
    q, _ = repo
    for role in ("read", "red"):
        post(q, role=role, expected=(403,), **CODE)
    post(q, key=f"relay.ui1:cedar:owner:{uuid4()}", expected=(401, 403), **CODE)
    post(q, pool_generation=2, expected=(409,), **CODE)
    for invalid in (
        {"consent": False},
        {"max_attempts": 0},
        {"max_attempts": 4},
        {"max_attempts": True},
        {"max_attempts": "2"},
        {"source": "unapproved"},
        {"examples": [*CODE["examples"], {"input": "1fnt", "expected": 1209600000}]},
    ):
        post(q, expected=(422,), **(CODE | invalid))
    agent.assert_not_called()
    assert get(q).json()["runs"] == []


def test_verified_repair_replays_one_intent_and_exports_only_the_passing_patch(repo, agent, drafts):
    q, controller = repo
    key = f"relay.ui1:atlas:owner:{uuid4()}"
    rid = post(q, key, **CODE)
    assert post(q, key, **CODE) == rid
    post(q, key, expected=(409,), **(CODE | {"max_attempts": 2}))
    get(q, f"/{rid}/draft", expected=409)
    agent.assert_not_called()
    snapshots = []

    def propose(body, previous=None):
        saved = get(q, f"/{rid}").json()
        persisted = (saved["result"] or {}).get("attempts", [])
        snapshots.append((saved["status"], body, previous, persisted))
        get(q, f"/{rid}/draft", expected=409)
        return answer(body, drafts[len(persisted)])

    agent.side_effect = propose
    confirm(controller, rid)
    row = get(q, f"/{rid}").json()
    assert row["status"] == "verified" and row["result"]["passed"]
    first, last = row["result"]["attempts"]
    assert snapshots == [("running", BRIEF | CODE, None, []), ("running", BRIEF | CODE, first, [first])]
    assert [first["number"], last["number"]] == [1, 2]
    assert first["base_sha256"] == last["base_sha256"]
    assert not first["passed"] and last["passed"]
    for attempt, actual in [(first, None), (last, EXAMPLE["expected"])]:
        check = next(c for c in attempt["checks"] if c["input"] == "2ftn")
        assert check["before"] is None and check["after"] == actual
        assert check["passed"] == attempt["passed"]
    assert all(c["passed"] for c in last["checks"])
    for role in ("other", "observer"):
        assert rid not in get(q, role=role).text
        get(q, f"/{rid}", role, 404)
        get(q, f"/{rid}/draft", role, 404)
    with ZipFile(BytesIO(get(q, f"/{rid}/draft").content)) as archive:
        assert archive.read("index.js") == drafts[1].encode()
        assert hashlib.sha256(archive.read("index.js")).hexdigest() == last["sha256"]
        assert archive.read("change.patch").decode() == last["diff"]
        evidence = json.loads(archive.read("evidence.json"))
        assert evidence["result"] == row["result"] and evidence["body"] == row["body"]
    assert post(q, key, **CODE) == rid
    with pytest.raises(Conflict):
        confirm(controller, rid)
    assert agent.call_count == 2


@pytest.mark.parametrize(
    "limit, sequence, status",
    [
        (3, ["pass"], "verified"),
        (1, ["fail"], "rejected"),
        (3, ["fail", "fail"], "rejected"),
        (2, ["fail", "short"], "rejected"),
        (3, ["fail", "short", "pass"], "verified"),
        (3, ["fail", "short", "long"], "rejected"),
        (3, ["timeout"], "held"),
        (3, ["fail", "timeout"], "held"),
    ],
)
def test_stop_conditions_depend_on_real_checks_and_available_attempts(
    repo, agent, drafts, limit, sequence, status
):
    q, controller = repo
    first, repaired = drafts
    variants = dict(
        fail=first,
        short=repaired.replace("n * 14 * d", "n * 13 * d"),
        long=repaired.replace("n * 14 * d", "n * 15 * d"),
        **{"pass": repaired},
    )
    responses = iter(sequence)

    def propose(body, previous=None):
        name = next(responses)
        if name == "timeout":
            raise TimeoutError("private provider detail")
        return answer(body, variants[name])

    agent.side_effect = propose
    rid = post(q, **(CODE | {"max_attempts": limit}))
    confirm(controller, rid)
    response = get(q, f"/{rid}")
    assert "private provider detail" not in response.text
    row = response.json()
    assert row["status"] == status and agent.call_count == len(sequence)
    attempts = (row["result"] or {}).get("attempts", [])
    assert [a["source"] for a in attempts] == [variants[s] for s in sequence if s != "timeout"]
    assert [a["number"] for a in attempts] == list(range(1, len(attempts) + 1))
    if status != "verified":
        get(q, f"/{rid}/draft", expected=409)


@pytest.mark.parametrize("before", [True, False])
def test_new_grant_never_authorizes_old_repairs(repo, agent, drafts, before):
    q, controller = repo
    rid = post(q, **CODE)

    def replace_grant():
        q.configure(action="disconnect", pool_id="cluster", generation=1)
        q.configure(action="reconnect", pool_id="cluster", generation=2)

    def propose(body, previous=None):
        if previous is None:
            return answer(body, drafts[0])
        replace_grant()
        return answer(body, drafts[1])

    if before:
        replace_grant()
    agent.side_effect = propose
    confirm(controller, rid)
    assert q.profile()["pools"][0]["generation"] == 3
    assert agent.call_count == (0 if before else 2)
    row = get(q, f"/{rid}").json()
    assert row["status"] == "held"
    attempts = (row["result"] or {}).get("attempts", [])
    assert [a["source"] for a in attempts] == ([] if before else [drafts[0]])
    assert not any(a["passed"] for a in attempts)
    get(q, f"/{rid}/draft", expected=409)


def test_restart_never_redispatches_uncertain_attempt(repo, agent, drafts):
    class Interrupted(BaseException):
        pass

    q, controller = repo
    key = f"relay.ui1:atlas:owner:{uuid4()}"
    rid = post(q, key, **CODE)

    def propose(body, previous=None):
        if previous is None:
            return answer(body, drafts[0])
        raise Interrupted()

    agent.side_effect = propose
    with pytest.raises(Interrupted):
        confirm(controller, rid)
    app = application(q.database.url, fleet=True, cloud=True, background=False, ci_folder=q.folder)
    with TestClient(app) as client:
        app.state.repository.enabled = True
        headers = q.auth["owner"] | {"Idempotency-Key": key, "Origin": "http://testserver"}
        assert client.post(ROOT, json=BRIEF | CODE, headers=headers).json() == {"id": rid}
        row = client.get(f"{ROOT}/{rid}", headers=q.auth["owner"]).json()
        assert row["status"] == "held"
        assert [a["source"] for a in row["result"]["attempts"]] == [drafts[0]]
        assert client.get(f"{ROOT}/{rid}/draft", headers=q.auth["owner"]).status_code == 409
        with pytest.raises(Conflict):
            confirm(app.state.repository, rid)
    assert agent.call_count == 2
