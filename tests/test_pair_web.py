"""Exercise the private browser bridge against a disposable Unix peer only."""

import json
import socketserver
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from scripts import pair_web as web

READ = {"X-Relay-Profile": "atlas-owner"}
WRITE = {**READ, "Origin": web.ORIGIN, "Idempotency-Key": str(uuid4())}
JOB = {"task": "duration"}


@pytest.fixture
def ui(monkeypatch, tmp_path):
    page = tmp_path / "pair.html"
    page.write_text("<html>Private trial</html>")
    monkeypatch.setattr(web, "PAGE", page)
    with tempfile.TemporaryDirectory(prefix="pair-") as folder:
        monkeypatch.setattr(web, "LINK", Path(folder).resolve() / "link.sock")
        with TestClient(web.application(), base_url=web.ORIGIN, follow_redirects=False) as client:
            yield client


@pytest.fixture
def service(ui):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.server.calls.append((self.command, self.path, dict(self.headers), data))
            if self.server.lost:
                self.close_connection = True
                return
            result = self.server.reply
            self.send_response(self.server.status)
            self.send_header("Content-Type", self.server.media_type)
            self.send_header("Content-Length", str(len(result)))
            self.send_header("Set-Cookie", "unused")
            self.send_header("Location", "/api/run")
            self.end_headers()
            self.wfile.write(result)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    with socketserver.UnixStreamServer(str(web.LINK), Handler) as peer:
        peer.calls = []
        peer.status = 200
        peer.media_type = "application/json"
        peer.reply = b'{"observed":true}'
        peer.lost = False
        thread = threading.Thread(target=peer.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield peer
        finally:
            peer.shutdown()
            thread.join(timeout=2)


def test_only_entry_page_available_offline(ui):
    page = ui.get("/")
    assert page.status_code == 200 and page.text == web.PAGE.read_text()
    assert page.headers["Cache-Control"] == "no-store"
    assert page.headers["X-Frame-Options"] == "DENY"
    csp = page.headers["Content-Security-Policy"]
    assert "script-src 'unsafe-inline'" in csp and "connect-src 'self'" in csp
    for path in ("/index.html", "/web/pair.html", "/docs", "/openapi.json", "/link.sock"):
        assert ui.get(path).status_code == 404
    offline = ui.get("/api/state", headers=READ)
    assert offline.status_code == 503 and offline.json() == {"detail": "Worker link offline"}


def test_exact_paths_payloads_and_header_boundary(ui, service):
    state = ui.get("/api/state", headers={**READ, "Cookie": "unused", "X-Extra": "test"})
    assert state.json() == {"observed": True}
    assert "set-cookie" not in state.headers and "location" not in state.headers
    method, path, headers, data = service.calls[0]
    assert (method, path, data) == ("GET", "/api/state", b"")
    assert headers["Host"] == "127.0.0.1" and headers["X-Relay-Profile"] == "atlas-owner"
    assert not {"Cookie", "X-Extra", "Idempotency-Key"} & headers.keys()
    service.status = 202
    for path, payload in [
        ("/api/link", {"nodes": ["worker-1", "worker-0"]}),
        ("/api/run", JOB),
        ("/api/release", {}),
    ]:
        key = str(uuid4())
        reply = ui.post(path, headers={**WRITE, "Idempotency-Key": key}, json=payload)
        assert reply.status_code == 202
        method, route, headers, data = service.calls[-1]
        assert (method, route, json.loads(data)) == ("POST", path, payload)
        assert headers["Idempotency-Key"] == key and headers["Content-Type"] == "application/json"
        assert headers["Host"] == "127.0.0.1" and headers["X-Relay-Profile"] == "atlas-owner"
    assert len(service.calls) == 4


def test_missing_reply_does_not_reissue_write(ui, service):
    service.lost = True
    assert ui.post("/api/run", headers=WRITE, json=JOB).status_code == 503
    service.lost = False
    assert ui.get("/api/state", headers=READ).status_code == 200
    assert [call[0] for call in service.calls] == ["POST", "GET"]
    service.status = 409
    service.reply = b'{"detail":"Stale grant"}'
    conflict = ui.post("/api/run", headers=WRITE, json=JOB)
    assert conflict.status_code == 409 and conflict.json() == {"detail": "Stale grant"}


def test_route_origin_and_profile_allowlist(ui, service):
    for path in ("/api/state?target=x", "/api/%73tate", "/api/state/", "/api/jobs"):
        assert ui.get(path, headers=READ).status_code in (403, 404)
    for headers in (
        {},
        {**READ, "Host": "localhost:8760"},
        {**READ, "Origin": "null"},
        {**READ, "Sec-Fetch-Site": "cross-site"},
        {**READ, "Authorization": "unused"},
        {**READ, "Proxy-Authorization": "unused"},
        {"X-Relay-Profile": "atlas-viewer"},
        {"X-Relay-Profile": "cedar-owner"},
        list(READ.items()) * 2,
    ):
        assert ui.get("/api/state", headers=headers).status_code == 403
    assert ui.get("/api/state", headers=WRITE).status_code == 400
    assert ui.post("/api/run", headers=READ, json=JOB).status_code == 403
    assert ui.post("/api/recover", headers=WRITE, json={}).status_code == 404
    assert ui.post("/api/state", headers=WRITE, json={}).status_code == 405
    assert ui.get("/api/release", headers=READ).status_code == 405
    assert not service.calls


@pytest.mark.parametrize(
    "path,payload",
    [
        ("/api/link", {"nodes": ["worker-0", "worker-1"]}),
        ("/api/link", {"nodes": ["worker-1"]}),
        ("/api/link", {"nodes": ["worker-1", "worker-2"]}),
        ("/api/run", {"task": "invoice"}),
        ("/api/run", {"task": "duration", "command": "unused"}),
        ("/api/release", {"nodes": ["worker-0"]}),
        ("/api/release", []),
    ],
)
def test_closed_workload_commands(ui, service, path, payload):
    assert ui.post(path, headers=WRITE, json=payload).status_code == 422
    assert not service.calls


def test_intent_and_json_guards(ui, service):
    for key in ("", uuid4().hex, "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA", "not-an-intent"):
        headers = {**WRITE, "Idempotency-Key": key}
        assert ui.post("/api/run", headers=headers, json=JOB).status_code == 400
    repeated = [*WRITE.items(), ("Idempotency-Key", str(uuid4()))]
    assert ui.post("/api/run", headers=repeated, json=JOB).status_code == 400
    assert ui.post("/api/run", headers=WRITE, content="{}").status_code == 415
    assert ui.post("/api/run", headers=WRITE, json={"task": "x" * 4096}).status_code == 413
    for payload in (b'{"task":"duration","task":"duration"}', b"invalid", b"\xff\xff"):
        headers = {**WRITE, "Content-Type": "application/json"}
        assert ui.post("/api/run", headers=headers, content=payload).status_code == 422
    assert not service.calls


def test_redirects_malformed_and_oversize_responses(ui, service, monkeypatch):
    for code in (301, 307, 502):
        service.status = code
        assert ui.get("/api/state", headers=READ).status_code == 503
    service.status = 200
    service.media_type = "text/html"
    assert ui.get("/api/state", headers=READ).status_code == 503
    service.media_type = "application/json"
    service.reply = b"invalid"
    assert ui.get("/api/state", headers=READ).status_code == 503
    service.reply = b'{"state":"longer than the test bound"}'
    monkeypatch.setattr(web, "MAX_RESPONSE", 16)
    assert ui.get("/api/state", headers=READ).status_code == 503
    assert len(service.calls) == 6


def test_reject_public_directory_and_symlink(ui, service, monkeypatch):
    web.LINK.parent.chmod(0o755)
    assert ui.get("/api/state", headers=READ).status_code == 503
    web.LINK.parent.chmod(0o700)
    other = web.LINK.with_name("other.sock")
    other.symlink_to(web.LINK)
    monkeypatch.setattr(web, "LINK", other)
    assert ui.get("/api/state", headers=READ).status_code == 503
    assert not service.calls
