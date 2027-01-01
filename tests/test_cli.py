"""Black-box process and HTTP tests for the dependency-free Fleet client."""

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import receiver
from server.app import application
from server.local import postgres

ROOT = Path(__file__).resolve().parents[1]
RID = "run_" + "1" * 32
KEY = "invoice-local-01"
RUN = ["run", "invoice", "--key", KEY]
MARKER = "private-value-must-stay-local"


class Boundary(BaseHTTPRequestHandler):
    """Forward to real Fleet when requested, or inject a single HTTP failure."""

    def do_GET(self):
        headers = dict(self.headers)
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        peer = self.server
        peer.calls.append((self.command, self.path, headers, body))
        if peer.client:
            result = peer.client.request(self.command, self.path, headers=headers, content=body)
            status, raw = result.status_code, result.content
        else:
            status, raw = peer.reply if not callable(peer.reply) else peer.reply(self.command)
        if peer.drop:
            peer.drop = False
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if status == 307:
            self.send_header("Location", "/not-fleet")
        self.end_headers()
        if peer.slow:
            for b in raw:
                try:
                    self.wfile.write(bytes([b]))
                    time.sleep(0.04)
                except OSError:
                    break
        else:
            self.wfile.write(raw)

    do_POST = do_GET

    def log_message(self, *args):
        pass


@pytest.fixture
def peer():
    with ThreadingHTTPServer(("127.0.0.1", 0), Boundary) as listener:
        listener.calls = []
        listener.reply = (500, b"")
        listener.client = None
        listener.drop = listener.slow = False
        thread = threading.Thread(target=listener.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield listener
        finally:
            listener.shutdown()
            thread.join(2)


def invoke(peer, *args, code=0, machine=True):
    # No bearer, proxy, cloud secret, or response detail may travel through the CLI.
    env = dict(
        PATH=os.environ["PATH"],
        HTTP_PROXY="http://127.0.0.1:1",
        NO_PROXY="",
        VIRTAX_API_KEY=MARKER,
        RELAY_TOKEN=MARKER,
        RELAY_PROFILE="cedar-owner",
    )
    cmd = [str(ROOT / "relay"), "--port", str(peer.server_port), *args]
    if machine:
        cmd.append("--json")
    proc = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=8)
    assert proc.returncode == code, (proc.stdout, proc.stderr)
    assert not any(MARKER in s for s in (proc.stdout, proc.stderr, str(peer.calls)))
    assert all("Authorization" not in req[2] and "Cookie" not in req[2] for req in peer.calls)
    if not machine:
        return proc
    assert len(proc.stdout.splitlines()) == 1
    if code:
        assert proc.stderr and "Traceback" not in proc.stderr
    return json.loads(proc.stdout)


def test_real_fleet_lost_creation_ack_and_replay(peer, tmp_path, monkeypatch):
    monkeypatch.delenv("RELAY_OPERATORS_FILE", raising=False)
    folder = tmp_path / "ci"
    with postgres(tmp_path / "fleet") as url, receiver.running(folder, url):
        app = application(url, fleet=True, ci_folder=folder, background=False)
        with TestClient(app) as client:
            peer.client = client
            peer.drop = True
            error = invoke(peer, *RUN, code=5)
            assert error["error"] == "ack_unknown" and error["accepted"] is None
            assert len(peer.calls) == 1
            rid = client.get("/api/jobs").json()["jobs"][0]["id"]
            replay = invoke(peer, *RUN)
            assert replay["run_id"] == rid and replay["accepted"] and replay["status"] is None
            assert replay["outcome"] == "unobserved" and replay["url"].endswith("/#/fleet/" + rid)
            assert peer.calls[0] == peer.calls[1]
            assert peer.calls[1][2]["Idempotency-Key"] == KEY
            rejected = invoke(peer, "run", "fee", "--key", KEY, code=3)
            assert rejected["accepted"] is False and "409" in rejected["message"]
            before = len(peer.calls)
            late = invoke(peer, *RUN, "--wait", "0.35", code=4)
            assert late["run_id"] == rid and late["status"] == "queued" and late["accepted"]
            assert late["error"] == "timeout" and late["url"] == replay["url"]
            assert [call[0] for call in peer.calls[before:]].count("POST") == 1
            assert len(client.get("/api/jobs").json()["jobs"]) == 1
            scheduler = app.state.fleet
            assert scheduler.tick()
            scheduler.tick()
            obs = invoke(peer, "status", rid)
            assert obs["status"] == "review" and obs["invoice"]["worker_version"] == 1
            revoked = client.post(
                f"/api/jobs/{rid}/actions",
                json={"action": "revoke"},
                headers={"Idempotency-Key": "revoke-original"},
            )
            assert revoked.status_code == 202
            assert invoke(peer, "status", rid)["policy"] == {"allowed": False, "version": 2}
            for action, expected in [("pause", "paused"), ("resume", "review")]:
                assert invoke(peer, action, rid, "--key", "original-" + action)["accepted"]
                assert scheduler.tick()
                scheduler.tick()
                command = invoke(peer, action, rid, "--key", "original-" + action, "--wait", "1")
                assert command["status"] == expected and not command["policy"]["allowed"]
            old = invoke(peer, "pause", rid, "--key", "original-pause", "--wait", "1", code=6)
            assert old["error"] == "state_changed" and old["status"] == "review"
            log = invoke(peer, "logs", rid)
            assert log["events"] == client.get("/api/jobs/" + rid).json()["events"]
            assert not log["budget"]["spent"] and not log["receipt_id"]
            assert all(r[1].startswith("/api/jobs") for r in peer.calls)
            for task in ["fee", "duration"]:
                created = invoke(peer, "run", task, "--key", "demo-job-" + task)
                for _ in range(24):
                    if not scheduler.tick():
                        break
                detail = invoke(peer, "logs", created["run_id"])
                assert (detail["task"], detail["status"]) == (task, "review")
                assert any(
                    e["kind"] == "operation" and "checkpoint" in e["detail"] for e in detail["events"]
                )
            assert all("X-Relay-Profile" not in req[2] for req in peer.calls)
            peer.client = None


@pytest.mark.parametrize("status", [401, 403, 404, 409, 422, 429])
def test_refusal_does_not_retry_or_disclose(peer, status):
    peer.reply = status, json.dumps({"detail": MARKER}).encode()
    error = invoke(peer, *RUN, code=3)
    assert str(status) in error["message"] and error["accepted"] is False
    assert len(peer.calls) == 1


@pytest.mark.parametrize(
    "status,raw",
    [
        (307, b"{}"),
        (500, b""),
        (202, b"{"),
        (202, b'{"id":null}'),
        (202, b'{"id":"lost","id":"' + RID.encode() + b'"}'),
        (202, json.dumps({"id": "run_" + "2" * 32}).encode()),
    ],
)
def test_uncertain_or_mismatched_ack_never_redirects_or_repeats(peer, status, raw):
    peer.reply = status, raw
    error = invoke(peer, "resume", RID, "--key", "resume-run1", code=5)
    assert error["error"] == "ack_unknown" and error["run_id"] == RID
    assert len(peer.calls) == 1 and peer.calls[0][1] == f"/api/jobs/{RID}/actions"


@pytest.mark.parametrize(
    "args",
    [
        ["run", "invoice"],
        ["run", "shell", "--key", KEY],
        ["run", "invoice", "--key", "relay.ui1:bad"],
        ["run", "fee", "--key", "key\nsplit"],
        ["approve", RID],
        ["publish", RID],
        ["checkpoint", RID],
        ["status", "../private"],
        ["logs", RID, "--wait", "nan"],
        ["status", RID, "--wait", "121"],
        ["resume", RID, "--key", KEY, "--wait", "0"],
        ["workspace"],
        ["pools", "--profile", "atlas-admin"],
        ["--profile", "atlas-owner", "verify"],
        ["--profile", "atlas-viewer", "status", RID, "--profile", "atlas-owner"],
        [*RUN, "--profile", "atlas-operator"],
        [*RUN, "--pool", "linux"],
        [*RUN, "--profile", "atlas-owner", "--pool", "incompatible"],
        [*RUN, "--profile", "atlas-owner", "--pool", "linux", "--pool", "cluster"],
    ],
)
def test_usage_errors_do_not_open_a_connection(peer, args):
    assert invoke(peer, *args, code=2)["error"] == "usage"
    assert not peer.calls


def fixture(state="cancelled", held=1):
    return dict(
        job=dict(
            id=RID,
            manifest={"task": "duration"},
            status=state,
            reason="review",
            stage="Review",
            receipt_id=None,
            unresolved=bool(held),
        ),
        run=dict(
            id=RID,
            task="duration",
            provider="emulator",
            budget=dict(limit=1, spent=0, held=held),
            policy=dict(version=2, allowed=False),
            receipts=[],
        ),
        events=[dict(at="2026-12-28", kind="blocked", detail="Hold")],
    )


def test_pending_vs_cancelled_unknown_no_lookup_or_refund(peer):
    peer.reply = 200, json.dumps(fixture("publishing")).encode()
    assert invoke(peer, "status", RID)["outcome"] == "pending"
    peer.reply = 200, json.dumps(fixture()).encode()
    result = invoke(peer, "logs", RID, "--wait", "1", code=6)
    assert (
        result["outcome"] == "unknown"
        and result["budget"]["held"] == 1
        and result["status"] == "cancelled"
    )
    assert result["error"] == "unknown_effect" and result["events"] == fixture()["events"]
    assert [c[:2] for c in peer.calls] == [("GET", "/api/jobs/" + RID)] * 2


def test_budget_or_identity_mismatch_is_never_a_confirmed_effect(peer):
    for field, wrong in [
        ("receipt_id", "ci_" + "2" * 32),
        ("id", "run_" + "2" * 32),
        ("unresolved", True),
    ]:
        sample = fixture("published", 0)
        sample["job"][field] = wrong
        peer.reply = 200, json.dumps(sample).encode()
        assert invoke(peer, "status", RID, code=5)["error"] == "unavailable"


def test_wait_is_bounded_even_if_server_keeps_sending_bytes(peer):
    peer.reply = 200, json.dumps(fixture()).encode()
    peer.slow = True
    start = time.monotonic()
    result = invoke(peer, "status", RID, "--wait", "0.16", code=4)
    assert time.monotonic() - start < 3
    assert result["error"] == "timeout" and result["run_id"] == RID


def test_scriptable_id_only_and_terminal_safe_text(peer):
    peer.reply = 202, json.dumps({"id": RID}).encode()
    proc = invoke(peer, *RUN, machine=False)
    assert proc.stdout == RID + "\n" and "#/fleet/" + RID in proc.stderr
    sample = fixture("blocked", 0)
    sample["events"][0]["detail"] = "hold\x1b[2J"
    peer.reply = 200, json.dumps(sample).encode()
    proc = invoke(peer, "logs", RID, machine=False, code=6)
    assert not proc.stdout and "hold" in proc.stderr and "\x1b" not in proc.stderr


def test_later_read_refusal_cannot_reverse_an_ack(peer):
    peer.reply = lambda method: (
        (202, json.dumps({"id": RID}).encode()) if method == "POST" else (401, b"")
    )
    result = invoke(peer, *RUN, "--wait", "1", code=3)
    assert result["accepted"] is True and result["run_id"] == RID
    assert result["outcome"] == "unobserved" and [r[0] for r in peer.calls] == ["POST", "GET"]


def test_archive_entry_never_contacts_fleet(peer):
    summary = invoke(peer, "verify")
    assert summary["verified"] and len(summary["checks"]) == 9
    assert not peer.calls


@pytest.mark.parametrize("priority", ["urgent", "batch"])
def test_cli_explicit_sweep_intent_and_completed_wait(peer, priority):
    data = fixture("completed", 0)
    total = 2 if priority == "urgent" else 16
    data["job"]["manifest"]["priority"] = priority
    data["job"]["intermission"] = dict(phase="released", completed=total, total=total, reason="Complete")
    peer.reply = lambda method: (
        (202, json.dumps({"id": RID}).encode()) if method == "POST" else (200, json.dumps(data).encode())
    )
    result = invoke(peer, "run", "duration", "--priority", priority, "--key", KEY, "--wait", "2")
    assert result["priority"] == priority and result["status"] == "completed"
    assert result["intermission"] == data["job"]["intermission"]
    assert [c[0] for c in peer.calls] == ["POST", "GET"]
    assert json.loads(peer.calls[0][3])["priority"] == priority
    assert peer.calls[0][2]["Idempotency-Key"] == KEY


def test_cli_does_not_offer_invoice_or_unbounded_priority(peer):
    for task, priority in (("invoice", "urgent"), ("fee", "batch"), ("duration", "root")):
        assert (
            invoke(peer, "run", task, "--priority", priority, "--key", KEY, code=2)["error"] == "usage"
        )
    assert not peer.calls


def test_workspace_rejects_mismatched_scope_or_false_pool_readings(peer):
    node = dict(id="atlas-linux-1", capacity=1, used=0, active_run_id=None)
    pool = dict(
        id="linux",
        name="Atlas Linux",
        status="ready",
        generation=1,
        last_seen="2026-12-29T00:00:00Z",
        capacity=1,
        used=0,
        active_jobs=0,
        nodes=[node],
    )
    data = dict(
        profile="atlas-owner",
        role="owner",
        tenant="atlas",
        operator_enabled=True,
        simulated=True,
        pools=[pool],
    )
    for malformed in (
        {"profile": "atlas-operator"},
        {"tenant": "cedar"},
        {"role": "operator"},
        {"simulated": 1},
        {"pools": [pool, pool]},
        {"pools": [{**pool, "used": 1}]},
        {"pools": [{**pool, "last_seen": "2026-12-29"}]},
        {"pools": [{**pool, "nodes": [{**node, "id": "cedar-linux-1"}]}]},
    ):
        peer.reply = 200, json.dumps({**data, **malformed, "extra": MARKER}).encode()
        result = invoke(peer, "pools", "--profile", "atlas-owner", code=5)
        assert result["error"] == "unavailable" and "pools" not in result


def test_scoped_poll_keeps_profile_and_rejects_wrong_placement_after_ack(peer):
    args = [
        "--profile",
        "cedar-operator",
        "run",
        "duration",
        "--key",
        KEY,
        "--pool",
        "linux",
        "--wait",
        "2",
    ]
    job = fixture("queued", 0)
    job["run"]["tenant"] = "cedar"
    job["job"]["manifest"]["pool_id"] = "linux"
    placement = dict(
        pool_id="linux", pool_name="Cedar Linux", node_id=None, generation=2, status="ready"
    )
    job["job"].update(placement=placement, actions=["pause"])
    accepted = 202, json.dumps({"id": RID}).encode()
    responses = iter([accepted, (200, json.dumps(job).encode())])
    job["job"]["status"] = "review"
    placement["node_id"] = "cedar-linux-1"
    peer.reply = lambda method: next(responses, (200, json.dumps(job).encode()))
    result = invoke(peer, *args)
    assert result["placement"] == placement and result["status"] == "review"
    assert [c[0] for c in peer.calls] == ["POST", "GET", "GET"]
    assert json.loads(peer.calls[0][3])["pool_id"] == "linux"
    assert all(c[2]["X-Relay-Profile"] == "cedar-operator" for c in peer.calls)
    assert [c[2].get("Idempotency-Key") for c in peer.calls] == [KEY, None, None]

    for change in ({"node_id": "atlas-linux-1"}, {"pool_id": "cluster"}, {"generation": True}):
        job["job"]["placement"] = {**placement, **change}
        peer.reply = lambda method: accepted if method == "POST" else (200, json.dumps(job).encode())
        result = invoke(peer, *args, code=5)
        assert result["accepted"] and result["run_id"] == RID and "placement" not in result
    job["job"]["placement"] = placement
    assert invoke(peer, "status", RID, "--profile", "cedar-viewer", code=5)["error"] == "unavailable"
    job["run"]["tenant"] = "atlas"
    assert invoke(peer, "logs", RID, "--profile", "cedar-operator", code=5)["error"] == "unavailable"
    peer.reply = lambda method: accepted if method == "POST" else (401, b"")
    revoked = invoke(peer, *args, code=3)
    assert revoked["accepted"] and "401" in revoked["message"]
    assert revoked["url"].endswith(f"/?profile=cedar-operator#/fleet/{RID}")


def test_cloud_demo_cli_workspace_replay_and_access(peer, tmp_path, monkeypatch):
    monkeypatch.delenv("RELAY_OPERATORS_FILE", raising=False)
    folder = tmp_path / "receiver"
    with postgres(tmp_path / "cloud") as url, receiver.running(folder, url):
        app = application(url, fleet=True, cloud=True, ci_folder=folder, background=False)
        with TestClient(app) as client:
            peer.client = client
            owner = ["--profile", "atlas-owner"]
            operator = ["--profile", "atlas-operator"]
            viewer = ["--profile", "atlas-viewer"]
            create = [*RUN, "--pool", "cluster"]
            assert "401" in invoke(peer, "status", RID, code=3)["message"]
            summary = invoke(peer, *owner, "workspace")
            assert summary["role"] == "owner" and summary["tenant"] == "atlas"
            assert summary["simulated"] and summary["operator_enabled"] and not summary["ready_pools"]
            assert "409" in invoke(peer, *operator, *create, code=3)["message"]
            link = client.post(
                "/api/workspace/compute",
                json=dict(action="link", pool_id="cluster", generation=0, nodes=["atlas-cluster-2"]),
                headers={"X-Relay-Profile": "atlas-owner", "Idempotency-Key": "link-cluster"},
            )
            assert link.status_code == 200
            listing = invoke(peer, "pools", *viewer)
            assert listing["url"].endswith("/?profile=atlas-viewer#/compute")
            assert listing["ready_pools"] == ["cluster"]
            assert listing["pools"][0]["nodes"][0]["id"] == "atlas-cluster-2"
            assert not invoke(peer, "pools", "--profile", "cedar-owner")["pools"]

            peer.drop = True
            assert invoke(peer, *operator, *create, code=5)["error"] == "ack_unknown"
            replay = invoke(peer, *operator, *create)
            rid = replay["run_id"]
            assert replay["pool_id"] == "cluster" and peer.calls[-1] == peer.calls[-2]
            assert replay["url"].endswith(f"/?profile=atlas-operator#/fleet/{rid}")
            assert "409" in invoke(peer, *operator, *RUN, "--pool", "linux", code=3)["message"]
            denied = invoke(peer, *viewer, *create, code=3)
            assert denied["accepted"] is False and "403" in denied["message"]
            assert (
                "403"
                in invoke(peer, *viewer, "pause", rid, "--key", "viewer-test-01", code=3)["message"]
            )
            assert "404" in invoke(peer, "status", rid, "--profile", "cedar-viewer", code=3)["message"]
            jobs = client.get("/api/jobs", headers={"X-Relay-Profile": "atlas-owner"}).json()["jobs"]
            assert [j["id"] for j in jobs] == [rid]

            scheduler = app.state.fleet
            assert scheduler.tick()
            scheduler.tick()
            detail = invoke(peer, "logs", rid, *viewer)
            assert detail["placement"]["node_id"] == "atlas-cluster-2" and not detail["actions"]
            status = invoke(peer, *viewer, "status", rid, machine=False)
            assert "read only" in status.stderr and "Awaiting an operator" in status.stderr
            for action, identity in [("pause", owner), ("resume", operator)]:
                command = invoke(peer, *identity, action, rid, "--key", "demo-cli-" + action)
                assert command["accepted"] and peer.calls[-1][2]["X-Relay-Profile"] == identity[1]
                assert scheduler.tick()
                scheduler.tick()
            revoked = client.post(
                "/api/workspace/members",
                json=dict(operator_enabled=False),
                headers={"X-Relay-Profile": "atlas-owner", "Idempotency-Key": "disable-operator"},
            )
            assert revoked.status_code == 200
            assert "401" in invoke(peer, *operator, *create, code=3)["message"]
            assert not invoke(peer, *owner, "workspace")["operator_enabled"]
            peer.client = None
