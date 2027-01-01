"""PostgreSQL, Hub routes, single-dispatch workers and an isolated HTTP preview."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_preview import lab as lab
from test_hub_preview import open_preview, redeem, ticket
from test_hub_workflow import action, advance

from server.db import uid
from server.hub import retention
from server.hub.hibernate import Hibernate
from server.hub.identity import grant
from server.hub.lifecycle import enable
from server.hub.points import Points
from server.hub.worker import Worker


class Checkpoint:
    project = staticmethod(Hibernate.project)

    def __init__(self, h):
        self.h = h

    def apply(self, op, guard):
        guard()
        eid = op["environment_id"]
        with self.h.database.connect() as db:
            revision = db.execute(
                "SELECT revision_id FROM hub_environment WHERE id=%s", (eid,)
            ).fetchone()["revision_id"]
        snap = uid("point")
        manifest = dict(
            capture_id=op["id"],
            generation=op["generation"],
            environment_id=eid,
            revision_id=revision,
            ready=True,
            memory="state",
            disks=dict(boot="os", postgres="pg", redis="cache"),
        )
        return dict(
            operation_id=op["id"],
            generation=op["generation"],
            external_id=snap,
            point_id=snap,
            digest=op["digest"],
            manifest=manifest,
            released=True,
            frozen=True,
            captured_at=datetime.now(timezone.utc).isoformat(),
        )


class Platform:
    def __init__(self):
        self.created = []

    def fork(self, op, snapshot, guard):
        guard()
        mid = uid("vm")
        self.created.append((mid, snapshot["id"]))
        return dict(
            operation_id=op["id"],
            point_id=snapshot["id"],
            environment_id=op["environment_id"],
            generation=op["generation"],
            machine_id=mid,
            ready=True,
            isolated=True,
            production_access=False,
        )


def worker(h, platform=None):
    return Worker(
        h.database,
        "power-test",
        {
            "preview_suspend": Checkpoint(h),
            "preview_resume": Points(h.database, platform, None),
        },
    )


def start(h, token=None, **kwargs):
    return h.post(
        h.path + "/preview/fixed/" + h.fixed["id"] + "/suspend",
        {"digest": h.fixed["digest"]},
        token,
        **kwargs,
    )


def environment(h):
    with h.database.connect() as db:
        return db.execute(
            """SELECT e.* FROM hub_candidate c JOIN hub_environment e ON e.id=c.preview_id
             WHERE c.project_id=%s AND c.id=%s""",
            (h.pid, h.fixed["id"]),
        ).fetchone()


def suspend(h):
    call = start(h, key="stop")
    assert start(h, key="stop") == call
    assert worker(h).tick(call["id"])["status"] == "completed"
    env = environment(h)
    assert env["status"] == "suspended"
    return env["id"]


WAKING = {"status": "waking", "retry_after_ms": 1000}


def wakes(h, eid):
    with h.database.connect() as db:
        return db.execute(
            "SELECT id, status, intent FROM hub_operation WHERE environment_id = %s AND kind = %s",
            (eid, "preview_resume"),
        ).fetchall()


def test_parallel_tickets_issue_one_wake(lab):
    h = lab
    eid = suspend(h)
    before = len(wakes(h, eid))
    barrier = Barrier(2)

    def request(token, key):
        barrier.wait(timeout=10)
        return ticket(h, token=token, key=key, status=202)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(request, h.token, "wake-first"),
            pool.submit(request, h.dev, "wake-second"),
        ]
        bodies = [future.result(timeout=20) for future in futures]

    assert bodies == [WAKING, WAKING]
    assert len(wakes(h, eid)) == before + 1
    ticket(h, live=True, key="wake-first", status=409)
    ticket(h, key="wake-first", status=202)
    assert len(wakes(h, eid)) == before + 1


@pytest.mark.parametrize(
    "case,status",
    [("wrong-digest", 409), ("unauthorized", 404)],
)
def test_rejected_ticket_does_not_wake(lab, case, status):
    h = lab
    eid = suspend(h)
    before = len(wakes(h, eid))

    if case == "wrong-digest":
        wrong = "0" * 64 if h.fixed["digest"] != "0" * 64 else "1" * 64
        ticket(h, candidate=dict(h.fixed, digest=wrong), key=case, status=status)
    else:
        ticket(h, token=h.dev2, key=case, status=status)

    assert len(wakes(h, eid)) == before


def test_wake_preserves_candidate_and_fences_access(lab):
    h = lab
    h.member("viewer")
    original = environment(h)
    old = open_preview(h, token=h.dev)
    unused = ticket(h)
    start(h, h.dev, status=403)
    eid = suspend(h)
    assert old.get("/").status_code == 404 and redeem(old, unused).status_code == 404
    assert h.accessed == [] and wakes(h, eid) == []
    sleeping = environment(h)
    assert sleeping["source_point"] != original["source_point"]
    assert ticket(h, h.dev, key="poll", status=202) == WAKING
    assert ticket(h, h.dev, key="poll", status=202) == WAKING
    assert ticket(h, h.token, status=202) == WAKING
    (wake,) = wakes(h, eid)
    platform = Platform()
    job = worker(h, platform).tick(wake["id"])
    assert job["status"] == "completed"
    assert platform.created == [(job["receipt"]["external_id"], sleeping["source_point"])]
    current = environment(h)
    assert current["status"] == "ready" and current["generation"] > original["generation"]
    assert original["source_point"] == current["source_point"]
    assert old.get("/").status_code == 404 and redeem(old, unused).status_code == 404
    fresh = ticket(h, h.dev, key="poll")
    ticket(h, h.dev, key="poll", status=409)
    assert fresh["origin"] != unused["origin"]
    visitor = TestClient(h.gateway, base_url=fresh["origin"])
    assert redeem(visitor, fresh).status_code == 200
    assert visitor.get("/").status_code == 200
    assert h.accessed[-1].vm_id == platform.created[0][0]
    assert h.accessed[-1].revision == h.fixed["digest"]
    assert h.accessed[-1].environment_id == eid
    assert len(h.routes) == 1
    with h.database.connect() as db:
        assert retention.collect(db, h.pid) == []
    second = start(h)
    assert worker(h).tick(second["id"])["status"] == "completed"
    with h.database.connect() as db:
        assert [r["point_id"] for r in retention.collect(db, h.pid)] == [sleeping["source_point"]]


def test_queued_wake_rechecks_membership_and_allows_fresh_request(lab):
    h = lab
    eid = suspend(h)
    ticket(h, h.dev, status=202)
    (op,) = wakes(h, eid)
    h.member("revoked")
    platform = Platform()
    assert worker(h, platform).tick(op["id"]) is None
    assert not platform.created and environment(h)["status"] == "suspended"
    ticket(h, h.dev, status=404)
    assert ticket(h, status=202) == WAKING
    (new,) = [j for j in wakes(h, eid) if j["status"] == "queued"]
    assert worker(h, platform).tick(new["id"])["status"] == "completed"
    assert len(platform.created) == 1


def test_queued_suspend_denial_does_not_orphan_preview(lab):
    h = lab
    ready = environment(h)
    op = start(h)
    ticket(h, status=202)
    with h.database.connect() as db:
        enable(db, grant(db, h.owner, h.pid), "previews", False, "disabled")
    assert worker(h).tick(op["id"]) is None
    assert environment(h)["generation"] == ready["generation"]
    with h.database.connect() as db:
        enable(db, grant(db, h.owner, h.pid), "previews", True, "enabled")
    ticket(h)
    suspend(h)


@pytest.mark.parametrize("status", ["merged", "abandoned", "archived"])
def test_closed_task_keeps_feedback_but_stops_both_previews(lab, status):
    h = lab
    fixed = open_preview(h)
    live = open_preview(h, live=True)
    path = h.path + "/preview/fixed/" + h.fixed["id"] + "/comments"
    feedback = dict(message="Reviewed v2", version=h.fixed["version"], digest=h.fixed["digest"])
    h.post(path, feedback)
    with h.database.connect() as db:
        db.execute("UPDATE hub_task SET status=%s WHERE id=%s", (status, h.tid))
    task = h.get(h.task_path)
    candidate = task["candidates"][0]
    assert not task["live_preview"] and not candidate["preview"] and candidate["shared"]
    assert [c["message"] for c in candidate["comments"]] == ["Reviewed v2"]
    h.post(path, feedback, status=404)
    ticket(h, status=404)
    ticket(h, live=True, status=404)
    assert fixed.get("/").status_code == live.get("/").status_code == 404
    assert not h.accessed


def test_explicit_archive_does_not_wake_sleeping_preview(lab):
    h = lab
    eid = suspend(h)
    action(h, h.task_path, "archive")
    ticket(h, status=404)
    assert not wakes(h, eid)
    with h.database.connect() as db, db.transaction():
        assert len(retention.stage(db, grant(db, h.owner, h.pid), h.tid)) == 1


def test_archive_during_wake_defers_all_freezes_and_rejects_new_visits(lab):
    h = lab
    eid = suspend(h)
    ticket(h, status=202)
    (op,) = wakes(h, eid)
    action(h, h.task_path, "archive")
    with h.database.connect() as db, db.transaction():
        assert not retention.stage(db, grant(db, h.owner, h.pid), h.tid)
        assert not db.execute(
            "SELECT id FROM hub_operation WHERE kind='archive_freeze' AND project_id=%s", (h.pid,)
        ).fetchall()
    platform = Platform()
    assert worker(h, platform).tick(op["id"]) is None
    assert not platform.created
    ticket(h, status=404)
    with h.database.connect() as db, db.transaction():
        assert len(retention.stage(db, grant(db, h.owner, h.pid), h.tid)) == 1


def test_later_candidate_does_not_follow_old_link(lab):
    h = lab
    eid = suspend(h)
    path = h.task_path
    action(h, path, "revise")
    action(h, path, "approve_plan")
    advance(h, path, "agent")
    advance(h, path, "qa")
    action(h, path, "share_preview")
    latest = advance(h, path, "preview")["candidates"][0]
    assert latest["version"] == 3
    now = ticket(h, candidate=latest)
    ticket(h, status=202)
    (op,) = wakes(h, eid)
    assert worker(h, Platform()).tick(op["id"])["status"] == "completed"
    assert ticket(h)["origin"] != now["origin"]
    assert ticket(h, candidate=latest)["origin"] == now["origin"]
    assert h.get(path)["candidate_id"] == latest["id"]
