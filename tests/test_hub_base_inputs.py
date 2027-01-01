"""A project build uses one immutable set of approved source identities."""

import pytest
from test_hub_app_source import PIN, RAW, TIP
from test_hub_app_source import api as api
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_tracking import Build, add
from test_hub_workflow import prepare

from server.hub import base, sources
from server.hub.app_source import AppSource
from server.hub.identity import Problem, grant
from server.hub.jobs import Runner
from server.hub.worker import Worker
from server.hub_build import REPOSITORIES


def approve(h, sid, name, tip):
    """Simulated installation. Exercise the actual project owner approval."""
    with h.database.connect() as db, db.transaction():
        db.execute(
            """INSERT INTO hub_source_access
            (project_id,service_id,installation_id,repo_id,source,generation,version,state,
            tip,checked_at,expires_at)
            SELECT project_id,id,7,%s,source,1,1,'pending',%s,now(),now()+interval '1 hour'
            FROM hub_service WHERE id=%s AND project_id=%s""",
            (REPOSITORIES[name][0], tip, sid, h.pid),
        )
        sources.decide(db, grant(db, h.owner, h.pid), sid, "approve", 1)


def init(h, sha=TIP):
    with h.database.connect() as db, db.transaction():
        return base.initialize(db, grant(db, h.owner, h.pid), h.sid, sha)


def pair(h):
    web = add(h, "web", "web")
    approve(h, h.sid, "api", TIP)
    approve(h, web, "web", PIN)
    return web


def test_legacy_primary_field_is_not_a_fallback_for_other_repositories():
    op = {"service_id": "api", "intent": {"base_inputs": {"api": {"sha": TIP}, "web": {"sha": PIN}}}}
    result = {"commit_sha": TIP}
    assert base._commits(op, result | {"source_commits": {"web": PIN}}) == {"api": TIP, "web": PIN}
    for bad in ({}, {"api": PIN, "web": PIN}, {"web": TIP}, {"web": PIN, "extra": TIP}):
        with pytest.raises(ValueError, match="Base source commits changed"):
            base._commits(op, result | {"source_commits": bad})


def test_no_partial_or_ambiguous_checkout(hub):
    h = hub
    approve(h, h.sid, "api", TIP)
    web = add(h, "web", "web")
    with pytest.raises(Problem, match="Approve every"):
        init(h)
    with pytest.raises(Problem, match="Approve every"), h.database.connect() as db, db.transaction():
        base.initialize(db, grant(db, h.owner, h.pid), web, PIN)
    approve(h, web, "web", PIN)
    second = add(h, "docs", "web")
    approve(h, second, "web", TIP)
    with pytest.raises(Problem, match="conflicting"):
        init(h)
    with h.database.connect() as db:
        assert not db.execute("SELECT id FROM hub_operation WHERE project_id=%s", (h.pid,)).fetchone()


@pytest.mark.parametrize("change", ["revoke", "reauthorize", "expired", "config", "new_service"])
def test_changed_dependencies_deny_the_queued_base(hub, change):
    h = hub
    web = pair(h)
    oid = init(h)
    with h.database.connect() as db, db.transaction():
        if change == "new_service":
            add(h, "another", "api")
        elif change == "config":
            db.execute("UPDATE hub_service SET config='{\"port\":9000}' WHERE id=%s", (web,))
        elif change == "expired":
            db.execute("UPDATE hub_source_access SET expires_at=now() WHERE service_id=%s", (web,))
        elif change == "reauthorize":
            db.execute(
                "UPDATE hub_source_access SET generation=generation+1 WHERE service_id=%s", (web,)
            )
        else:
            sources.decide(db, grant(db, h.owner, h.pid), web, "revoke", 2)
    assert Runner(h.database).claim("stale", ["base_init"], oid) is None
    with h.database.connect() as db:
        assert (
            db.execute("SELECT status FROM hub_operation WHERE id=%s", (oid,)).fetchone()["status"]
            == "denied"
        )
        assert (
            db.execute("SELECT status FROM hub_base_refresh WHERE operation_id=%s", (oid,)).fetchone()[
                "status"
            ]
            == "superseded"
        )


def test_read_secondary_from_a_bound_operation_and_recheck_both_grants(hub, api):
    h = hub
    web = pair(h)
    cron = add(h, "cron", "api")
    approve(h, cron, "api", TIP)
    with h.database.connect() as db, db.transaction():
        oid = base.initialize(db, grant(db, h.owner, h.pid), web, PIN)
    runner = Runner(h.database)
    op = runner.guard(runner.claim("checkout", ["base_init"], oid))
    assert {k: v["sha"] for k, v in op["intent"]["base_inputs"].items()} == {
        web: PIN,
        h.sid: TIP,
        cron: TIP,
    }
    reader = AppSource(sources.Registry(h.database), None, api.jwt)
    api.tree["tree"] = api.tree["tree"][:2]
    assert reader.read_base(op, h.sid) == (TIP, {"app/run": RAW})
    assert f"/git/commits/{TIP}" in api.calls
    before = len(api.calls)
    with pytest.raises(Problem):
        reader.read_base(op, "other")
    with h.database.connect() as db, db.transaction():
        sources.decide(db, grant(db, h.owner, h.pid), cron, "revoke", 2)
    with pytest.raises(Problem):
        reader.read_base(op, h.sid)
    assert len(api.calls) == before


def test_refresh_pins_prior_web_and_rejects_a_different_build(hub):
    h = hub
    web = pair(h)
    prepare(h)

    class ProjectBuild(Build):
        def build(self, op, guard):
            self.inputs = op["intent"]["base_inputs"]
            return super().build(op, guard) | {
                "source_commits": {h.sid: op["intent"]["commit_sha"], web: self.web}
            }

    builder = ProjectBuild()

    def run(sha, reported):
        builder.web = reported

        def tip(*args):
            return sha

        with h.database.connect() as db, db.transaction():
            assert base.queue_tip(db, h.pid, h.sid, sha)
            oid = base.stage(db, grant(db, h.owner, h.pid), tip)
        return Worker(h.database, "publish", {"base": base.Publisher(builder, tip)}).tick(oid)

    result = run(TIP, PIN)
    assert result["status"] == "completed"
    assert {s["id"]: s["base_build"] for s in h.get(h.path + "/services")["items"]} == {
        h.sid: {"status": "published", "sha": TIP},
        web: {"status": "published", "sha": PIN},
    }
    with h.database.connect() as db:
        assert not base.queue_tip(db, h.pid, web, PIN)
        db.execute("UPDATE hub_source_access SET tip=%s WHERE service_id=%s", (TIP, web))
    assert run("d" * 40, TIP)["status"] == "held"
    assert builder.inputs[web]["sha"] == PIN
    with h.database.connect() as db:
        assert (
            db.execute("SELECT point_id FROM hub_base WHERE project_id=%s", (h.pid,)).fetchone()[
                "point_id"
            ]
            == result["receipt"]["point_id"]
        )
