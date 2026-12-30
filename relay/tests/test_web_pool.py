"""Host end of the private BYOC trial. In-process HTTP, temporary PostgreSQL and a fake SDK."""

import hashlib
import json
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from scripts import compute_check
from server import web_pool
from server.db import DB
from server.local import postgres
from server.provider import Emulator

OWNER = {"X-Relay-Profile": "atlas-owner"}
COMPUTE = "/api/workspace/compute"
PULSE = "/api/link/pulse"
JOBS = "/api/jobs"
LINK = dict(action="link", nodes=["worker-0"], pool_id="linux", generation=0)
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
def lab(tmp_path, monkeypatch):
    with postgres(tmp_path / "host") as url:
        db = DB(url)
        sdk = Mock(endpoint="one-server:one-trial@local")
        for resource in (sdk.client.machine, sdk.client.point, sdk.client.disk):
            resource.list.return_value = []
        member = SimpleNamespace(
            name="worker-0",
            kind="worker",
            at="127.0.0.1",
            has=SimpleNamespace(architecture="x86-64"),
            cpus=4,
            memory_total=8 << 30,
            memory_in_use=1 << 30,
            membership="serving",
            health="alive",
            placement="included",
        )
        report = Mock(
            return_value=(
                [{"ok": True}],
                SimpleNamespace(build=compute_check.CLUSTER_BUILD, rules=10),
                SimpleNamespace(members=[member]),
                SimpleNamespace(volumes=[SimpleNamespace(size=30 << 30, used=1 << 30)], reserve=0),
            )
        )
        monkeypatch.setattr(compute_check, "cluster_report", report)
        monkeypatch.setattr("server.native._require_local_address", lambda _: None)

        def apply(kind, oid, args, *, recover, record=None):
            # Real SDK inspection reads live state. Do not cache a prior emulator inspection.
            if kind == "inspect":
                oid = uuid.uuid4().hex
            result = Emulator(db).apply(kind, oid, args, recover=recover)
            if result.get("worker_id"):
                result["worker_id"] = "worker-0"
            if kind in ("start", "fork"):
                result["disk_id"] = "fixture-" + result["machine_id"]
            if kind == "checkpoint":
                return {"point_id": result["point_id"]}
            return result

        sdk.apply.side_effect = apply
        pool = web_pool.BrowserPool(sdk, "worker-0", "one-trial")
        trial = web_pool.WebTrial(db, pool, tmp_path)
        app = web_pool.application(trial, background=False)
        with TestClient(app, base_url="http://127.0.0.1", headers=OWNER) as client:
            yield client, trial, member


def key():
    return "relay.ui1:atlas:owner:" + str(uuid.uuid4())


def send(client, path, body, expected=200, intent=None):
    response = client.post(path, headers={"Idempotency-Key": intent or key()}, json=body)
    assert response.status_code == expected, response.text
    return response.json()


def age(trial, seconds):
    # Advance only the test ledger's last-seen age, never wait for a real network timeout.
    with trial.db.connect() as db:
        db.execute(
            "UPDATE compute_pools SET last_seen=clock_timestamp()-%s*interval '1 second'", (seconds,)
        )
    return trial.pool()["last_seen"]


def test_host_identity_consent_and_single_bounded_job(lab):
    client, trial, _ = lab
    for headers in (
        {"Host": "localhost"},
        {"X-Relay-Profile": "cedar-owner"},
        {"X-Relay-Profile": "atlas-operator"},
        {"Cookie": "unused"},
        {"Authorization": "unused"},
    ):
        assert client.get(JOBS, headers=headers).status_code == 403
    assert client.get(JOBS + "?tenant=atlas").status_code == 403
    assert client.post(PULSE, json={"node": "worker-0"}).status_code == 400
    assert client.post(COMPUTE, json=LINK).status_code == 400
    send(client, COMPUTE, LINK, 400, key().replace("atlas", "cedar"))
    send(client, COMPUTE, dict(LINK, nodes=["worker-1"]), 409)
    send(client, COMPUTE, dict(LINK, generation=1), 409)
    send(client, JOBS, JOB, 409)
    assert client.get("/api/workspace").json()["pools"] == []
    consent = key()
    linked = send(client, COMPUTE, LINK, intent=consent)
    assert send(client, COMPUTE, LINK, intent=consent) == linked
    assert linked["pools"][0]["generation"] == 1
    send(client, COMPUTE, dict(action="disconnect", pool_id="linux", generation=1), 409, consent)
    for change in (
        dict(title="Other"),
        dict(deadline_seconds=300),
        dict(task="invoice"),
        dict(pool_generation=2),
        dict(priority="urgent"),
    ):
        send(client, JOBS, dict(JOB, **change), 409)
    send(client, JOBS, dict(JOB, command="unsupported"), 422)
    intent = key()
    rid = send(client, JOBS, JOB, 202, intent)["id"]
    assert send(client, JOBS, JOB, 202, intent)["id"] == rid
    send(client, JOBS, JOB, 409)
    for action in ("revoke", "grant", "cleanup"):
        send(client, f"{JOBS}/{rid}/actions", dict(action=action), 409)
    assert [job["id"] for job in client.get(JOBS).json()["jobs"]] == [rid]
    assert client.get(f"/api/runs/{rid}/artifact").status_code == 404
    trial.link.adapter.apply.assert_not_called()
    trial.failed = True
    assert client.post(PULSE, json={}).status_code == 503


def test_only_successful_browser_and_sdk_heartbeat_renews_a_current_grant(lab):
    client, trial, member = lab
    send(client, COMPUTE, LINK)
    send(client, JOBS, JOB, 202)
    seen = age(trial, web_pool.PULSE_GRACE + 1)
    assert client.get(JOBS).status_code == 200
    trial.step()
    assert trial.pool()["last_seen"] == seen
    trial.link.adapter.apply.assert_not_called()
    member.name = "different-worker"
    assert client.post(PULSE, json={}).status_code == 409
    assert trial.pool()["last_seen"] == seen and trial.link.last_good is None
    member.name = "worker-0"
    assert client.post(PULSE, json={}).status_code == 200
    assert trial.pool()["last_seen"] > seen
    trial.step()
    assert trial.saved["first"]["branches"][0]["machine_id"]
    seen = age(trial, web_pool.PULSE_GRACE + 1)
    trial.link.hold_until = 0
    trial.step()
    assert trial.link.trail[-1]["kind"] == "silent"
    assert trial.pool()["last_seen"] == seen
    disconnect = dict(action="disconnect", pool_id="linux", generation=1)
    send(client, COMPUTE, disconnect)
    client.post(PULSE, json={}).raise_for_status()
    trial.step()
    assert trial.pool()["last_seen"] == seen and trial.pool()["status"] == "disconnected"
    send(client, COMPUTE, dict(disconnect, action="unlink", generation=2), 409)
    assert sum(e["kind"] == "dispatch" for e in trial.history()) == 1


def test_stale_lease_needs_verified_same_guest_and_explicit_reconnect(lab):
    client, trial, _ = lab
    send(client, COMPUTE, LINK)
    rid = send(client, JOBS, JOB, 202)["id"]
    url = f"{JOBS}/{rid}"
    trial.step()
    (main,) = client.get(url).json()["run"]["branches"]
    reconnect = dict(action="reconnect", pool_id="linux", generation=1)
    send(client, COMPUTE, reconnect, 409)
    trial.link.hold_until = 0
    seen = age(trial, 48)
    client.post(PULSE, json={}).raise_for_status()
    trial.step()
    assert trial.link.trail[-1]["kind"] == "stale"
    assert trial.pool()["last_seen"] == seen
    assert client.get(url).json()["job"]["placement"]["status"] == "stale"
    send(client, url + "/actions", dict(action="pause"), 409)
    send(client, COMPUTE, dict(reconnect, generation=0), 409)
    adapter = trial.link.adapter
    normal = adapter.apply.side_effect
    for wrong in (
        dict(worker_id="worker-1", state=main["state"]),
        dict(worker_id="worker-0", state=dict(main["state"], sha256="0" * 64)),
    ):
        adapter.apply.side_effect = [wrong]
        send(client, COMPUTE, reconnect, 409)
        assert trial.pool()["status"] == "stale" and trial.pool()["generation"] == 1
        assert "witness" not in trial.saved
    adapter.apply.side_effect = normal
    intent = key()
    linked = send(client, COMPUTE, reconnect, intent=intent)
    assert send(client, COMPUTE, reconnect, intent=intent) == linked
    assert linked["pools"][0]["generation"] == 2
    assert trial.saved["witness"]["machine_id"] == main["machine_id"]
    assert trial.saved["witness"]["state"] == main["state"]
    assert [e["dispatches"] for e in trial.link.trail if e["kind"] in ("stale", "reconnected")] == [1, 1]
    for _ in range(14):
        client.post(PULSE, json={}).raise_for_status()
        trial.step()
        if "reviewed" in trial.saved:
            break
    reviewed = client.get(url).json()
    assert reviewed["run"]["id"] == rid and reviewed["job"]["status"] == "review"
    assert sum(call.args[0] == "start" for call in adapter.apply.call_args_list) == 1
    best = next(b for b in reviewed["run"]["branches"] if b["name"] == "candidate-b")
    select = dict(
        action="select",
        branch_id=best["id"],
        generation=best["generation"],
        artifact_sha256=best["state"]["sha256"],
    )
    send(client, url + "/actions", select, 202)
    trial.step()
    artifact = client.get(f"/api/runs/{rid}/artifact")
    assert artifact.status_code == 200
    assert hashlib.sha256(artifact.content).hexdigest() == select["artifact_sha256"]
    send(client, url + "/actions", dict(action="cancel"), 202)
    for _ in range(10):
        client.post(PULSE, json={}).raise_for_status()
        trial.step()
        if "cancelled" in trial.saved:
            break
    assert all(item["destroyed"] for item in trial.read()["resources"])
    send(client, COMPUTE, dict(reconnect, action="disconnect", generation=2))
    send(client, COMPUTE, dict(reconnect, action="unlink", generation=3))
    report = json.loads((trial.directory / "web.json").read_text())
    assert report["pool"]["status"] == "unlinked" and report["cancelled"]
