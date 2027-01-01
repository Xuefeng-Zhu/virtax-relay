"""Exercise the private browser API in process. No server socket, cloud or model calls."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import Mock, call

import pytest
from fastapi.testclient import TestClient
from test_live_proof import sample_job, simulated_trial
from test_resident_native import lab as lab

from scripts.verify_code_repair import members
from server import live_factory as factory
from server import live_proof as proof

API = "/api/live"
DRAFT = API + "/draft"
TOKEN = "test-session-only"
ORIGIN = "http://127.0.0.1:8748"
HEADERS = {"Origin": ORIGIN, "Authorization": "Bearer " + TOKEN}


@pytest.fixture(scope="module")
def samples():
    return sample_job()["candidates"]


@pytest.fixture
def lane(tmp_path, samples):
    # The dependency is explicit. Missing or extra attempts are test failures.
    agent = Mock(side_effect=[deepcopy(samples[k]) for k in "AB"])
    lane = factory.Lane(tmp_path / "one-shot", generate=agent)
    try:
        yield lane
    finally:
        lane.journal.close()


@pytest.fixture
def client(lane):
    with TestClient(factory.create(lane, TOKEN), base_url=ORIGIN, headers=HEADERS) as browser:
        yield browser


def status(client):
    response = client.get(API)
    assert response.status_code == 200
    return response.json()


def post(client, lane, action, expected=200, **overrides):
    request = dict(run_id=lane.data["run_id"], digest=proof.DIGEST, action=action)
    result = client.post(API, json=request | overrides)
    assert result.status_code == expected, result.text
    return result.json()


def prepare(client, lane):
    post(client, lane, "approve")
    post(client, lane, "generate")
    assert status(client)["stage"] == "prepared"


def dispatch(client, lane):
    prepare(client, lane)
    post(client, lane, "dispatch")
    assert status(client)["stage"] == "running"
    return factory.read(lane.root / "job.json")


def test_private_mode_denies_sample_identity_wrong_origin_and_wrong_host(client, lane):
    with TestClient(factory.create(lane, TOKEN), base_url=ORIGIN) as anonymous:
        for path in (API, DRAFT):
            assert anonymous.get(path, headers={"X-Relay-Profile": "atlas-owner"}).status_code == 401
        assert anonymous.post(API, json={}).status_code == 401
        no_origin = {"Authorization": HEADERS["Authorization"]}
        assert anonymous.post(API, headers=no_origin, json={}).status_code == 403
    assert client.post(API, headers={"Origin": "https://example.invalid"}, json={}).status_code == 403
    assert client.get(API, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get(API, headers={"Host": "example.invalid"}).status_code == 400
    response = client.get(API)
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.json()["stage"] == "review"
    assert response.json()["spec"] == proof.SPEC
    assert TOKEN not in response.text
    lane.generate.assert_not_called()


def test_api_accepts_only_the_current_fixed_reviewed_job(client, lane):
    post(client, lane, "approve", 409, digest="0" * 64)
    post(client, lane, "approve", 409, run_id="wr_" + "0" * 32)
    post(client, lane, "approve", 422, branch="A")
    for key in ("command", "source", "endpoint", "model", "host"):
        post(client, lane, "approve", 422, **{key: "unsupported"})
    post(client, lane, "publish", 422)
    for action in ("generate", "dispatch", "select"):
        post(client, lane, action, 409)
    assert client.get(DRAFT).status_code == 409
    post(client, lane, "approve")
    post(client, lane, "approve", 409)
    post(client, lane, "generate", 409, digest="stale")
    post(client, lane, "dispatch", 409)
    lane.generate.assert_not_called()
    assert not (lane.root / "job.json").exists()


def test_one_run_from_review_through_download(client, lane, monkeypatch, lab):
    initial = status(client)
    job = dispatch(client, lane)
    assert job["run_id"] == initial["run_id"] and job["digest"] == initial["digest"]
    assert job["candidates"] == status(client)["candidates"]
    assert lane.generate.call_args_list == [call(proof.body("A")), call(proof.body("B"))]
    assert all(
        (lane.root / k).exists()
        for k in ("generation.claim", "reserved-A", "reserved-B", "dispatch.claim")
    )
    assert client.get(DRAFT).status_code == 409
    post(client, lane, "dispatch", 409)
    assert not status(client)["terminated"]
    # An in-flight progress tail must not affect the verdict or expose other fields.
    (lane.root / "progress.jsonl").write_text('{"kind":"observed","private":"skip"}\n{"kind":')
    running = status(client)
    assert running["progress"] == [{"kind": "observed"}] and running["stage"] == "running"
    report = simulated_trial(monkeypatch, lab, job)
    factory.atomic(lane.root / "report.json", report)
    tested = status(client)
    assert tested["stage"] == "tested" and tested["report"] == report
    execution = tested["execution"]
    assert execution["run_id"] == initial["run_id"] == job["run_id"]
    assert execution["revision"] == proof.SPEC["revision"] and execution["spec_digest"] == proof.DIGEST
    assert execution["runtime"] == "private-handoff"
    assert [b["attempts"][0]["passed"] for b in execution["branches"]] == [False, True]
    assert execution["checkpoints"][0]["id"] == report["point"]
    assert execution["checkpoints"][0]["readiness"] == "released"
    assert [o["status"] for o in tested["operations"]] == ["succeeded"] * 3
    assert client.get(DRAFT).status_code == 409
    sha = {n: c["sha256"] for n, c in job["candidates"].items()}
    post(client, lane, "select", 409, branch="A", sha256=sha["A"])
    post(client, lane, "select", 409, branch="B", sha256=sha["A"])
    post(client, lane, "select", 409, digest="wrong", branch="B", sha256=sha["B"])
    accepted = post(client, lane, "select", branch="B", sha256=sha["B"])
    assert accepted["selected"] == {"branch": "B", "sha256": sha["B"]}
    assert accepted["execution"]["selected"] == accepted["selected"]
    post(client, lane, "select", 409, branch="B", sha256=sha["B"])
    factory.atomic(lane.root / "clean.json", dict(terminated=True))
    assert status(client)["terminated"] is True
    result = client.get(DRAFT)
    assert result.status_code == 200
    assert result.headers["content-type"] == "application/zip"
    assert "attachment" in result.headers["content-disposition"]
    files = members(result.content)
    evidence = json.loads(files["evidence.json"])
    assert evidence["selection"] == accepted["selected"]
    assert evidence["job"] == job and evidence["report"] == report
    assert hashlib.sha256(files["index.js"]).hexdigest() == sha["B"]
    assert files["change.patch"].decode() == job["candidates"]["B"]["diff"]
    assert status(client)["events"][-1]["sha256"] == hashlib.sha256(result.content).hexdigest()
    assert client.get(DRAFT).content == result.content
    (lane.root / "revoked").touch()
    assert client.get(DRAFT).status_code == 409
    assert lane.generate.call_count == 2


def test_competing_requests_claim_only_once(client, lane):
    post(client, lane, "approve")
    with ThreadPoolExecutor(max_workers=2) as pool:
        for action in ("generate", "dispatch"):
            request = dict(run_id=lane.data["run_id"], digest=proof.DIGEST, action=action)
            pending = [pool.submit(client.post, API, json=request) for _ in range(2)]
            assert sorted(f.result(timeout=20).status_code for f in pending) == [200, 409]
    assert lane.generate.call_count == 2
    assert status(client)["stage"] == "running"
    assert len(list(lane.root.glob("job.json"))) == 1
    # A fresh process cannot implicitly adopt the previous operator's grant.
    with pytest.raises(FileExistsError):
        factory.Lane(lane.root, generate=Mock())


@pytest.mark.parametrize("failure", ["timeout", "revoked", "wrong_model"])
def test_ambiguous_or_unauthorized_model_outcomes_hold_the_run(client, lane, samples, failure):
    def generate(_):
        if failure == "timeout":
            raise TimeoutError("private diagnostic must stay out of status")
        candidate = deepcopy(samples["A"])
        if failure == "wrong_model":
            candidate["agent"]["model"] = "wrong"
        else:
            (lane.root / "revoked").touch()
        return candidate

    lane.generate.side_effect = generate
    post(client, lane, "approve")
    post(client, lane, "generate")
    state = status(client)
    assert state["stage"] == "held" and "private diagnostic" not in json.dumps(state)
    assert (lane.root / "reserved-A").exists() and not (lane.root / "reserved-B").exists()
    for action in ("generate", "dispatch"):
        post(client, lane, action, 409)
    assert lane.generate.call_count == 1
    assert not (lane.root / "job.json").exists()


def test_revoked_grant_stops_prepared_handoff(client, lane):
    prepare(client, lane)
    (lane.root / "revoked").touch()
    post(client, lane, "dispatch", 409)
    assert not (lane.root / "job.json").exists()
    assert not (lane.root / "dispatch.claim").exists()


@pytest.mark.parametrize("failure", ["failed", "expired", "malformed", "oversized", "symlink"])
def test_failed_or_unconfirmed_handoff_is_not_retried(client, lane, failure):
    dispatch(client, lane)
    report = lane.root / "report.json"
    if failure == "failed":
        factory.atomic(lane.root / "failed.json", {})
    elif failure == "expired":
        lane.expires = 0
    elif failure == "malformed":
        report.write_text("{")
    elif failure == "oversized":
        report.write_bytes(b" " * 262145)
    else:
        report.symlink_to(lane.root / "job.json")
    assert status(client)["stage"] == "held"
    post(client, lane, "dispatch", 409)
    assert client.get(DRAFT).status_code == 409
    assert status(client)["stage"] == "held" and lane.generate.call_count == 2


@pytest.mark.parametrize("failure", ["wrong_run", "tampered_test", "revoked_before_return"])
def test_wrong_or_stale_report_never_becomes_selectable(client, lane, lab, monkeypatch, failure):
    job = dispatch(client, lane)
    report = simulated_trial(monkeypatch, lab, job)
    if failure == "wrong_run":
        report["run_id"] = "wr_" + "0" * 32
    elif failure == "tampered_test":
        report["branches"][0]["attempts"][0]["passed"] = True
    else:
        (lane.root / "revoked").touch()
    factory.atomic(lane.root / "report.json", report)
    assert status(client)["stage"] == "held"
    post(client, lane, "select", 409, branch="B", sha256=job["candidates"]["B"]["sha256"])
    assert client.get(DRAFT).status_code == 409
