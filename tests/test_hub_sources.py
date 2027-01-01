"""Exercise the real owner API, worker grants and PostgreSQL with a mock GitHub transport."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_hub_app_source import PIN, RAW, TIP
from test_hub_app_source import api as api
from test_hub_controller import Hub
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_tracking import add
from test_hub_workflow import action, advance, new, prepare

from server.hub import base, sources
from server.hub.app_source import AppSource
from server.hub.identity import Problem, grant
from server.hub.jobs import Runner
from server.hub.orchestrator import Controller
from server.hub_build import authorize_source
from server.hub_github import BranchTip


def verify(h, api):
    with h.database.connect() as db:
        access = grant(db, h.owner, h.pid, "owner")
    return sources.verify(
        h.database, access, h.sid, installation_id=7, repo_id=api.repo["id"], app_jwt=api.jwt
    )


def decide(h, version, action="approve", **kwargs):
    return h.post(f"{h.path}/services/{h.sid}/access", dict(action=action, version=version), **kwargs)


def status(h):
    return next(s for s in h.get(h.path + "/services")["items"] if s["id"] == h.sid)["repository_access"]


def test_service_consent_minimal_scope_and_one_approved_edit(hub, api):
    h = hub
    prepare(h)
    path = new(h)
    registry = sources.Registry(h.database)
    assert status(h) == {"state": "unverified", "version": 0}
    with pytest.raises(Problem):
        registry.read(h.pid, h.sid)
    pending = verify(h, api)
    assert pending == status(h) and pending["state"] == "pending" and pending["tip"] == TIP
    assert not any("blobs" in path for path in api.calls)
    assert "plan" not in h.get(path)["actions"]
    decide(h, 1, token=h.dev, status=403)
    h.post(
        f"{h.path}/services/{h.sid}/access",
        {"action": "approve", "version": 1, "installation_id": 7},
        status=422,
    )
    active = decide(h, 1, key="confirm")
    assert active["state"] == "active" and decide(h, 1, key="confirm") == active
    assert "plan" in h.get(path)["actions"]
    assert "write_repo_id" not in registry.read(h.pid, h.sid)
    assert BranchTip(registry.source, registry.read, api.jwt)(h.pid, h.sid) == TIP
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    runner = Runner(h.database)
    op = runner.guard(runner.claim("edit", ["agent"], h.get(path)["run_id"]))
    scope = registry(op)
    source = authorize_source(scope["source"], scope, repair=True)
    assert scope["write_repo_id"] == api.repo["id"] and scope["generation"] == 1
    assert len(scope["repositories"]) == 1
    api.tree["tree"] = api.tree["tree"][:2]
    reader = AppSource(registry, lambda *_: PIN, api.jwt)
    assert reader(op, source) == (PIN, {"app/run": RAW})
    renewed = verify(h, api)
    assert renewed["state"] == "active" and renewed["version"] == 3 and registry(op) == scope
    decide(h, 2, "revoke", status=409)
    assert decide(h, 3, "revoke")["state"] == "revoked"
    calls = len(api.calls)
    with pytest.raises(Problem):
        reader(op, source)
    assert len(api.calls) == calls
    with h.database.connect() as db:
        data = db.execute(
            "SELECT to_jsonb(s)::text AS data FROM hub_source_access s WHERE service_id=%s", (h.sid,)
        ).fetchone()["data"]
        assert api.jwt() not in data
    exposed = json.dumps(h.get(h.path + "/services"))
    assert all(k not in exposed for k in ("installation_id", "repo_id", "approved_by", api.jwt()))


@pytest.mark.parametrize("stage", ["fork", "agent", "sync"])
def test_disconnect_then_reconnect_fences_queued_work(hub, api, stage):
    h = hub
    prepare(h)
    decide(h, verify(h, api)["version"])
    path = new(h)
    action(h, path, "plan")
    if stage != "fork":
        advance(h, path, "fork")
        if stage == "sync":
            action(h, path, "suspend")
            advance(h, path, "suspend")
            prepare(h, 43)
            action(h, path, "sync")
        else:
            action(h, path, "approve_plan")
    run = h.get(path)["run_id"]
    decide(h, 2, "revoke")
    prior = verify(h, api)
    assert prior["state"] == "pending"
    decide(h, prior["version"])
    assert Runner(h.database).claim("stale", [stage], run) is None
    task = h.get(path)
    expected = {"fork": "backlog", "agent": "plan_review", "sync": "suspended"}[stage]
    assert task["status"] == expected and "authorization" in task["reason"]
    repeat = {"fork": "plan", "agent": "approve_plan", "sync": "sync"}[stage]
    action(h, path, repeat)
    assert Runner(h.database).claim("new", [stage], h.get(path)["run_id"])


def test_approval_and_revocation_are_project_bound(hub, api):
    h = hub
    pending = verify(h, api)
    other = h.post("/projects", {"workspace_id": h.workspace, "name": "Other"})["id"]
    h.post(
        f"/projects/{other}/services/{h.sid}/access",
        {"action": "approve", "version": pending["version"]},
        status=404,
    )
    h.post(
        h.path + "/services",
        {
            "name": "worker",
            "kind": "app",
            "source": {"type": "image", "image": "example/worker@sha256:" + "c" * 64},
        },
    )
    rows = h.get(h.path + "/services")["items"]
    assert "repository_access" not in next(s for s in rows if s["name"] == "worker")
    assert status(h) == pending
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(lambda _: decide(h, 1, key="same-click"), range(2))
    assert a == b == {"id": h.sid, **status(h)}
    with h.database.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) AS n FROM hub_audit WHERE project_id=%s AND event='source.approved'",
                (h.pid,),
            ).fetchone()["n"]
            == 1
        )


def test_same_repository_in_two_projects_has_independent_access_and_builds(hub, api):
    first = hub
    second = Hub(first.database)
    try:
        for h in (first, second):
            decide(h, verify(h, api)["version"])
        prepare(first)
        with first.database.connect() as db, db.transaction():
            assert base.queue_tip(db, first.pid, first.sid, TIP)
        assert first.get(first.path + "/services")["items"][0]["base_build"] == {
            "status": "queued",
            "sha": TIP,
        }
        assert "base_build" not in second.get(second.path + "/services")["items"][0]
        decide(first, 2, "revoke")
        assert status(first)["state"] == "revoked"
        assert status(second)["state"] == "active"
        assert sources.Registry(first.database).read(second.pid, second.sid)["project_id"] == second.pid
    finally:
        second.client.close()


def test_stale_or_failed_probe_never_restores_a_revoked_grant(hub, api):
    h = hub
    verify(h, api)
    decide(h, 1)

    def disconnect(path):
        if path == "/git/ref/heads/main":
            api.hook = lambda _: None
            decide(h, 2, "revoke")

    api.hook = disconnect
    with pytest.raises(Problem):
        verify(h, api)
    assert status(h)["state"] == "revoked"
    decide(h, verify(h, api)["version"])
    api.repo["private"] = False
    with pytest.raises(Problem):
        verify(h, api)
    assert status(h)["state"] == "unavailable" and status(h)["tip"] is None
    with pytest.raises(Problem):
        sources.Registry(h.database).read(h.pid, h.sid)


def test_expiry_requires_new_confirmation(hub, api):
    h = hub
    verify(h, api)
    decide(h, 1)
    with h.database.connect() as db:
        db.execute("UPDATE hub_source_access SET expires_at=now() WHERE service_id=%s", (h.sid,))
    assert status(h)["state"] == "expired"
    with pytest.raises(Problem):
        sources.Registry(h.database).read(h.pid, h.sid)
    assert verify(h, api)["state"] == "pending"
    assert decide(h, 3)["state"] == "active"


def test_denied_first_base_can_be_requested_again_only_after_reapproval(hub, api):
    h = hub
    decide(h, verify(h, api)["version"])

    def initialize():
        with h.database.connect() as db, db.transaction():
            return base.initialize(db, grant(db, h.owner, h.pid), h.sid, TIP)

    old = initialize()
    assert old == initialize()
    decide(h, 2, "revoke")
    runner = Runner(h.database)
    assert runner.claim("stale", ["base_init"], old) is None
    assert h.get(h.path + "/services")["items"][0]["base_build"]["status"] == "denied"
    with pytest.raises(Problem):
        initialize()
    decide(h, verify(h, api)["version"])
    fresh = initialize()
    assert old != fresh == initialize()
    operation = runner.guard(runner.claim("fresh", ["base_init"], fresh))
    checkout = AppSource(sources.Registry(h.database), None, api.jwt)
    before = len(api.calls)
    with pytest.raises(Problem):
        checkout.read_base(dict(operation, intent={"commit_sha": PIN}))
    assert len(api.calls) == before
    api.tree["tree"] = api.tree["tree"][:2]
    assert checkout.read_base(operation) == (TIP, {"app/run": RAW})
    assert h.get(h.path + "/services")["items"][0]["base_build"]["status"] == "running"
    with h.database.connect() as db:
        assert (
            db.execute("SELECT status FROM hub_operation WHERE id=%s", (old,)).fetchone()["status"]
            == "denied"
        )


def test_disconnected_service_does_not_starve_another_repository(hub, api):
    h = hub
    prepare(h)
    decide(h, verify(h, api)["version"])
    web = add(h, "web", "web")
    with h.database.connect() as db:
        access = grant(db, h.owner, h.pid)
        original = next(s for s in base.tracked_sources(db, access) if s["id"] == h.sid)
        assert base.queue_tip(db, h.pid, h.sid, TIP)
        assert base.queue_tip(db, h.pid, web, PIN)
    decide(h, 2, "revoke")
    calls = []

    def provider(pid, sid):
        calls.append((pid, sid))
        return PIN

    with h.database.connect() as db:
        assert [s["id"] for s in base.tracked_sources(db, access)] == [web]
    assert base.stage_pending(h.database, h.pid, h.owner, provider)
    assert calls == [(h.pid, web)]
    decide(h, verify(h, api)["version"])
    with h.database.connect() as db:
        assert not base.track(db, access, original, PIN)


def test_reconnection_during_tip_read_requires_a_fresh_observation(hub, api):
    h = hub
    prepare(h)
    decide(h, verify(h, api)["version"])
    with h.database.connect() as db:
        assert base.queue_tip(db, h.pid, h.sid, TIP)

    def provider(pid, sid):
        decide(h, 2, "revoke")
        decide(h, verify(h, api)["version"])
        return TIP

    assert not base.stage_pending(h.database, h.pid, h.owner, provider)
    assert base.stage_pending(h.database, h.pid, h.owner, lambda *_: TIP)


def expiring(h):
    with h.database.connect() as db:
        db.execute(
            "UPDATE hub_source_access SET expires_at=now()+interval '5 minutes' WHERE service_id=%s",
            (h.sid,),
        )
        return sources.due(db, grant(db, h.owner, h.pid, "owner"))


def test_controller_renews_only_due_approved_connections(hub, api):
    h = hub
    verify(h, api)
    assert not expiring(h)
    decide(h, 1)
    registry = sources.Registry(h.database)
    original = registry.read(h.pid, h.sid)
    api.tip = PIN
    telemetry = SimpleNamespace(signals=lambda _: (), overloaded=lambda _: True)
    with closing(
        Controller(
            h.database, h.owner, h.pid, {}, worker_id="renew", telemetry=telemetry, source_jwt=api.jwt
        )
    ) as controller:
        controller.tick()
        assert controller.wait_idle(5) and not controller.errors
        assert status(h)["version"] == 3 and status(h)["tip"] == PIN
        assert registry.read(h.pid, h.sid) == original
        controller._next_poll = 0
        controller.tick()
        assert controller.wait_idle(5) and not controller.errors
        assert status(h)["version"] == 3
    decide(h, 3, "revoke")
    assert not expiring(h)


@pytest.mark.parametrize("race", ["revoke_before", "revoke_during", "expire_during"])
def test_scheduled_renewal_cannot_reopen_access(hub, api, race):
    h = hub
    verify(h, api)
    decide(h, 1)
    (row,) = expiring(h)
    with h.database.connect() as db:
        access = grant(db, h.owner, h.pid, "owner")

    def interrupt(path):
        if path != "/git/ref/heads/main":
            return
        api.hook = lambda _: None
        if race == "expire_during":
            with h.database.connect() as db:
                db.execute("UPDATE hub_source_access SET expires_at=now() WHERE service_id=%s", (h.sid,))
        else:
            decide(h, 2, "revoke")

    api.hook = interrupt
    if race == "revoke_before":
        decide(h, 2, "revoke")
    before = len(api.calls)
    with pytest.raises(Problem):
        sources.verify(
            h.database,
            access,
            h.sid,
            installation_id=row["installation_id"],
            repo_id=row["repo_id"],
            app_jwt=api.jwt,
            renewal_version=row["version"],
        )
    assert (len(api.calls) == before) == (race == "revoke_before")
    assert status(h)["state"] == ("expired" if race == "expire_during" else "revoked")
