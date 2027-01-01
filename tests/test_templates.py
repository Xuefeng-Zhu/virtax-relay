"""Exercise reviewed, local inventory jobs through the actual workspace API and scheduler."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
import test_cloud

from server import template_rules as rules

directory = test_cloud.directory
workspace = test_cloud.cloud
ROOT = "/api/templates"
DRAFT = dict(name="office-stock", checks=[dict(kind="max_shortage", limit=2)])
ROWS = [
    dict(sku="PENS", ordered=9, received=7),
    dict(sku="BOXES", ordered=5, received=5),
    dict(sku="NOTES", ordered=4, received=5),
    dict(sku="LABELS", ordered=2, received=2),
]


@pytest.fixture
def templates(workspace):
    clean = "TRUNCATE template_versions,template_requests CASCADE"
    workspace.query(clean)
    yield workspace
    workspace.query(clean)


def post(q, path, body, *, role="owner", key=None, expected=200):
    headers = q.auth[role] | {"Idempotency-Key": key or uuid4().hex}
    response = q.client.post(ROOT + path, headers=headers, json=body)
    assert response.status_code == expected, response.text
    return response.json()


def get(q, path="", *, role="read", expected=200):
    response = q.client.get(ROOT + path, headers=q.auth[role])
    assert response.status_code == expected, response.text
    return response


def detail(q, rid, role="read"):
    return get(q, f"/runs/{rid}", role=role).json()


def ref(version):
    return {k: version[k] for k in ("name", "version", "digest")}


def review(q, draft=DRAFT, role="owner"):
    pinned = ref(post(q, "/draft", draft, role=role))
    assert ref(post(q, "/activate", pinned, role=role)) == pinned
    return pinned


def launch(q, pinned, *, role="red", expected=200, key=None, **changes):
    request = pinned | dict(pool_id="cluster", pool_generation=1, rows=ROWS) | changes
    return post(q, "/runs", request, role=role, expected=expected, key=key).get("id")


def act(q, run, action, *, role="red", expected=200, key=None, **changes):
    request = dict(action=action, generation=run["generation"], pool_generation=run["pool_generation"])
    result = post(
        q, f"/runs/{run['id']}/actions", request | changes, role=role, expected=expected, key=key
    )
    if expected == 200:
        assert result["id"] == run["id"]


def test_owner_review_and_explicit_ready_target(templates):
    q = templates
    assert q.client.get(ROOT).status_code == 401
    for role in ("red", "read"):
        post(q, "/draft", DRAFT, role=role, expected=403)
    draft = post(q, "/draft", DRAFT, key="one-draft")
    assert draft["status"] == "draft" and draft["version"] == 1
    assert post(q, "/draft", DRAFT, key="one-draft") == draft
    post(q, "/draft", DRAFT | dict(name="other"), key="one-draft", expected=409)
    pinned = ref(draft)
    for role in ("red", "read"):
        post(q, "/activate", pinned, role=role, expected=403)
    post(q, "/activate", pinned | dict(digest="0" * 64), expected=409)
    q.link(pool="linux")
    launch(q, pinned, pool_id="linux", expected=409)
    post(q, "/activate", pinned)
    launch(q, pinned, expected=409)
    launch(q, pinned, role="read", pool_id="linux", expected=403)
    launch(q, pinned, pool_id="linux", pool_generation=2, expected=409)
    launch(q, pinned, pool_id="linux", digest="0" * 64, expected=409)
    rid = launch(q, pinned, pool_id="linux")
    assert q.tick(1)
    assert detail(q, rid)["node_id"] == "atlas-linux-1"


def test_closed_schema_body_cap_and_scoped_retries(templates):
    q = templates
    q.link()
    post(q, "/draft", DRAFT | dict(command="forbidden"), expected=422)
    post(q, "/draft", DRAFT | dict(name="x" * 8193), expected=413)
    assert q.client.post(ROOT + "/draft", json=DRAFT, headers=q.auth["owner"]).status_code == 422
    pinned = review(q)
    for invalid in (
        dict(rows=ROWS * 3),
        dict(rows=[ROWS[0], ROWS[0]]),
        dict(rows=[ROWS[0] | dict(received=True), ROWS[1]]),
        dict(pool_id="native"),
        dict(deadline_seconds=1),
        dict(tenant="cedar"),
        dict(checks=[]),
        dict(url="https://example.invalid"),
    ):
        launch(q, pinned, expected=422, **invalid)
    key = "relay.ui1:atlas:operator:launch-once"
    launch(q, pinned, role="blue", key=key, expected=401)
    launch(q, pinned, role="owner", key=key, expected=401)
    with ThreadPoolExecutor(3) as pool:
        ids = set(pool.map(lambda _: launch(q, pinned, key=key), range(3)))
    assert len(ids) == 1
    assert launch(q, pinned, rows=ROWS[::-1], key=key) == ids.pop()
    launch(q, pinned, rows=ROWS[:2], key=key, expected=409)


def test_no_cross_workspace_version_run_or_artifact(templates):
    q = templates
    q.link()
    q.link("other")
    pinned = review(q)
    rid = launch(q, pinned, key="same-local-key")
    assert q.tick(1)
    paused = detail(q, rid)
    for role in ("read", "red", "owner"):
        assert pinned["name"] in get(q, role=role).text
    act(q, paused, "resume", role="read", expected=403)
    act(q, paused, "cancel", role="other", expected=404)
    act(q, paused, "resume", role="blue", expected=404)
    post(q, "/activate", pinned, role="other", expected=404)
    launch(q, pinned, role="blue", expected=404)
    act(q, paused, "resume")
    assert q.tick(1)
    artifact = f"/runs/{rid}/artifact"
    get(q, artifact)
    for role in ("blue", "observer", "other"):
        directory_text = get(q, role=role).text
        assert pinned["name"] not in directory_text and rid not in directory_text
        get(q, f"/runs/{rid}", role=role, expected=404)
        get(q, artifact, role=role, expected=404)
    other = review(q, role="other")
    assert other["version"] == 1
    second = launch(q, other, role="blue", key="same-local-key")
    assert second != rid
    assert q.tick(1)
    assert detail(q, second, "observer")["node_id"] == "cedar-cluster-1"


def test_version_is_pinned_through_pause_replay_and_restore(templates):
    q = templates
    q.link(indices=(2,))
    v1 = review(q)
    rid = launch(q, v1)
    assert q.tick(1)
    paused = detail(q, rid)
    assert paused["status"] == "paused" and paused["completed"] == 2
    assert paused["checkpoint"]["completed"] == 2
    assert paused["checkpoint"]["digest"] == rules.digest(
        dict(run=rid, template=v1["digest"], inputs=paused["input_hash"], saved=rules.checkpoint(ROWS))
    )
    assert paused["node_id"] == "atlas-cluster-2" and paused["pool_id"] == "cluster"
    assert paused["input_hash"] == rules.digest(sorted(ROWS, key=lambda r: r["sku"]))
    artifact = f"/runs/{rid}/artifact"
    get(q, artifact, expected=409)
    v2 = review(q, DRAFT | dict(checks=[dict(kind="max_shortage", limit=1)]))
    assert v2["version"] == 2 and v2["digest"] != v1["digest"]
    launch(q, v1, expected=409)
    assert not q.tick(1)
    act(q, paused, "resume", key="run-once")
    assert q.tick(1)
    act(q, paused, "resume", key="run-once")
    finished = detail(q, rid)
    assert finished["status"] == "completed" and finished["completed"] == len(ROWS)
    assert ref(finished) == v1 and finished["checks"] == DRAFT["checks"]
    assert len(finished["events"]) > len(paused["events"]) > 0
    report = finished["report"]
    assert report["passed"] and rules.verify(ROWS, DRAFT["checks"], report)
    original = get(q, artifact)
    assert original.json()["report"] == report
    assert hashlib.sha256(original.content).hexdigest() == finished["artifact_hash"]
    act(q, finished, "restore", key="restore-once")
    act(q, finished, "restore", key="restore-once")
    restored = detail(q, rid)
    assert restored["status"] == "paused" and restored["generation"] == finished["generation"] + 1
    assert restored["checkpoint"] == paused["checkpoint"] and restored["completed"] == 2
    assert restored["deadline_at"] == paused["deadline_at"]
    get(q, artifact, expected=409)
    act(q, finished, "resume", expected=409)
    act(q, restored, "resume")
    assert q.tick(1)
    assert detail(q, rid)["report"] == report


def test_one_input_change_and_truthful_failed_report_are_downloadable(templates):
    q = templates
    q.link()
    pinned = review(q)
    results = []
    for received in (7, 6):
        rows = [ROWS[0] | dict(received=received), *ROWS[1:]]
        rid = launch(q, pinned, rows=rows)
        assert q.tick(1)
        act(q, detail(q, rid), "resume")
        assert q.tick(1)
        finished = detail(q, rid)
        assert finished["status"] == "completed"
        report = get(q, f"/runs/{rid}/artifact").json()["report"]
        assert rules.verify(rows, DRAFT["checks"], report)
        assert report["passed"] == (received == 7)
        assert report["checks"][0]["actual"] == 9 - received
        results.append(finished)
    for key in ("input_hash", "artifact_hash", "report"):
        assert results[0][key] != results[1][key]


@pytest.mark.parametrize("barrier", ["disconnect", "stale"])
def test_new_pool_grant_requires_explicit_rebind_and_restore(templates, barrier):
    q = templates
    q.link()
    q.link(pool="linux")
    pinned = review(q)
    rid = launch(q, pinned)
    assert q.tick(1)
    paused = detail(q, rid)
    act(q, paused, "resume")
    q.configure(action=barrier, pool_id="cluster", generation=1)
    assert detail(q, rid)["status"] == "blocked"
    launch(q, pinned, pool_generation=2, expected=409)
    act(q, paused, "restore", pool_generation=2, expected=409)
    q.configure(action="reconnect", pool_id="cluster", generation=2)
    assert not q.tick(1)
    blocked = detail(q, rid)
    assert blocked["status"] == "blocked" and blocked["checkpoint"] == paused["checkpoint"]
    act(q, blocked, "restore", pool_generation=1, expected=409)
    act(q, blocked, "restore", pool_generation=3)
    restored = detail(q, rid)
    assert restored["pool_generation"] == 3 and restored["pool_id"] == "cluster"
    assert restored["status"] == "paused" and not q.tick(1)
    act(q, restored, "resume")
    assert q.tick(1)
    assert detail(q, rid)["status"] == "completed"


def test_revocation_stops_queued_work_without_a_checkpoint(templates):
    q = templates
    q.link()
    pinned = review(q)
    rid = launch(q, pinned, key="revoked-retry")
    q.configure(operator_enabled=False)
    launch(q, pinned, key="revoked-retry", expected=401)
    get(q, f"/runs/{rid}", role="red", expected=401)
    blocked = detail(q, rid)
    assert blocked["status"] == "blocked" and blocked["checkpoint"] is None
    q.configure(operator_enabled=True)
    assert not q.tick(1)
    act(q, blocked, "restore", expected=409)
    act(q, blocked, "resume", expected=409)
    act(q, blocked, "cancel", role="owner")
    assert detail(q, rid)["status"] == "cancelled"


@pytest.mark.parametrize("stage", ["queued", "paused", "running"])
def test_expired_runs_cannot_finish_or_renew_by_restore(templates, stage):
    q = templates
    q.link()
    rid = launch(q, review(q))
    if stage != "queued":
        assert q.tick(1)
    if stage == "running":
        act(q, detail(q, rid), "resume")
    assert detail(q, rid)["status"] == stage
    timeout = "UPDATE template_runs SET deadline_at=now()-interval '1 second' WHERE id=%s"
    assert q.query(timeout, rid) == 1
    q.tick(1)
    expired = detail(q, rid)
    assert expired["status"] == "expired" and expired["report"] is None
    act(q, expired, "restore", expected=409)
    act(q, expired, "resume", expected=409)
    assert not q.query("SELECT 1 FROM template_outputs WHERE id=%s", rid)


def test_rapid_operator_revocation_fences_saved_progress_only_for_operator(templates):
    q = templates
    q.link()
    version = review(q)
    operator_run = launch(q, version)
    assert q.tick(1)
    owned = launch(q, version, role="owner")
    q.configure(operator_enabled=False)
    q.configure(operator_enabled=True)
    assert q.tick(1)
    assert detail(q, owned)["status"] == "paused"
    blocked = detail(q, operator_run)
    assert blocked["status"] == "blocked" and blocked["completed"] == 2
    act(q, blocked, "resume", expected=409)
    act(q, blocked, "restore", role="owner")
    restored = detail(q, operator_run)
    assert restored["checkpoint"] == blocked["checkpoint"]
    assert restored["status"] == "paused" and not q.tick(1)


def test_revision_requires_exact_draft_and_never_activates_superseded_checks(templates):
    q = templates
    q.link()
    first = review(q)
    draft = post(q, "/draft", DRAFT)
    next_draft = DRAFT | dict(replace_draft=draft["digest"], checks=[dict(kind="max_surplus", limit=0)])
    post(q, "/draft", DRAFT, expected=409)
    revised = post(q, "/draft", next_draft)
    post(q, "/draft", next_draft, expected=409)
    post(q, "/activate", ref(draft), expected=409)
    assert [v["status"] for v in get(q).json()["versions"]] == ["draft", "retired", "active"]
    launch(q, ref(revised), expected=409)
    launch(q, first)
    post(q, "/activate", ref(revised))
    launch(q, first, expected=409)
    launch(q, ref(revised))


def test_template_turn_uses_same_slot_and_node_as_ordinary_fleet_job(templates):
    q = templates
    q.link()
    pinned = review(q)
    ordinary = q.new()
    assert q.claim(1) == ordinary
    rid = launch(q, pinned)
    assert q.claim(1) is None and q.claim(2) is None
    assert detail(q, rid)["status"] == "queued"
    q.scheduler.migrate()
    assert q.tick(2)
    assert detail(q, rid)["status"] == "paused"
    q.drain()
    assert q.get(ordinary)["job"]["status"] == "review"


def test_template_queue_quota_and_recovery_from_interrupted_result(templates, monkeypatch):
    import server.templates as module

    q = templates
    q.link()
    pinned = review(q)
    rid = launch(q, pinned)
    assert q.tick()
    second = launch(q, pinned)
    launch(q, pinned, expected=429)
    assert q.tick()
    act(q, detail(q, second), "cancel")
    act(q, detail(q, rid), "resume")
    saved = module.record

    def interrupted(db, job, kind, detail):
        saved(db, job, kind, detail)
        if kind == "Report verified":
            raise RuntimeError("interruption after insert")

    with monkeypatch.context() as m:
        m.setattr(module, "record", interrupted)
        with pytest.raises(RuntimeError, match="interruption"):
            q.tick()
    assert not q.query("SELECT 1 FROM template_outputs")
    q.scheduler.migrate()
    assert q.tick()
    run = detail(q, rid)
    assert run["status"] == "completed"
    assert sum(e["kind"] == "Report verified" for e in run["events"]) == 1
    assert len(q.query("SELECT 1 FROM template_outputs")) == 1
    assert not q.query("SELECT 1 FROM reservations") and not q.query("SELECT 1 FROM receipts")


def test_immutable_bindings_and_failed_verification_never_release_report(templates, monkeypatch):
    from psycopg.errors import RaiseException

    q = templates
    q.link()
    rid = launch(q, review(q))
    assert q.tick()
    for sql in (
        "UPDATE template_runs SET rows='[]' WHERE id=%s",
        "UPDATE template_runs SET deadline_at=deadline_at+interval '1 hour' WHERE id=%s",
        "DELETE FROM template_checkpoints WHERE id=%s",
        "DELETE FROM template_events WHERE id=%s",
    ):
        with pytest.raises(RaiseException):
            q.query(sql, rid)
    act(q, detail(q, rid), "resume")
    monkeypatch.setattr(rules, "finish", lambda *args: {"passed": True})
    assert q.tick()
    assert detail(q, rid)["status"] == "blocked"
    get(q, f"/runs/{rid}/artifact", expected=409)
    assert not q.query("SELECT 1 FROM template_outputs")


def test_rejected_json_does_not_echo_input_or_store_intent(templates):
    q = templates
    for raw in [
        b'{"name":"a-unwanted","name":"b-unwanted","checks":[{"kind":"max_surplus","limit":2}]}',
        b'{"name":"unwanted",',
        b"\xffunwanted",
        b"[" * 2000 + b"unwanted",
    ]:
        response = q.client.post(
            ROOT + "/draft",
            content=raw,
            headers=q.auth["owner"]
            | {"Content-Type": "application/json", "Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 422 and "unwanted" not in response.text
    assert not q.query("SELECT 1 FROM template_requests")
