"""Offline catalog admission, bounded repair and verified draft delivery."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
from zipfile import ZipFile

import pytest
import test_cloud
from fastapi.testclient import TestClient
from test_repository import ROOT, get

from server import catalog_agent, catalog_flow, catalog_source
from server.app import application
from server.controller import Conflict

directory = test_cloud.directory
cloud = test_cloud.cloud
PIN = dict(repo="fixture/editor", revision="a" * 40, path="extensions/editor/package.nls.json")
IMPORT = PIN | dict(consent=True)
TEXT = '{\n  "name": "Editor",\n  "description": "Edit the configuration."\n}\n'
SHA = hashlib.sha256(TEXT.encode()).hexdigest()
BRIEF = IMPORT | dict(
    kind="catalog",
    sha256=SHA,
    field="description",
    request="Explain how to edit settings in plain English.",
    rules=dict(required="settings", forbidden="advanced", limit=50),
    max_attempts=2,
    pool_id="cluster",
    pool_generation=1,
)
AGENT = dict(
    model="mistral-5-0-flash",
    version="3.2.9",
    elapsed_ms=1,
    cost_usd=0,
    steps=1,
    usage=dict(input_tokens=7, cached_input_tokens=0, output_tokens=3, total_tokens=10),
)
FAIL = "Use advanced settings."
PASS = "Edit your settings."


@pytest.fixture(autouse=True)
def offline(request, monkeypatch):
    monkeypatch.delenv("RELAY_PUBLIC_AGENT", raising=False)
    if getattr(request, "param", True):
        monkeypatch.setenv("RELAY_PUBLIC_IMPORT", "1")
    else:
        monkeypatch.delenv("RELAY_PUBLIC_IMPORT", raising=False)
    notice = (Path(__file__).resolve().parents[1] / "fixtures/ms/license.md").read_text()
    source = PIN | dict(text=TEXT, sha256=SHA, license=notice, license_path="LICENSE.md")
    fetch, propose = Mock(return_value=source), Mock()
    monkeypatch.setattr(catalog_source, "fetch_source", fetch)
    monkeypatch.setattr(catalog_flow, "fetch_source", fetch, raising=False)
    monkeypatch.setattr(catalog_agent, "propose", propose)
    monkeypatch.setattr(catalog_flow, "propose", propose, raising=False)
    return fetch, propose


@pytest.fixture
def local(cloud):
    cloud.query("TRUNCATE catalog_sources, repo_runs")
    return cloud


def post(q, body=BRIEF, path="", *, role="owner", key=None, expected=(200, 202)):
    tenant, name = q.auth[role]["X-Relay-Profile"].split("-")
    headers = q.auth[role] | {
        "Idempotency-Key": key or f"relay.ui1:{tenant}:{name}:{uuid4()}",
        "Origin": "http://testserver",
    }
    response = q.client.post(ROOT + path, json=body, headers=headers)
    assert response.status_code in expected, response.text
    return response.json()


def confirm(q, rid):
    def unexpected_runner(*args):
        pytest.fail("Catalog work must not use the legacy repository agent")

    q.client.app.state.repository.confirm(rid, f"RUN {rid}", runner=unexpected_runner)


@pytest.fixture
def ready(local):
    post(local, IMPORT, "/import")
    local.link()
    local.client.app.state.repository.enabled = True  # No terminal thread with background=False.
    return local


@pytest.mark.parametrize("offline", [False], indirect=True)
def test_import_defaults_off(local, offline):
    assert not get(local, "/imports").json()["enabled"]
    post(local, IMPORT, "/import", expected=(403, 409))
    offline[0].assert_not_called()


def test_owner_consent_scoped_snapshot_and_grant(local, offline):
    q = local
    fetch, propose = offline
    for role in ("red", "read"):
        post(q, IMPORT, "/import", role=role, expected=(403,))
    post(q, IMPORT | dict(consent=False), "/import", expected=(422,))
    post(q, IMPORT, "/import", key=f"relay.ui1:cedar:owner:{uuid4()}", expected=(401, 403))
    fetch.assert_not_called()
    saved = post(q, IMPORT, "/import")
    assert saved["sha256"] == SHA and saved["fields"] == json.loads(TEXT)
    assert post(q, IMPORT, "/import") == saved
    assert not get(q, "/imports", role="other").json()["sources"]
    assert not get(q).json()["enabled"]
    q.link()
    post(q, expected=(403, 409))
    q.client.app.state.repository.enabled = True
    post(q, BRIEF | dict(pool_id="linux"), expected=(409,))
    q.link("other")
    post(q, role="other", expected=(404, 409, 422))
    for role in ("red", "read"):
        post(q, role=role, expected=(403,))
    for edit in (
        dict(consent=1),
        dict(source=fetch.return_value),
        dict(sha256="0" * 64),
        dict(max_attempts=3),
        dict(field="missing"),
    ):
        post(q, BRIEF | edit, expected=(422, 409))
    post(q, BRIEF | dict(pool_generation=2), expected=(409,))
    fetch.assert_called_once()
    propose.assert_not_called()
    assert not get(q).json()["runs"]


def test_repair_uses_durable_first_result_and_delivers_only_verified_zip(ready, offline):
    q = ready
    fetch, propose = offline
    key = f"relay.ui1:atlas:owner:{uuid4()}"
    rid = post(q, key=key)["id"]
    get(q, f"/{rid}/draft", expected=409)
    propose.assert_not_called()
    propose.side_effect = [(FAIL, AGENT), (PASS, AGENT)]
    confirm(q, rid)
    assert post(q, key=key)["id"] == rid
    with pytest.raises(Conflict):
        confirm(q, rid)
    fetch.assert_called_once()
    assert propose.call_count == 2
    row = get(q, f"/{rid}").json()
    assert row["status"] == "verified"
    first, last = row["result"]["attempts"]
    assert not first["passed"] and last["passed"] and [first["number"], last["number"]] == [1, 2]
    assert propose.call_args_list[0].args == (row["body"], None)
    assert propose.call_args_list[1].args == (row["body"], first)
    get(q, f"/{rid}", role="other", expected=404)
    get(q, f"/{rid}/draft", role="other", expected=404)
    with ZipFile(BytesIO(get(q, f"/{rid}/draft").content)) as draft:
        assert set(draft.namelist()) == {
            "PR.md",
            "change.patch",
            "evidence.json",
            "LICENSE.txt",
            "updated.json",
        }
        assert draft.read("updated.json").decode() == TEXT.replace("Edit the configuration.", PASS)
        assert json.loads(draft.read("evidence.json"))["result"] == row["result"]
        assert draft.read("LICENSE.txt").decode() == fetch.return_value["license"]


@pytest.mark.parametrize(
    "limit, answers, status",
    [
        (2, [PASS], "verified"),
        (1, [FAIL], "rejected"),
        (2, [FAIL, FAIL], "rejected"),
        (2, [None], "held"),
        (2, [FAIL, None], "held"),
    ],
)
def test_only_a_known_failed_check_allows_another_attempt(ready, offline, limit, answers, status):
    propose = offline[1]
    propose.side_effect = [(s, AGENT) if s else TimeoutError("private diagnostic") for s in answers]
    rid = post(ready, BRIEF | dict(max_attempts=limit))["id"]
    confirm(ready, rid)
    detail = get(ready, f"/{rid}")
    assert "private diagnostic" not in detail.text
    row = detail.json()
    assert row["status"] == status and propose.call_count == len(answers)
    assert [a["proposal"] for a in (row["result"] or {}).get("attempts", [])] == [
        s for s in answers if s
    ]
    if status != "verified":
        get(ready, f"/{rid}/draft", expected=409)


@pytest.mark.parametrize("before", [True, False])
def test_reconnection_does_not_renew_the_original_grant(ready, offline, before):
    propose = offline[1]
    rid = post(ready)["id"]

    def reconnect(*args):
        ready.configure(action="disconnect", pool_id="cluster", generation=1)
        ready.configure(action="reconnect", pool_id="cluster", generation=2)
        return FAIL, AGENT

    if before:
        reconnect()
    propose.side_effect = reconnect
    confirm(ready, rid)
    assert ready.profile()["pools"][0]["generation"] == 3
    assert propose.call_count == (0 if before else 1)
    assert get(ready, f"/{rid}").json()["status"] == "held"
    get(ready, f"/{rid}/draft", expected=409)


def test_restart_keeps_first_attempt_without_replaying_an_unfinished_repair(ready, offline):
    class Interrupted(BaseException):
        pass

    q = ready
    propose = offline[1]
    propose.side_effect = [(FAIL, AGENT), Interrupted()]
    rid = post(q)["id"]
    with pytest.raises(Interrupted):
        confirm(q, rid)
    app = application(q.database.url, fleet=True, cloud=True, background=False, ci_folder=q.folder)
    with TestClient(app) as client:
        row = client.get(f"{ROOT}/{rid}", headers=q.auth["owner"]).json()
        assert row["status"] == "held"
        assert [a["proposal"] for a in row["result"]["attempts"]] == [FAIL]
        assert client.get(f"{ROOT}/{rid}/draft", headers=q.auth["owner"]).status_code == 409
    assert propose.call_count == 2


def test_stale_repair_cannot_deliver_or_erase_a_recorded_failure(ready, offline):
    rid = post(ready)["id"]

    def answer(_body, previous):
        if previous is None:
            return FAIL, AGENT
        assert previous["proposal"] == FAIL
        assert get(ready, f"/{rid}").json()["result"]["attempts"] == [previous]
        ready.configure(action="disconnect", pool_id="cluster", generation=1)
        return PASS, AGENT

    offline[1].side_effect = answer
    confirm(ready, rid)
    row = get(ready, f"/{rid}").json()
    assert row["status"] == "held" and not row["result"]["passed"]
    assert [a["proposal"] for a in row["result"]["attempts"]] == [FAIL]
    assert offline[1].call_count == 2
    get(ready, f"/{rid}/draft", expected=409)
