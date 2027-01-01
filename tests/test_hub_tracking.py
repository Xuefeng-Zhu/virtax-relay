"""A missed push or PR delivery must not leave the Development Base permanently stale."""

from contextlib import closing
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace

from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import action, new, prepare

from server.hub import base
from server.hub.identity import digest, grant
from server.hub.lifecycle import enable
from server.hub.orchestrator import Controller
from server.hub_build import northwind_services


class Build:
    def __init__(self):
        self.built = []

    def build(self, op, guard):
        guard()
        cid = op["intent"]["commit_sha"]
        self.built.append((op["service_id"], cid))
        return dict(
            operation_id=op["id"],
            machine_id="vm-" + op["id"],
            commit_sha=cid,
            services=northwind_services(
                {k: "sha256:" + digest([cid, k]) for k in ("web", "api", "worker")}
            ),
            point_id="point-" + op["id"],
            captured_at=datetime.now(UTC).isoformat(),
            memory="ram",
            disks=dict(boot="boot", postgres="pg", redis="redis"),
            synthetic_only=True,
            production_access=False,
            ready=True,
            isolated=True,
        )


def watch(h, builder, tip):
    return Controller(
        h.database,
        h.owner,
        h.pid,
        {"base": base.Publisher(builder, tip)},
        worker_id="watch",
        telemetry=SimpleNamespace(signals=lambda _: (), overloaded=lambda _: True),
    )


def tick(controller):
    controller.tick()
    assert controller.wait_idle(5) and not controller.errors


def add(h, name, repo):
    return h.post(
        h.path + "/services",
        {
            "name": name,
            "kind": "app",
            "source": {"type": "github", "repo": "Xuefeng-Zhu/relay-lab-northwind-" + repo},
        },
    )["id"]


def test_periodic_branch_scan_picks_up_unreported_changes_and_reverts(hub):
    h = hub
    original = prepare(h)
    task = new(h)
    action(h, task, "plan")
    other = add(h, "cron", "api")
    web = add(h, "web", "web")
    h.post(h.path + "/services", {"name": "pg", "kind": "postgres", "source": {"type": "managed"}})
    builder = Build()
    a, b, c = (x * 40 for x in "abc")
    heads = {h.sid: a, other: a, web: b}
    calls = []

    def tip(pid, sid):
        assert pid == h.pid
        calls.append(sid)
        return heads[sid]

    # An ordinary merge and the source scan can see the same commit in different orders.
    with h.database.connect() as db:
        assert base.queue_tip(db, h.pid, h.sid, a)
        assert not base.queue_tip(db, h.pid, other, a)
    with closing(watch(h, builder, tip)) as ctl:
        for _ in range(6):
            tick(ctl)
    assert [sha for sid, sha in builder.built] == [a, b]
    assert h.get(task)["base_point"] == original
    # A new controller has no local poll history. Durable evidence prevents rebuilding.
    calls.clear()
    with closing(watch(h, builder, tip)) as ctl:
        tick(ctl)
        tick(ctl)
    assert len(calls) == 2 and web in calls and len(builder.built) == 2
    for tip_sha in (c, b):
        heads[web] = tip_sha
        with closing(watch(h, builder, tip)) as ctl:
            for _ in range(3):
                tick(ctl)
    assert builder.built == [(h.sid, a), (web, b), (web, c), (web, b)]
    next_task = new(h)
    action(h, next_task, "plan")
    assert h.get(next_task)["base_version"] == 46
    assert h.get(task)["base_point"] == original
    assert not h.get(h.path + "/deployments")["items"]


def test_slow_branch_read_does_not_block_tick_or_survive_revocation(hub):
    h = hub
    prepare(h)
    entered, release = Event(), Event()

    def tip(pid, sid):
        entered.set()
        assert release.wait(5)
        return "a" * 40

    builder = Build()
    with closing(watch(h, builder, tip)) as ctl:
        try:
            ctl.tick()
            assert entered.wait(3)
            ctl.tick()
            assert not ctl.wait_idle(0)
            with h.database.connect() as db:
                db.execute("SET LOCAL lock_timeout='1s'")
                access = grant(db, h.owner, h.pid)
                enable(db, access, "tasks", False, "revoked")
                enable(db, access, "tasks", True, "new gate")
        finally:
            release.set()
        assert ctl.wait_idle(5) and not ctl.errors
    assert not builder.built
    with h.database.connect() as db:
        assert not db.execute("SELECT 1 FROM hub_base_refresh WHERE project_id=%s", (h.pid,)).fetchone()


def test_project_without_recommended_base_is_never_initialized_by_poll(hub):
    h = hub
    with h.database.connect() as db:
        enable(db, grant(db, h.owner, h.pid), "tasks", True, "test")
    builder = Build()
    with closing(watch(h, builder, lambda *_: 1 / 0)) as ctl:
        tick(ctl)
    assert not builder.built
