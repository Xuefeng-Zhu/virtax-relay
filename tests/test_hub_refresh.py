from datetime import datetime, timezone

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import action, new, prepare

from server.hub import base
from server.hub.identity import digest, grant
from server.hub.worker import Worker
from server.hub_build import northwind_services


@pytest.mark.parametrize("mode", ["pass", "contaminated", "moved", "lost"])
def test_merge_refresh_is_clean_single_and_no_automatic_production(hub, mode):
    h = hub
    original = prepare(h)
    path = new(h)
    action(h, path, "plan")
    latest = "b" * 40

    class Build:
        result = None
        count = 0

        def build(self, op, guard):
            nonlocal latest
            guard()
            self.count += 1
            self.result = dict(
                operation_id=op["id"],
                machine_id="vm-" + h.pid,
                commit_sha=latest,
                services=northwind_services(
                    {k: "sha256:" + digest(k) for k in ("web", "api", "worker")}, 43
                ),
                point_id="point-" + h.pid,
                captured_at=datetime.now(timezone.utc).isoformat(),
                memory="ram",
                disks=dict(boot="boot", postgres="pg", redis="redis"),
                synthetic_only=True,
                production_access=mode == "contaminated",
                ready=True,
                isolated=True,
            )
            if mode == "lost":
                raise TimeoutError()
            if mode == "moved":
                latest = "c" * 40
            return self.result

        def lookup(self, op):
            return self.result

    builder = Build()

    def tip(pid, sid):
        assert (pid, sid) == (h.pid, h.sid)
        return latest

    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid)
        db.execute(
            "INSERT INTO hub_base_refresh(project_id,service_id,commit_sha) VALUES (%s,%s,%s)",
            (h.pid, h.sid, "a" * 40),
        )
        assert not base.stage(db, access, tip)
        oid = base.stage(db, access, tip)
        assert oid and not base.stage(db, access, tip)
    worker = Worker(h.database, "publish", {"base": base.Publisher(builder, tip)})
    result = worker.tick(oid)
    assert result["status"] == ("completed" if mode in ("pass", "moved") else "held")
    if mode == "lost":
        assert worker.reconcile(h.pid, oid)
    assert builder.count == 1
    assert h.get(path)["base_point"] == original
    other = new(h)
    action(h, other, "plan")
    assert h.get(other)["base_version"] == (43 if mode in ("pass", "lost") else 42)
    assert not h.get(h.path + "/deployments")["items"]


def test_task_uses_service_revision_from_its_own_base(hub):
    from test_hub_tracking import Build, add
    from test_hub_workflow import advance

    from server.hub.identity import Problem
    from server.hub.jobs import Runner
    from server.hub.lifecycle import point
    from server.hub_build import source_for

    h = hub
    prepare(h)
    cron = add(h, "cron", "api")
    web = add(h, "web", "web")
    a, b, c = (x * 40 for x in "abc")
    auth = source_for("api", h.pid, 1, 1)

    class ProjectBuild(Build):
        def build(self, op, guard):
            return super().build(op, guard) | {"source_commits": {web: b}}

    with h.database.connect() as db, db.transaction():
        assert web not in base.source_pins(db, h.pid, h.sid, a, {})
        for invalid in ({cron: b}, {h.sid: c}, {"unknown": b}, {web: "main"}):
            with pytest.raises(Problem):
                base.source_pins(db, h.pid, h.sid, a, invalid)

    def publish(sha):
        def tip(pid, sid):
            return sha

        with h.database.connect() as db, db.transaction():
            access = grant(db, h.owner, h.pid)
            assert base.queue_tip(db, h.pid, h.sid, sha)
            oid = base.stage(db, access, tip)
        out = Worker(h.database, "publish", {"base": base.Publisher(ProjectBuild(), tip)}).tick(oid)
        assert out["status"] == "completed"
        with h.database.connect() as db:
            pins = point(db, h.pid, out["receipt"]["point_id"])["manifest"]["sources"]
            assert {sid: pin["sha"] for sid, pin in pins.items()} == {h.sid: sha, cron: sha, web: b}

    publish(a)
    task = new(h)
    action(h, task, "plan")
    advance(h, task, "fork")
    publish(c)
    action(h, task, "approve_plan")
    runner = Runner(h.database)
    op = runner.guard(runner.claim("agent", ["agent"], h.get(task)["run_id"]))
    read = base.revision_reader(h.database)
    assert read(op, auth) == a
    for key in ("repo", "branch", "directory", "project_id", "service"):
        with pytest.raises(Problem):
            read(op, dict(auth, **{key: "other"}))
