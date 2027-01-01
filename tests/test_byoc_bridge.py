"""The native browser bridge only talks to a private synthetic Unix socket here."""

import json
import socketserver
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scripts import byoc_web as web

RID = "run_" + "a" * 32
URL = "/api/jobs/" + RID
KEY = "relay.ui1:atlas:owner:77e29f4b-6712-4e2c-9ac8-263262e4667d"
H = {"X-Relay-Profile": "atlas-owner"}
POST = {**H, "Origin": web.ORIGIN, "Idempotency-Key": KEY}
JOB = dict(
    title="Duration parser",
    task="duration",
    model="fixture",
    budget=1,
    deadline_seconds=600,
    pool_id="linux",
    pool_generation=1,
)
LINK = dict(action="link", pool_id="linux", nodes=["worker-0"], generation=0)


@pytest.fixture
def ui(monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text('<html lang="en"></html>')
    (tmp_path / "app.js").write_text("void 0")
    monkeypatch.setattr(web, "WEB", tmp_path)
    # Keep the Unix path below the shortest supported platform limit.
    with tempfile.TemporaryDirectory(prefix="relay-web-") as directory:
        monkeypatch.setattr(web, "LINK", Path(directory).resolve() / "link.sock")
        with TestClient(web.application(), base_url=web.ORIGIN) as client:
            yield client


@pytest.fixture
def endpoint(ui):
    observed = []

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            observed.append((self.path, dict(self.headers), body))
            if self.server.lost:
                self.close_connection = True
                return
            is_file = self.path.endswith("/artifact")
            result = b"print(42)" if is_file else b'{"answer":true}'
            self.send_response(self.server.status)
            self.send_header(
                "Content-Type", "text/plain; charset=utf-8" if is_file else "application/json"
            )
            self.send_header("Content-Length", str(len(result)))
            self.send_header("Set-Cookie", "ignored=fixture")
            self.end_headers()
            self.wfile.write(result)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    with socketserver.UnixStreamServer(str(web.LINK), Service) as server:
        server.lost = False
        server.status = 200
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield observed, server
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_native_ui_loads_without_socket(ui):
    home = ui.get("/")
    assert home.status_code == 200
    for label in ('data-cloud="true"', 'data-native-pool="true"', 'data-fleet="true"'):
        assert label in home.text
    assert home.headers["x-frame-options"] == "DENY"
    assert ui.get("/app.js").text == "void 0"
    response = ui.get("/api/jobs", headers=H)
    assert response.status_code == 503 and response.json() == dict(detail="Worker link offline")


def test_native_paths_headers_and_artifact(ui, endpoint):
    calls, service = endpoint
    for path in ("/api/jobs", URL, "/api/workspace"):
        reply = ui.get(path, headers={**H, "Cookie": "ignored=fixture", "X-Spoof": "ignored"})
        assert reply.json() == {"answer": True}
        assert "set-cookie" not in reply.headers
        route, headers, data = calls[-1]
        assert (
            route == path
            and headers["X-Relay-Profile"] == "atlas-owner"
            and headers["Host"] == "127.0.0.1"
        )
        assert not data and "Cookie" not in headers and "X-Spoof" not in headers
    artifact = ui.get(f"/api/runs/{RID}/artifact", headers=H)
    assert artifact.text == "print(42)" and "duration.py" in artifact.headers["content-disposition"]
    service.status = 409
    assert ui.post(URL + "/actions", headers=POST, json={"action": "pause"}).status_code == 409


def test_allowed_commands_and_no_replay(ui, endpoint):
    calls, service = endpoint
    pulse = ui.post("/api/link/pulse", headers={**H, "Origin": web.ORIGIN}, json={})
    assert pulse.status_code == 200 and "Idempotency-Key" not in calls[-1][1]
    for path, payload in [
        ("/api/workspace/compute", LINK),
        ("/api/jobs", JOB),
        (
            URL + "/actions",
            dict(action="select", branch_id="br_" + "a" * 32, generation=1, artifact_sha256="f" * 64),
        ),
        (URL + "/actions", dict(action="cancel")),
        ("/api/workspace/compute", dict(action="reconnect", pool_id="linux", generation=2)),
    ]:
        response = ui.post(path, headers=POST, json=payload)
        assert response.status_code == 200, response.text
        assert calls[-1][0] == path and calls[-1][1]["Idempotency-Key"] == KEY
        assert json.loads(calls[-1][2]) == payload
    before = len(calls)
    service.lost = True
    failed = ui.post("/api/jobs", headers=POST, json=JOB)
    assert failed.status_code == 503 and len(calls) == before + 1
    service.lost = False
    assert ui.get("/api/jobs", headers=H).status_code == 200
    assert len(calls) == before + 2 and calls[-1][2] == b""


def test_refuse_foreign_target_and_identity(ui, endpoint):
    calls, _ = endpoint
    for path in ["/api/jobs?url=x", "/api/%6aobs", "/api/runs/" + RID, "/api/jobs/not-a-run"]:
        assert ui.get(path, headers=H).status_code in (403, 404)
    for headers in [
        {},
        {"Host": "example.invalid"},
        {"Origin": "null"},
        {"Origin": "http://localhost:8759"},
        {"Authorization": "ignored"},
        {"X-Relay-Profile": "cedar-owner"},
        {"Sec-Fetch-Site": "cross-site"},
    ]:
        assert ui.get("/api/jobs", headers={**H, **headers} if headers else {}).status_code == 403
    assert ui.post("/api/jobs", headers={**H, "Idempotency-Key": KEY}, json=JOB).status_code == 403
    assert (
        ui.post("/api/jobs", headers={**POST, "Idempotency-Key": "unknown"}, json=JOB).status_code == 400
    )
    assert (
        ui.post("/api/jobs", headers={**POST, "Content-Type": "text/plain"}, json=JOB).status_code == 415
    )
    assert ui.post("/api/jobs", headers=POST, json={"long": "x" * 4096}).status_code == 413
    assert ui.post("/api/workspace/members", headers=POST, json={}).status_code == 404
    assert not calls


@pytest.mark.parametrize(
    "path,payload",
    [
        ("/api/jobs", dict(JOB, title="private")),
        ("/api/jobs", dict(JOB, task="invoice")),
        ("/api/jobs", dict(JOB, model="recorded")),
        ("/api/jobs", dict(JOB, priority="urgent")),
        ("/api/jobs", dict(JOB, budget=True)),
        ("/api/jobs", dict(JOB, pool_generation=0)),
        ("/api/workspace/compute", dict(LINK, nodes=["worker-1"])),
        ("/api/workspace/compute", dict(action="stale", pool_id="linux", generation=1)),
        ("/api/workspace/compute", dict(LINK, pool_id="cluster")),
        (URL + "/actions", dict(action="grant")),
        (URL + "/actions", dict(action="publish")),
        (URL + "/actions", dict(action="pause", command="invalid")),
    ],
)
def test_private_or_unsupported_work_rejected(ui, path, payload):
    assert ui.post(path, headers=POST, json=payload).status_code == 422


def test_reject_duplicate_keys_and_insecure_socket(ui, endpoint):
    calls, _ = endpoint
    headers = {**POST, "Content-Type": "application/json"}
    assert (
        ui.post(
            URL + "/actions", headers=headers, content=b'{"action":"pause","action":"cancel"}'
        ).status_code
        == 422
    )
    web.LINK.parent.chmod(0o755)
    assert ui.get("/api/jobs", headers=H).status_code == 503
    assert not calls
