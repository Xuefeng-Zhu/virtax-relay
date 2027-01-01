"""Exercise the bounded native arm using SDK doubles, real compressor and a private socket."""

import socketserver
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from uuid import uuid4

import pytest
import virtax
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from scripts import priority_service as service
from scripts import priority_web as bridge

pytest_plugins = ("test_intermission_native",)
OWNER = {"X-Relay-Profile": "atlas-owner"}
INTENT = {**OWNER, "Idempotency-Key": str(uuid4())}
BODY = {"task": "intermission"}


@pytest.fixture
def session(lab, tmp_path):
    return service.Session(tmp_path, "unit-only")


@pytest.fixture
def client(session):
    with TestClient(service.application(session), base_url="http://127.0.0.1") as client:
        yield client


def test_end_to_end_and_no_replay(client, session, lab, tmp_path):
    def start():
        return client.post("/api/run", headers=INTENT, json=BODY)

    info = client.get("/api/state", headers=OWNER).json()
    assert info["stage"] == "ready" and info["run_id"] is None
    assert info["worker"]["memory_mib"] == 8192
    assert not lab.client.disk.from_image.called
    first = start()
    assert first.status_code == 202 and first.json()["stage"] == "queued"
    run = first.json()["run_id"]
    assert start().json() == first.json()
    session.dispatch()
    session.dispatch()
    report = client.get("/api/state", headers=OWNER).json()
    assert start().json() == report
    assert report["stage"] == "complete" and report["run_id"] == run, report
    assert report["continuity_verified"] and report["cleanup_verified"]
    assert report["progress_mib"] == report["total_mib"]
    assert report["metrics"]["replayed_mib"] == 0
    assert report["metrics"]["urgent_result_ms"] > report["metrics"]["release_confirmed_ms"]
    assert [row["kind"] for row in report["events"]] == [
        "queued",
        "running",
        "batch",
        "marker",
        "urgent_request",
        "hibernating",
        "hibernated",
        "urgent",
        "urgent_result",
        "waking",
        "resumed",
        "finished",
        "cleanup",
        "complete",
    ]
    assert not lab.machines and not lab.disks and not lab.jobs
    persisted = service.Session(tmp_path, "unit-only")
    assert persisted.submit(INTENT["Idempotency-Key"]) == report
    persisted.dispatch()
    with pytest.raises(HTTPException, match="409"):
        persisted.submit(str(uuid4()))
    assert lab.client.machine.create.call_count == 2
    assert lab.client.machine.wake.call_count == 1
    assert "DO-NOT-EXPOSE" not in str(report)
    for path in tmp_path.glob("*.json"):
        assert "DO-NOT-EXPOSE" not in path.read_text()
        assert not (path.stat().st_mode & 0o077)


def test_racing_intents_admit_one_only(session, lab):
    def submit(key):
        try:
            return session.submit(key)["run_id"]
        except HTTPException as exc:
            assert exc.status_code == 409
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(submit, [str(uuid4()) for _ in range(12)]))
    assert len([r for r in results if r]) == 1
    assert not lab.client.machine.create.called
    session.dispatch()
    assert lab.client.machine.create.call_count == 2


@pytest.mark.parametrize("partial", [False, True])
def test_crash_after_intent_requires_review(session, lab, tmp_path, partial):
    key = str(uuid4())
    original = session.submit(key)["run_id"]
    if partial:
        (tmp_path / "intent.json").write_text("{")
    other = service.Session(tmp_path, "unit-only")
    assert other.read()["stage"] == "blocked"
    if not partial:
        assert other.submit(key)["run_id"] == original
    with pytest.raises(HTTPException, match="409"):
        other.submit(str(uuid4()))
    other.dispatch()
    lab.client.disk.from_image.assert_not_called()


def test_preflight_fails_closed_on_wrong_installation_or_busy_worker(lab, tmp_path):
    with pytest.raises(service.trial.ReviewRequired, match="wrong_installation"):
        service.Session(tmp_path, "wrong")
    lab.node.memory_given = 1
    session = service.Session(tmp_path, "unit-only")
    assert session.read()["stage"] == "blocked"
    with pytest.raises(HTTPException, match="409"):
        session.submit(str(uuid4()))
    lab.client.disk.from_image.assert_not_called()


def test_host_changed_between_readiness_and_dispatch(session, lab):
    session.submit(str(uuid4()))
    lab.node.name = "replacement"
    session.dispatch()
    assert session.read()["stage"] == "blocked"
    assert "worker_inventory_changed" in session.read()["error"]
    lab.client.disk.from_image.assert_not_called()


def test_lost_hibernate_response_reconciles_once(session, lab):
    hibernate = lab.client.machine.hibernate
    real = hibernate.side_effect

    def lost(*args, **kwargs):
        real(*args, **kwargs)
        raise virtax.Unavailable(virtax.ConnectionLost(), "DO-NOT-EXPOSE")

    hibernate.side_effect = lost
    session.submit(str(uuid4()))
    session.dispatch()
    assert session.read()["stage"] == "complete"
    assert session.read()["cleanup_verified"]
    hibernate.assert_called_once()


def test_cleanup_error_never_looks_successful(session, lab):
    lab.client.machine.remove.side_effect = RuntimeError("DO-NOT-EXPOSE")
    session.submit(str(uuid4()))
    session.dispatch()
    state = session.read()
    assert state["stage"] == "blocked" and not state["cleanup_verified"]
    assert "DO-NOT-EXPOSE" not in str(state)
    assert state["metrics"] is None
    with pytest.raises(HTTPException, match="409"):
        session.submit(str(uuid4()))


@pytest.mark.parametrize(
    "path,headers,body,status",
    [
        ("/api/run", {}, BODY, 403),
        ("/api/run", OWNER, BODY, 400),
        ("/api/run", {**INTENT, "Idempotency-Key": "again"}, BODY, 400),
        ("/api/run", {**INTENT, "X-Relay-Profile": "cedar-owner"}, BODY, 403),
        ("/api/run", {**INTENT, "Host": "elsewhere"}, BODY, 403),
        ("/api/run", {**INTENT, "Cookie": "ignored"}, BODY, 403),
        ("/api/run", {**INTENT, "Content-Encoding": "gzip"}, BODY, 400),
        ("/api/run", {**INTENT, "Content-Type": "text/plain"}, BODY, 415),
        ("/api/run", INTENT, {**BODY, "command": "custom"}, 422),
        ("/api/run", INTENT, {"task": "other"}, 422),
        ("/api/run", INTENT, {"task": "x" * 4096}, 413),
        ("/api/run?x=y", INTENT, BODY, 403),
        ("/api/other", INTENT, BODY, 404),
    ],
)
def test_owner_only_boundaries(client, session, path, headers, body, status):
    assert client.post(path, headers=headers, json=body).status_code == status
    assert session.read()["stage"] == "ready"


@pytest.fixture
def link(monkeypatch):
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def api(request: Request, path: str):
        return await bridge.endpoint(request, "/" + path)

    with tempfile.TemporaryDirectory(prefix="pri-") as folder:
        monkeypatch.setattr(bridge, "LINK", Path(folder).resolve() / "link.sock")
        with TestClient(app) as client:
            yield client


def test_validate_before_opening_socket(link):
    reply = link.get("/api/state", headers=OWNER)
    assert reply.status_code == 503 and reply.json() == {"detail": "Worker link offline"}
    assert link.get("/api/state", headers=INTENT).status_code == 400
    assert link.get("/api/run", headers=OWNER).status_code == 404
    assert link.post("/api/state", headers=INTENT, json=BODY).status_code == 404
    assert link.post("/api/run", headers=INTENT, json={**BODY, "extra": 1}).status_code == 422
    assert (
        link.post(
            "/api/run",
            headers={**INTENT, "Content-Type": "application/json"},
            content='{"task":"intermission","task":"intermission"}',
        ).status_code
        == 422
    )


def test_private_transport_and_lost_reply(link, client, session, lab):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            headers = dict(self.headers)
            calls.append((self.command, self.path, headers))
            result = client.request(self.command, self.path, headers=headers, content=body)
            if self.command == "POST":
                self.close_connection = True
                return
            self.send_response(result.status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(result.content)))
            self.send_header("Set-Cookie", "ignored")
            self.end_headers()
            self.wfile.write(result.content)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    with socketserver.UnixStreamServer(str(bridge.LINK), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            assert link.get("/api/state", headers=OWNER).json()["stage"] == "ready"
            reply = link.post("/api/run", headers={**INTENT, "X-Extra": "test"}, json=BODY)
            assert reply.status_code == 503
            assert session.read()["stage"] == "queued"
            session.dispatch()
            fresh = link.get("/api/state", headers=OWNER)
            assert "set-cookie" not in fresh.headers and fresh.json()["stage"] == "complete"
            assert len(calls) == 3 and not any("X-Extra" in h for _, _, h in calls)
            assert lab.client.machine.create.call_count == 2
            bridge.LINK.parent.chmod(0o755)
            assert link.get("/api/state", headers=OWNER).status_code == 503
            assert len(calls) == 3
        finally:
            server.shutdown()
            thread.join(2)


def test_service_loop_through_real_uds(link, session, lab, monkeypatch):
    # The SDK's deadlines need the main thread, with Uvicorn and the browser
    # caller operating concurrently. Run the actual host listener until done.
    folder = bridge.LINK.parent
    monkeypatch.setattr(bridge, "LINK", folder / "fleet.sock")
    server = service.uvicorn.Server(
        service.uvicorn.Config(
            service.application(session),
            ws="none",
            access_log=False,
            proxy_headers=False,
            log_level="warning",
        )
    )
    monkeypatch.setattr(service.uvicorn, "Server", lambda config: server)

    def visit():
        try:
            limit = time.monotonic() + 15
            while not server.started and time.monotonic() < limit:
                time.sleep(0.01)
            assert server.started
            assert link.get("/api/state", headers=OWNER).json()["stage"] == "ready"
            reply = link.post("/api/run", headers=INTENT, json=BODY)
            assert reply.status_code == 202 and reply.json()["stage"] == "queued"
            while time.monotonic() < limit:
                state = link.get("/api/state", headers=OWNER).json()
                if state["stage"] == "complete":
                    return state
                time.sleep(0.02)
            pytest.fail("Expected a completed task")
        finally:
            server.should_exit = True

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(visit)
        service.serve(folder, session)
        assert first.result()["cleanup_verified"]
    assert not bridge.LINK.exists()
    assert lab.client.machine.create.call_count == 2
