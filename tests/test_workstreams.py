"""End-to-end ledger decisions in the local fork lane. Never call a live model or SDK."""

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event
from uuid import uuid4
from zipfile import ZipFile

import pytest
import test_cloud
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from scripts import verify_workstream
from server import line_runtime
from server.app import application

directory = test_cloud.directory
cloud = test_cloud.cloud
ROOT = "/api/workstreams"
EXAMPLES = [
    {"input": "2 fortnights", "expected": 2419200000},
    {"input": "-0.5fn", "expected": -604800000},
    {"input": "2ftn", "expected": 2419200000},
]
SPEC = dict(examples=EXAMPLES, repair=True, pool_id="cluster", pool_generation=1)


@pytest.fixture
def line(cloud):
    cloud.query("TRUNCATE ws_lines,ws_actions")
    cloud.link()
    return cloud


def token(q, role="owner"):
    tenant, name = q.auth[role]["X-Relay-Profile"].split("-")
    return f"relay.ui1:{tenant}:{name}:{uuid4()}"


def post(q, path, data, *, role="owner", key=None, expect=(200, 201, 202), origin="http://testserver"):
    headers = q.auth[role] | {"Idempotency-Key": key or token(q, role), "Origin": origin}
    response = q.client.post(ROOT + path, headers=headers, json=data)
    assert response.status_code in expect, response.text
    return response.json()


def get(q, path="", role="owner", expect=200):
    response = q.client.get(ROOT + path, headers=q.auth[role])
    assert response.status_code == expect, response.text
    return response


def ledger(q, path):
    """Check the underlying spend even when a view strips internal accounting fields."""
    [row] = q.query("SELECT data FROM ws_lines WHERE tenant='atlas' AND id=%s", path[1:])
    return row["data"]["versions"][-1]


def create(q, **changes):
    stream = post(q, "", SPEC | changes, role="red")
    assert re.fullmatch("ws_[0-9a-f]{32}", stream["id"])
    return "/" + stream["id"], binding(stream)


def binding(stream):
    version = stream["versions"][-1]
    assert version["number"] == stream["version"] == len(stream["versions"])
    return dict(version=stream["version"], digest=version["digest"])


def approved(q, **changes):
    path, ref = create(q, **changes)
    stream = post(q, path + "/approve", ref)
    assert binding(stream) == ref
    current = stream["versions"][-1]
    assert current["stage"] == "approved" and current["run_id"] is None
    return path, ref


def evaluate(q, path, ref, role="owner"):
    queued = post(q, path + "/run", ref, role=role, expect=(202,))["versions"][-1]
    assert queued["stage"] == "queued" and queued["spent"] == 0
    assert q.tick()
    result = get(q, path).json()
    assert queued["run_id"] == result["versions"][-1]["run_id"]
    assert not q.tick()
    return result


def test_authority_is_not_supplied_by_the_request(line):
    q = line
    assert q.client.get(ROOT).status_code == 401
    post(q, "", SPEC, role="read", expect=(403,))
    post(q, "", SPEC, origin="https://example.invalid", expect=(403,))
    post(q, "", SPEC, key=token(q, "other"), expect=(401, 403, 422))
    post(q, "", SPEC, key=token(q, "red"), expect=(401, 403, 422))
    post(q, "", SPEC, key=uuid4().hex, expect=(401, 403, 422))
    assert get(q).json()["items"] == []
    path, ref = create(q)
    for role in ("red", "read"):
        post(q, path + "/approve", ref, role=role, expect=(403,))
    post(q, path + "/revise", SPEC | ref, role="read", expect=(403,))
    post(q, path + "/run", ref, role="red", expect=(409,))
    assert get(q, path, "read").json()["versions"][-1]["stage"] == "review"


def test_input_contract_cannot_replace_the_fixed_project(line):
    q = line
    for invalid in (
        dict(examples=EXAMPLES[:1]),
        dict(examples=EXAMPLES * 2),
        dict(examples=[*EXAMPLES[:2], EXAMPLES[-1] | {"expected": True}]),
        dict(examples=[*EXAMPLES[:2], EXAMPLES[-1] | {"input": "2 minutes"}]),
        dict(repair=1),
        dict(repo="some/other"),
        dict(pool_generation=True),
        dict(stage="approved"),
        dict(command="unsupported"),
    ):
        post(q, "", SPEC | invalid, expect=(422,))
    assert not get(q).json()["items"]


def test_different_workspaces_are_disjoint_even_with_the_same_grant_name(line):
    q = line
    q.link("other")
    path, ref = create(q)
    cedar = post(q, "", SPEC, role="other")
    assert path[1:] not in get(q, role="other").text
    assert cedar["id"] not in get(q).text
    get(q, path, "other", 404)
    post(q, path + "/approve", ref, role="other", expect=(404,))
    assert get(q, path, "read").json()["versions"][-1]["approved_by"] is None


def test_concurrent_creation_is_scoped_to_a_single_intent(line):
    q = line
    key = token(q)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: post(q, "", SPEC, key=key), range(2))
    assert first["id"] == second["id"]
    assert len(get(q).json()["items"]) == 1
    post(q, "", SPEC | dict(repair=False), key=key, expect=(409,))
    post(q, f"/{first['id']}/approve", binding(first), key=key, expect=(409,))


def test_approval_does_not_follow_a_revised_spec(line):
    q = line
    path, ref = create(q)
    post(q, path + "/approve", ref | {"digest": "0" * 64}, expect=(409,))
    post(q, path + "/approve", ref)
    revised = post(q, path + "/revise", SPEC | ref | {"repair": False}, role="red")
    old, current = revised["versions"]
    assert old["digest"] == ref["digest"] != current["digest"]
    assert old["stage"] == "superseded" and current["stage"] == "review"
    assert current["approved_by"] is None and current["report"] is None
    post(q, path + "/approve", ref, expect=(409,))
    post(q, path + "/run", ref, expect=(409,))
    post(q, path + "/run", binding(revised), expect=(409,))
    assert get(q, path).json() == revised


def test_reconnect_requires_new_version_and_review(line):
    q = line
    post(q, "", SPEC | {"pool_generation": 2}, expect=(409,))
    path, ref = approved(q)
    q.configure(action="disconnect", pool_id="cluster", generation=1)
    post(q, path + "/run", ref, expect=(409,))
    q.configure(action="reconnect", pool_id="cluster", generation=2)
    post(q, path + "/run", ref, expect=(409,))
    stream = post(q, path + "/revise", SPEC | ref | dict(pool_generation=3))
    assert stream["versions"][-1]["stage"] == "review"
    post(q, path + "/run", binding(stream), expect=(409,))
    post(q, path + "/approve", binding(stream))


def test_bounded_attempts_and_verified_selection_survive_a_new_spec(line):
    q = line
    path, ref = approved(q)
    run = evaluate(q, path, ref, role="red")["versions"][-1]
    assert run["stage"] == "tested" and run["selection"] is None
    account = ledger(q, path)
    assert account["spent"] == account["budget"] == 3
    assert account["reservations"] == [["A", 1], ["B", 1], ["B", 2]]
    report = run["report"]
    assert report["mode"] == "local-fork"
    proof = report["proof"]
    assert proof["isolated"] and proof["marker"] != proof["cold_marker"]
    results = {b["name"]: b for b in proof["branches"]}
    assert set(results) == {"A", "B", "cold"}
    assert len({branch["pid"] for branch in proof["branches"]}) == 3
    assert results["A"]["marker"] == results["B"]["marker"] == proof["marker"]
    assert results["cold"]["marker"] == proof["cold_marker"]
    assert [results[k]["seq"] for k in ("A", "B", "cold")] == [1, 2, 0]
    branches = {b["name"]: b["attempts"] for b in report["branches"]}
    (a,) = branches["A"]
    first, final = branches["B"]
    assert not a["passed"] and not first["passed"] and final["passed"]
    for attempt, value in ((a, None), (first, None), (final, 2419200000)):
        case = next(c for c in attempt["checks"] if c["input"] == "2ftn")
        assert case["after"] == value
    chosen = ref | {"branch": "B", "sha256": final["sha256"]}
    draft = path + "/draft?version=1"
    get(q, draft, expect=409)
    for name, candidate in (("A", a), ("A", final), ("B", first)):
        stale = ref | {"branch": name, "sha256": candidate["sha256"]}
        post(q, path + "/select", stale, expect=(409,))
    for role in ("red", "read"):
        post(q, path + "/select", chosen, role=role, expect=(403,))
    key = token(q)
    stream = post(q, path + "/select", chosen, key=key)
    assert post(q, path + "/select", chosen, key=key) == stream
    selected = stream["versions"][-1]
    assert selected["stage"] == "selected" and selected["selection"]["sha256"] == final["sha256"]
    response = get(q, draft, "read")
    with ZipFile(BytesIO(response.content)) as z:
        assert hashlib.sha256(z.read("index.js")).hexdigest() == final["sha256"]
        assert z.read("change.patch").decode() == final["diff"]
        assert final["sha256"] in z.read("PR.md").decode()
    get(q, draft, "other", 404)
    newer = post(q, path + "/revise", SPEC | ref | {"repair": False})
    assert newer["versions"][0] == selected
    assert newer["versions"][1]["selection"] is None
    assert get(q, draft).content == response.content
    get(q, path + "/draft?version=2", expect=409)


def test_declining_repairs_preserves_two_failures_without_an_export(line):
    q = line
    path, ref = approved(q, repair=False)
    run = evaluate(q, path, ref)["versions"][-1]
    assert run["stage"] == "blocked"
    account = ledger(q, path)
    assert account["spent"] == account["budget"] == 2
    assert account["reservations"] == [["A", 1], ["B", 1]]
    for branch in run["report"]["branches"]:
        (failed,) = branch["attempts"]
        assert failed["passed"] is False
        choice = ref | {"branch": branch["name"], "sha256": failed["sha256"]}
        post(q, path + "/select", choice, expect=(409,))
    get(q, path + "/draft?version=1", expect=409)


def test_correct_candidate_still_requires_original_ready_grant(line):
    q = line
    path, ref = approved(q)
    tested = evaluate(q, path, ref)
    report = tested["versions"][-1]["report"]
    (winner,) = [row for row in report["branches"] if row["attempts"][-1]["passed"]]
    choice = ref | {"branch": winner["name"], "sha256": winner["attempts"][-1]["sha256"]}
    q.configure(action="disconnect", pool_id="cluster", generation=1)
    post(q, path + "/select", choice, expect=(409,))
    q.configure(action="reconnect", pool_id="cluster", generation=2)
    post(q, path + "/select", choice, expect=(409,))
    assert get(q, path, "read").json() == tested
    get(q, path + "/draft?version=1", expect=409)


def test_lost_reply_while_running_never_dispatches_twice(line, monkeypatch):
    q = line
    path, ref = approved(q)
    key = token(q)
    entered, release = Event(), Event()
    calls = []
    execute = line_runtime.execute

    def delayed(version, reserve):
        calls.append(version["run_id"])
        entered.set()
        if not release.wait(10):
            raise RuntimeError("test barrier timed out")
        return execute(version, reserve)

    monkeypatch.setattr(line_runtime, "execute", delayed)
    queued = post(q, path + "/run", ref, key=key)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(q.tick)
        try:
            assert entered.wait(5)
            duplicate = post(q, path + "/run", ref, key=key)
            running = duplicate["versions"][-1]
            assert running["run_id"] == queued["versions"][-1]["run_id"]
            assert not q.tick(2)
            assert running["stage"] == "running" and not ledger(q, path)["spent"]
            post(q, path + "/run", ref, expect=(409,))
            post(q, path + "/revise", SPEC | ref, expect=(409,))
        finally:
            release.set()
        assert pending.result()
        result = get(q, path).json()
    assert calls == [running["run_id"]]
    assert result["versions"][-1]["stage"] == "tested"
    assert post(q, path + "/run", ref, key=key) == result
    assert len(calls) == 1


@pytest.mark.parametrize("fault", ["duplicate", "out_of_order", "disconnect", "revoke", "uncertain"])
def test_invalid_reservation_or_uncertainty_holds_without_refund(line, monkeypatch, fault):
    q = line
    path, ref = approved(q)
    calls = []

    def interrupt(version, reserve):
        reserve("A", 1)
        calls.append("A")
        if fault == "disconnect":
            q.configure(action="disconnect", pool_id="cluster", generation=1)
        if fault == "revoke":
            q.configure(operator_enabled=False)
        if fault == "uncertain":
            raise RuntimeError("interrupted at branch boundary")
        reserve("A" if fault == "duplicate" else "B", 2 if fault == "out_of_order" else 1)
        calls.append("unexpected")
        raise RuntimeError("invalid reservation admitted")

    monkeypatch.setattr(line_runtime, "execute", interrupt)
    post(q, path + "/run", ref, role="red", expect=(200, 202, 401, 409))
    assert q.tick()
    held = get(q, path).json()["versions"][-1]
    assert calls == ["A"]
    account = ledger(q, path)
    assert held["stage"] == "held" and account["spent"] == 1
    assert account["reservations"] == [["A", 1]]
    [held_budget] = q.query("SELECT * FROM reservations WHERE run_id=%s", held["run_id"])
    assert held_budget["status"] == "held"
    [attempt] = q.query("SELECT * FROM operations WHERE id=%s", held_budget["operation_id"])
    assert attempt["status"] == "review" and attempt["attempts"] == 1
    post(q, path + "/run", ref, expect=(409,))
    post(q, path + "/revise", SPEC | ref, expect=(409,))
    get(q, path + "/draft?version=1", expect=409)


def test_restart_holds_a_persisted_claim_before_any_new_dispatch(line, monkeypatch):
    q = line
    path, ref = approved(q)
    stream = get(q, path).json()
    version = stream["versions"][-1]
    # Model the ledger left behind by a process exit after reservation, before a reply.
    version.update(
        stage="running", run_id="wr_" + uuid4().hex, spent=1, reservations=[["A", 1]], budget=3
    )
    q.query("UPDATE ws_lines SET data=%s WHERE id=%s", Jsonb(stream), stream["id"])

    def no_new_attempt(*_):
        pytest.fail("An interrupted claim was dispatched again")

    monkeypatch.setattr(line_runtime, "execute", no_new_attempt)
    app = application(q.database.url, fleet=True, cloud=True, background=False, ci_folder=q.folder)
    with TestClient(app) as client:
        row = client.get(ROOT + path, headers=q.auth["owner"]).json()["versions"][-1]
        account = ledger(q, path)
        assert row["stage"] == "held" and account["spent"] == 1
        assert row["run_id"] == version["run_id"] and account["reservations"] == [["A", 1]]
    post(q, path + "/run", ref, expect=(409,))
    post(q, path + "/revise", SPEC | ref, expect=(409,))


def test_extra_failure_never_unlocks_a_recorded_repair(line):
    q = line
    path, ref = approved(q, examples=[*EXAMPLES, {"input": "3fn", "expected": 999}])
    v = evaluate(q, path, ref)["versions"][0]
    assert v["stage"] == "blocked"
    assert [len(b["attempts"]) for b in v["report"]["branches"]] == [1, 1]
    assert v["spent"] == 2 and v["budget"] == 3
    assert ledger(q, path)["reservations"] == [["A", 1], ["B", 1]]
    get(q, path + "/draft?version=1", expect=409)


def test_shared_admission_and_ledger(line):
    q = line
    path, ref = approved(q)
    key = token(q)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: post(q, path + "/run", ref, key=key), range(2))
    assert first == second
    v = first["versions"][0]
    rid = v["run_id"]
    assert v["stage"] == "queued" and v["report"] is None
    assert v["execution"]["run_id"] == rid
    assert "execution" not in ledger(q, path)
    assert q.get()["capacity"]["active"] == 1
    assert len(q.query("SELECT id FROM runs WHERE task='workstream' AND provider='local-fork'")) == 1
    [op] = q.query("SELECT * FROM operations WHERE run_id=%s", rid)
    assert op["kind"] == "evaluate_line" and op["status"] == "queued" and not op["attempts"]
    assert op["params"]["digest"] == v["digest"]
    post(q, path + "/revise", SPEC | ref, expect=(409,))
    post(q, path + "/run", ref, expect=(409,))
    q.get(rid, expected=404)
    q.action(rid, "resume", expected=404)
    q.action(rid, "worker_loss", expected=404, branch_id="br_" + uuid4().hex, generation=1)
    assert q.tick() and not q.tick()
    assert q.get()["capacity"]["active"] == 0
    report = ledger(q, path)["report"]
    assert not q.query("SELECT * FROM resources WHERE run_id=%s", rid)
    [cp] = q.query("SELECT * FROM checkpoints WHERE run_id=%s", rid)
    assert cp["binding"] == "posix" and cp["point_id"] is None and not cp["shared_ready"]
    assert not cp["state"]["recoverable"]
    assert cp["state"]["marker"] == report["proof"]["marker"]
    view = get(q, path).json()["versions"][-1]["execution"]
    assert view["status"] == "completed" and view["stage"] == "tested"
    assert [e["kind"] for e in view["events"]].count("dispatch") == 1
    assert view["events"][-1]["kind"] == "release"
    assert view["checkpoints"] == [
        dict(
            id=cp["id"],
            branch_id=cp["branch_id"],
            generation=1,
            kind="local-fork",
            readiness="exhausted",
            restored_verified=False,
        )
    ]
    branches = q.query("SELECT * FROM branches WHERE run_id=%s", rid)
    assert {b["name"] for b in branches} == {"A", "B", "prepared"}
    assert {b["id"] for b in view["branches"]} == {b["id"] for b in branches if b["name"] != "prepared"}
    for b in branches:
        assert b["machine_id"] is None and b["phase"] == "finished"
        if b["name"] != "prepared":
            assert b["checkpoint_id"] == cp["id"]
    budget = q.query("SELECT * FROM reservations WHERE run_id=%s AND status='spent'", rid)
    assert len(budget) == 3
    evaluations = q.query(
        "SELECT result FROM operations WHERE run_id=%s AND kind='evaluation' ORDER BY seq",
        rid,
    )
    assert [e["result"]["passed"] for e in evaluations] == [False, False, True]
    final = evaluations[-1]["result"]
    post(q, path + "/select", ref | {"branch": "B", "sha256": final["sha256"]})
    [artifact] = q.query("SELECT * FROM artifacts WHERE run_id=%s", rid)
    assert hashlib.sha256(artifact["source"].encode()).hexdigest() == final["sha256"]
    download = get(q, path + "/draft?version=1").content
    files, record = verify_workstream.decode_record(download)
    verify_workstream.verify_record(files, record)
    record["version"]["events"][2]["run_id"] = "wr_" + uuid4().hex
    with pytest.raises(ValueError):
        verify_workstream.check_ledger(record)


@pytest.mark.parametrize("fault", ["stale", "revoked", "expired", "restart", "reclaim"])
def test_fenced_intent_never_launches(line, monkeypatch, fault):
    q = line
    path, ref = approved(q)
    rid = post(q, path + "/run", ref, role="red")["versions"][-1]["run_id"]
    monkeypatch.setattr(line_runtime, "execute", lambda *_: pytest.fail("Unexpected dispatch"))
    if fault == "stale":
        q.configure(action="disconnect", pool_id="cluster", generation=1)
        q.configure(action="reconnect", pool_id="cluster", generation=2)
    if fault == "revoked":
        q.configure(operator_enabled=False)
        q.configure(operator_enabled=True)
    if fault == "expired":
        q.query("UPDATE runs SET deadline_at=now() WHERE id=%s", rid)
    if fault in {"restart", "reclaim"}:
        assert q.claim(1) == rid
        assert ledger(q, path)["stage"] == "running"
    if fault == "restart":
        app = application(q.database.url, fleet=True, cloud=True, background=False, ci_folder=q.folder)
        with TestClient(app):
            assert not app.state.fleet.tick()
    else:
        assert q.tick()
    assert not q.tick()
    assert ledger(q, path)["stage"] == "held"
    [op] = q.query("SELECT * FROM operations WHERE run_id=%s AND kind='evaluate_line'", rid)
    assert op["status"] == "review" and op["attempts"] <= 1
    assert not q.query("SELECT * FROM artifacts WHERE run_id=%s", rid)


def test_workstream_obeys_existing_tenant_backpressure(line):
    q = line
    path, ref = approved(q)
    for _ in range(q.get()["capacity"]["queue_limit"]):
        q.new()
    post(q, path + "/run", ref, expect=(429,))
    assert not q.query("SELECT id FROM runs WHERE task='workstream'")
    assert ledger(q, path)["stage"] == "approved"


def test_legacy_history_survives_migration_without_importing_control(line):
    q = line
    _, row = verify_workstream.read_record(
        verify_workstream.FIXTURE.parents[1] / "examples/workstream/draft.zip"
    )
    v = row["version"]
    stream = {"id": row["id"], "title": "Historical", "version": v["number"], "versions": [v]}
    q.query("INSERT INTO ws_lines(tenant,id,data) VALUES ('atlas',%s,%s)", row["id"], Jsonb(stream))
    app = application(q.database.url, fleet=True, cloud=True, background=False, ci_folder=q.folder)
    with TestClient(app):
        assert not app.state.fleet.tick()
        assert not q.query("SELECT * FROM operations")
        assert not q.query("SELECT * FROM runs")
        assert ledger(q, "/" + row["id"]) == v
        assert get(q, "/" + row["id"]).json()["versions"][0]["stage"] == "selected"
        get(q, "/" + row["id"], role="other", expect=404)


def test_queued_job_survives_restart_and_cannot_borrow_a_busy_node(line):
    q = line
    first = q.new()
    assert q.claim(1) == first
    path, ref = approved(q)
    queued = post(q, path + "/run", ref)["versions"][0]
    assert not q.tick(2)
    assert ledger(q, path)["stage"] == "queued"
    app = application(q.database.url, fleet=True, cloud=True, background=False, ci_folder=q.folder)
    with TestClient(app):
        assert app.state.fleet.tick()
        v = ledger(q, path)
        assert v["run_id"] == queued["run_id"] and v["stage"] == "tested"
        [claim] = q.query(
            "SELECT * FROM operations WHERE run_id=%s AND kind='evaluate_line'", v["run_id"]
        )
        assert claim["attempts"] == 1 and claim["status"] == "succeeded"


def test_preflight_failure_blocks_new_dispatch_without_consuming_budget(line, monkeypatch):
    q = line
    path, ref = approved(q)
    ready = {"ready": False}
    monkeypatch.setattr(line_runtime, "environment", lambda: ready)
    monkeypatch.setattr(line_runtime, "execute", lambda *_: pytest.fail("environment not ready"))
    key = token(q)
    post(q, path + "/run", ref, key=key, expect=(409,))
    assert not q.query("SELECT * FROM runs")
    ready["ready"] = True
    first = post(q, path + "/run", ref, key=key)
    ready["ready"] = False
    assert post(q, path + "/run", ref, key=key) == first
    assert q.tick()
    assert ledger(q, path)["stage"] == "held"
    assert not q.query("SELECT * FROM reservations")


def test_preflight_uses_same_node_major_as_evaluation(monkeypatch):
    from subprocess import CompletedProcess

    # Simulate a new controller process before any cached harness check.
    line_runtime.repo_patch._node_binary.cache_clear()
    monkeypatch.setattr(
        line_runtime.repo_patch.subprocess,
        "run",
        lambda *a, **k: CompletedProcess(a, 0, stdout="v25.0.0\n"),
    )
    assert line_runtime.environment() == {
        "ready": False,
        "reason": "The fixed harness requires Node 24.x",
    }


def test_validation_does_not_block_revocation_or_commit_after_disconnect(line, monkeypatch):
    q = line
    path, ref = approved(q)
    tested = evaluate(q, path, ref)["versions"][-1]
    candidate = tested["report"]["branches"][-1]["attempts"][-1]
    choice = ref | {"branch": "B", "sha256": candidate["sha256"]}
    verify = line_runtime.validate_report

    def revoke_during_verification(*args):
        verify(*args)
        q.configure(action="disconnect", pool_id="cluster", generation=1)

    monkeypatch.setattr(line_runtime, "validate_report", revoke_during_verification)
    post(q, path + "/select", choice, expect=(409,))
    assert ledger(q, path)["stage"] == "tested"
    assert not q.query("SELECT * FROM artifacts")
