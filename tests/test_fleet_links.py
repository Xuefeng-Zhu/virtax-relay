"""Check the integrated Fleet gateway in-process, with no worker or SSH access."""

import json

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from scripts import fleet_links as links
from scripts import priority_web

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
READ = {"X-Relay-Profile": "atlas-owner"}
UUID = "60da3a2c-f9db-4805-a646-7707f66e870c"
KEY = "relay.ui1:atlas:owner:" + UUID
WRITE = {**READ, "Origin": BASE, "Idempotency-Key": UUID}
SINGLE = {**WRITE, "Idempotency-Key": KEY}
JOB = dict(
    title="Duration parser",
    task="duration",
    model="fixture",
    budget=1,
    deadline_seconds=600,
    pool_id="linux",
    pool_generation=1,
)


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    dist = tmp_path / "web/dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text('<html lang="en"></html>')
    monkeypatch.setattr(links, "ROOT", tmp_path)
    monkeypatch.setattr(links.byoc_web, "WEB", dist)
    seen = []
    local = FastAPI()

    @local.get("/api/jobs")
    def local_fleet():
        return {"source": "local"}

    def single(method, path, data, key):
        seen.append(("single", method, path, json.loads(data) if data else None, key))
        return JSONResponse({"source": "single"}, status_code=202 if data else 200)

    def pair(path, key):
        seen.append(("pair", path, key))
        return JSONResponse({"source": "pair"}, status_code=202 if key else 200)

    def priority(key):
        seen.append(("priority", key))
        return JSONResponse({"source": "priority"}, status_code=202 if key else 200)

    # Only stub the final transports. The three original request
    # parsers, origin checks and idempotency contracts must still run.
    monkeypatch.setattr(links.byoc_web, "forward", single)
    monkeypatch.setattr(links.pair_web, "forward", pair)
    monkeypatch.setattr(priority_web, "forward", priority)

    def connect(*enabled):
        app = links.application(local, PORT, enabled)
        return TestClient(app, base_url=BASE, follow_redirects=False)

    return connect, seen


def test_mounts_require_explicit_operator_selection(gateway):
    connect, seen = gateway
    for enabled in ((), ("single", "other")):
        with pytest.raises(ValueError):
            connect(*enabled)
    with connect("pair") as client:
        index = client.get("/")
        assert 'data-links="pair"' in index.text and 'data-fleet="true"' in index.text
        assert "data-native-pool" not in index.text
        assert index.headers["cache-control"] == "no-store"
        assert index.headers["x-frame-options"] == "DENY"
        assert client.get("/api/jobs").json() == {"source": "local"}
        for url in ("/connect/single/", "/connect/single/api/jobs", "/connect/priority/api/state"):
            assert client.get(url, headers=READ).status_code == 403
        assert client.post("/connect/single/api/jobs", json=JOB, headers=SINGLE).status_code == 403
        assert not seen
        assert client.get("/connect/pair/api/state", headers=READ).json() == {"source": "pair"}
        assert seen == [("pair", "/api/state", None)]


def test_one_origin_with_distinct_request_contracts(gateway):
    connect, seen = gateway
    with connect(*links.KINDS) as client:
        assert 'data-links="pair,priority,single"' in client.get("/index.html").text
        owner = client.get("/connect/single/")
        assert 'data-cloud="true"' in owner.text and 'data-native-pool="true"' in owner.text
        for kind, path in (("single", "jobs"), ("pair", "state"), ("priority", "state")):
            assert client.get(f"/connect/{kind}/api/{path}", headers=READ).json() == {"source": kind}
        commands = (
            ("single/api/jobs", SINGLE, JOB),
            ("single/api/link/pulse", {**READ, "Origin": BASE}, {}),
            ("pair/api/link", WRITE, {"nodes": ["worker-1", "worker-0"]}),
            ("pair/api/run", WRITE, {"task": "duration"}),
            ("pair/api/release", WRITE, {}),
            ("priority/api/run", WRITE, {"task": "intermission"}),
        )
        for target, headers, payload in commands:
            reply = client.post("/connect/" + target, headers=headers, json=payload)
            assert reply.status_code == 202
            assert reply.json() == {"source": target.split("/")[0]}
    assert seen == [
        ("single", "GET", "/api/jobs", None, None),
        ("pair", "/api/state", None),
        ("priority", None),
        ("single", "POST", "/api/jobs", JOB, KEY),
        ("single", "POST", "/api/link/pulse", {}, None),
        ("pair", "/api/link", UUID),
        ("pair", "/api/run", UUID),
        ("pair", "/api/release", UUID),
        ("priority", UUID),
    ]


@pytest.mark.parametrize(
    "target,headers,payload",
    [
        ("single/api/jobs", SINGLE, JOB),
        ("pair/api/run", WRITE, {"task": "duration"}),
        ("priority/api/run", WRITE, {"task": "intermission"}),
    ],
)
def test_origin_and_identity_checked_before_normalizing(gateway, target, headers, payload):
    connect, seen = gateway
    with connect(*links.KINDS) as client:
        path = "/connect/" + target
        for overrides in (
            {"Host": "localhost:8765"},
            {"Origin": links.byoc_web.ORIGIN},
            {"Origin": links.pair_web.ORIGIN},
            {"Origin": "null"},
            {"X-Relay-Profile": "cedar-owner"},
            {"X-Relay-Profile": "atlas-viewer"},
            {"X-Relay-Profile": "atlas-operator"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Cookie": "unused"},
            {"Authorization": "unused"},
            {"Proxy-Authorization": "unused"},
            {"Content-Encoding": "gzip"},
            {"Transfer-Encoding": "chunked"},
        ):
            assert client.post(path, headers={**headers, **overrides}, json=payload).status_code == 403
        for name in ("X-Relay-Profile", "Origin"):
            missing = {k: v for k, v in headers.items() if k != name}
            duplicate = [*headers.items(), (name, headers[name])]
            for bad in (missing, duplicate):
                assert client.post(path, headers=bad, json=payload).status_code == 403
        assert not seen


@pytest.mark.parametrize(
    "method,target",
    [
        ("POST", "single/api/jobs?profile=atlas-owner"),
        ("POST", "single/api/workspace/members"),
        ("POST", "single/api/%6aobs"),
        ("POST", "pair/api/recover"),
        ("POST", "pair/api/state"),
        ("POST", "pair/api/run/"),
        ("POST", "priority/api/release"),
        ("POST", "priority/api/state"),
        ("PUT", "priority/api/run"),
        ("GET", "single/api/link/pulse"),
        ("GET", "pair/api/release"),
        ("GET", "pair/api/jobs"),
        ("GET", "priority/api/run"),
    ],
)
def test_method_and_path_cannot_switch_operations(gateway, method, target):
    connect, seen = gateway
    with connect(*links.KINDS) as client:
        response = client.request(method, "/connect/" + target, headers=WRITE, json=JOB)
        assert response.status_code == 403 and not seen


def test_body_and_key_validation_still_belong_to_the_selected_service(gateway):
    connect, seen = gateway
    with connect(*links.KINDS) as client:
        for target, headers, data, code in (
            ("single/api/jobs", SINGLE, dict(JOB, task="invoice"), 422),
            ("single/api/jobs", WRITE, JOB, 400),
            ("pair/api/run", SINGLE, {"task": "duration"}, 400),
            ("pair/api/run", WRITE, {"task": "intermission"}, 422),
            ("pair/api/link", WRITE, {"nodes": ["worker-0"]}, 422),
            ("priority/api/run", WRITE, {"task": "duration"}, 422),
            ("priority/api/run", SINGLE, {"task": "intermission"}, 400),
        ):
            response = client.post("/connect/" + target, headers=headers, json=data)
            assert response.status_code == code and not seen
        for target, headers in (
            ("single/api/jobs", SINGLE),
            ("pair/api/run", WRITE),
            ("priority/api/run", WRITE),
        ):
            reply = client.post(
                "/connect/" + target,
                headers={**headers, "Content-Type": "application/json"},
                content=b'{"task":"duration","task":"duration"}',
            )
            assert reply.status_code == 422 and not seen


@pytest.mark.parametrize(
    "kind,peer,path,headers,job,read",
    [
        ("single", links.byoc_web, "jobs", SINGLE, JOB, "jobs"),
        ("pair", links.pair_web, "run", WRITE, {"task": "duration"}, "state"),
        ("priority", priority_web, "run", WRITE, {"task": "intermission"}, "state"),
    ],
)
def test_lost_reply_is_never_reissued_or_sent_to_another_backend(
    gateway, monkeypatch, kind, peer, path, headers, job, read
):
    connect, seen = gateway

    def uncertain(*args):
        seen.append(("attempt", args[-1]))
        return JSONResponse({"detail": "Worker link offline"}, 503)

    with connect(*links.KINDS) as client:
        base = f"/connect/{kind}/api/"
        with monkeypatch.context() as m:
            m.setattr(peer, "forward", uncertain)
            reply = client.post(base + path, headers=headers, json=job)
            assert reply.status_code == 503
        assert seen == [("attempt", headers["Idempotency-Key"])]
        assert client.get(base + read, headers=READ).json() == {"source": kind}
    assert len(seen) == 2 and seen[-1][0] == kind and seen[-1][-1] is None
