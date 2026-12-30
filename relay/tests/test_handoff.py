"""Local Fleet gateway approvals against a real WebTrial with a fixture SDK."""

import copy
import io
import json
import zipfile

import pytest
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient
from test_fleet_links import BASE, PORT, READ
from test_web_pool import COMPUTE, JOB, JOBS, LINK, PULSE, age, key, send
from test_web_pool import lab as lab

from scripts import byoc_web, fleet_links, handoff
from server.app import application
from server.local import postgres

PREFIX = "/connect/single"
WRITE = {**READ, "Origin": BASE}


def write(bridge, path, binding, intent=None):
    return bridge.post(path, json=binding, headers={**WRITE, "Idempotency-Key": intent or key()})


def export(bridge, path, approval):
    return bridge.get(path + "/export", headers={**READ, "X-Relay-Approval": approval})


def select_fixture(worker, trial):
    send(worker, COMPUTE, LINK)
    rid = send(worker, JOBS, JOB, 202)["id"]
    for _ in range(18):
        trial.link.hold_until = 0
        worker.post(PULSE, json={}).raise_for_status()
        trial.step()
        if "reviewed" in trial.saved:
            break
    branch = next(b for b in trial.saved["reviewed"]["branches"] if b["name"] == "candidate-b")
    send(
        worker,
        f"{JOBS}/{rid}/actions",
        dict(
            action="select",
            branch_id=branch["id"],
            generation=branch["generation"],
            artifact_sha256=branch["state"]["sha256"],
        ),
        202,
    )
    for _ in range(3):
        trial.step()
        if "selected" in trial.saved:
            break
    assert "selected" in trial.saved
    return rid


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    # A separate local PG instance, never the worker's store.
    dist = tmp_path / "web/dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text('<html lang="en"></html>')
    monkeypatch.setattr(fleet_links, "ROOT", tmp_path)
    monkeypatch.setattr(byoc_web, "WEB", dist)
    monkeypatch.delenv("RELAY_OPERATORS_FILE", raising=False)
    with postgres(tmp_path / "local") as url:

        def open_bridge():
            app = application(url, fleet=True, background=False, ci_folder=tmp_path / "unused-ci")
            return TestClient(fleet_links.application(app, PORT, ["single"]), base_url=BASE)

        yield open_bridge


def test_native_job_local_review_and_repeated_export(lab, bridge, monkeypatch):
    worker, trial, _ = lab
    rid = select_fixture(worker, trial)
    path = f"{PREFIX}/api/jobs/{rid}/handoff"
    seen = []

    def forward(method, route, data, intent):
        assert (method, data, intent) == ("GET", None, None)
        seen.append(route)
        result = worker.get(route)
        return Response(result.content, status_code=result.status_code)

    monkeypatch.setattr(byoc_web, "forward", forward)
    intent = key()
    with bridge() as client:
        initial = client.get(path, headers=READ)
        assert initial.status_code == 200, initial.text
        state = initial.json()
        assert state["approval"] is None
        assert export(client, path, "handoff_" + "1" * 32).status_code == 409
        binding = state["binding"]
        assert binding["run_id"] == rid
        for field, invalid in (
            ("artifact_sha256", "0" * 64),
            ("generation", 2),
            ("policy_version", 2),
            ("pool_generation", 2),
            ("branch_id", "br_" + "1" * 32),
            ("run_id", "run_" + "1" * 32),
        ):
            assert write(client, path, dict(binding, **{field: invalid})).status_code == 409
        assert client.get(path, headers=READ).json() == state
        response = write(client, path, binding, intent)
        assert response.status_code == 200, response.text
        decision = response.json()
        assert decision["approval"]["actor"] == "atlas-owner"
        assert decision["binding"] == binding
        assert (
            write(client, path, binding, intent).json()
            == write(client, path, binding).json()
            == decision
        )
        approval = decision["approval"]["id"]
        artifact = client.get(f"{PREFIX}/api/runs/{rid}/artifact", headers=READ)
        assert artifact.content == trial.read()["selected"]["source"].encode()
        archive = export(client, path, approval)
        assert archive.status_code == 200 and archive.headers["content-type"] == "application/zip"
        assert archive.headers["cache-control"] == "no-store"
        with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
            assert bundle.namelist() == ["duration.py", "approval.json"]
            assert bundle.read("duration.py") == artifact.content
            report = json.loads(bundle.read("approval.json"))
            assert report["approval"] == decision["approval"] and report["binding"] == binding
            assert report["scope"] == "local-handoff" and report["published"] is False
    with bridge() as restarted:
        assert restarted.get(path, headers=READ).json() == decision
        assert export(restarted, path, approval).content == archive.content
        assert export(restarted, path, "handoff_" + "2" * 32).status_code == 409
        age(trial, handoff.PULSE_GRACE + 1)
        assert write(restarted, path, binding, intent).status_code == 409
        assert export(restarted, path, approval).status_code == 409
        worker.post(PULSE, json={}).raise_for_status()
        send(worker, COMPUTE, dict(action="disconnect", pool_id="linux", generation=1))
        assert export(restarted, path, approval).status_code == 409
    assert set(seen) == {f"/api/runs/{rid}/artifact", "/api/workspace", f"/api/jobs/{rid}"}
    assert not trial.read()["receipts"]


def test_recheck_worker_and_api_boundaries(lab, bridge, monkeypatch):
    worker, trial, _ = lab
    rid = select_fixture(worker, trial)
    path = f"{PREFIX}/api/jobs/{rid}/handoff"
    detail_path = f"/api/jobs/{rid}"
    source_path = f"/api/runs/{rid}/artifact"
    fresh = {
        source_path: worker.get(source_path).content,
        "/api/workspace": worker.get("/api/workspace").json(),
        detail_path: worker.get(detail_path).json(),
    }
    seen = []
    observed = copy.deepcopy(fresh)

    def forward(method, route, data, intent):
        assert (method, data, intent) == ("GET", None, None)
        seen.append(route)
        if route not in observed:
            return Response(status_code=503)
        if route == source_path:
            return Response(observed[route])
        return JSONResponse(observed[route])

    monkeypatch.setattr(byoc_web, "forward", forward)
    with bridge() as client:
        headers = {**WRITE, "Idempotency-Key": key()}
        for change in (
            {"Origin": "null"},
            {"X-Relay-Profile": "atlas-operator"},
            {"X-Relay-Profile": "cedar-owner"},
            {"Cookie": "unused"},
        ):
            assert client.post(path, json={}, headers={**headers, **change}).status_code == 403
        for other in ("priority", "pair"):
            assert client.get(path.replace("single", other), headers=READ).status_code == 403
        assert client.post(path + "/export", headers=headers, json={}).status_code == 403
        assert client.get(path + "/export", headers=READ).status_code == 400
        assert client.get(path + "?extra=1", headers=READ).status_code == 403
        assert client.post(path, headers=WRITE, json={}).status_code == 400
        assert write(client, path, {"extra": "x" * 5000}).status_code == 400
        assert not seen
        binding = client.get(path, headers=READ).json()["binding"]
        for malformed in (dict(binding, generation=True), dict(binding, command="ignored")):
            assert write(client, path, malformed).status_code == 400
        duplicate = json.dumps(binding)[:-1] + ', "generation":1}'
        assert (
            client.post(
                path, headers={**headers, "Content-Type": "application/json"}, content=duplicate
            ).status_code
            == 400
        )
        intent = key()
        approval = write(client, path, binding, intent).json()["approval"]["id"]
        for mutator in (
            lambda data: data[detail_path]["run"]["policy"].update(allowed=False),
            lambda data: data[detail_path]["run"].update(provider="emulator"),
            lambda data: data[detail_path]["run"].update(deadline_at="2020-01-01T00:00:00Z"),
            lambda data: data[detail_path]["run"]["selected"].update(generation=2),
            lambda data: data[detail_path]["run"]["branches"][-1]["state"].update(tests=[]),
            lambda data: data[detail_path]["run"].update(resources=[]),
            lambda data: data[detail_path]["run"]["operations"][-1].update(status="review"),
            lambda data: data[detail_path]["run"]["operations"][-1]["params"].update(generation=2),
            lambda data: data[detail_path]["job"]["manifest"].update(model="recorded"),
            lambda data: data[detail_path]["job"].update(status="cancelled"),
            lambda data: data["/api/workspace"].update(simulated=True),
            lambda data: data["/api/workspace"]["pools"][0].update(generation=2),
            lambda data: data["/api/workspace"]["pools"][0].update(nodes=[]),
            lambda data: data.update({source_path: b"unexpected"}),
        ):
            observed = copy.deepcopy(fresh)
            mutator(observed)
            assert export(client, path, approval).status_code == 409
            assert write(client, path, binding, intent).status_code == 409
        observed = copy.deepcopy(fresh)
        observed[detail_path]["run"]["policy"]["version"] += 1
        observed[detail_path]["job"]["placement"]["generation"] += 1
        observed["/api/workspace"]["pools"][0]["generation"] += 1
        updated = client.get(path, headers=READ).json()
        assert updated["approval"] is None
        assert export(client, path, approval).status_code == 409
        assert write(client, path, binding, intent).status_code == 409
        assert write(client, path, updated["binding"], intent).status_code == 409
        assert write(client, path, updated["binding"]).json()["approval"]["id"] != approval
        observed.clear()
        assert export(client, path, approval).status_code == 503
        assert write(client, path, binding).status_code == 503
