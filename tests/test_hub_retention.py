from datetime import datetime, timedelta, timezone

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import action, advance, new, prepare

from server.db import uid
from server.hub import retention
from server.hub.identity import Problem, grant
from server.hub.lifecycle import retain
from server.hub.worker import Worker


class Provider:
    project = staticmethod(retention.project)

    def __init__(self, h):
        self.h = h
        self.events = []
        self.removed = {}

    def apply(self, op, guard):
        guard()
        h = self.h
        pid, eid, kind = op["project_id"], op["environment_id"], op["kind"]
        self.events.append(kind)
        snap = op["intent"].get("point_id")
        if kind == "archive_freeze":
            snap = uid("point")
            with h.database.connect() as db, db.transaction():
                rid = db.execute(
                    "SELECT revision_id FROM hub_environment WHERE id=%s", (eid,)
                ).fetchone()["revision_id"]
                manifest = {
                    "environment_id": eid,
                    "revision_id": rid,
                    "ready": True,
                    "generation": op["generation"],
                    "memory": "frozen",
                    "disks": dict(boot="os", postgres="pg", redis="redis"),
                }
                retain(db, pid, eid, snap, manifest, datetime.now(timezone.utc))
        return {
            "operation_id": op["id"],
            "generation": op["generation"],
            "external_id": uid("vm"),
            "digest": op["digest"],
            "released": kind == "archive_release",
            "point_id": snap,
            "frozen": kind == "archive_freeze",
            "ready": True,
            "isolated": True,
            "production_access": False,
        }

    def lookup(self, pid, snap, key):
        return self.removed.get(key)

    def remove(self, pid, snap, key):
        assert key not in self.removed
        self.removed[key] = dict(project_id=pid, point_id=snap, request_key=key, removed=True)
        if len(self.removed) == 1:
            raise TimeoutError()
        return self.removed[key]


def reviewed(h, path):
    action(h, path, "approve_plan")
    advance(h, path, "agent")
    advance(h, path, "qa")
    action(h, path, "share_preview")
    return advance(h, path, "preview")


def test_archives_all_versions_before_freeing_compute_and_preserves_borrowers(hub):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    v1 = reviewed(h, path)
    action(h, path, "revise")
    assert h.get("")["reviews"] == []
    task = reviewed(h, path)
    tid, eid = task["id"], task["environment_id"]
    assert task["candidate_id"] != v1["candidate_id"]
    assert task["candidates"][1]["shared"]
    action(h, path, "archive")
    provider = Provider(h)
    worker = Worker(
        h.database, "retention", {k: provider for k in ("archive_freeze", "archive_release", "restore")}
    )
    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid)
        jobs = retention.stage(db, access, tid)
        assert len(jobs) == 3 and jobs == retention.stage(db, access, tid)
    for job in jobs[:2]:
        assert worker.tick(job)["status"] == "completed"
    assert not h.get(path)["expires_at"]
    assert worker.tick(jobs[2])["status"] == "completed"
    with h.database.connect() as db, db.transaction():
        assert retention.stage(db, access, tid) == []
        releases = db.execute(
            "SELECT id FROM hub_operation WHERE project_id=%s AND kind='archive_release'", (h.pid,)
        ).fetchall()
        assert len(releases) == 3
    for row in releases:
        assert worker.tick(row["id"])["status"] == "completed"
    assert provider.events == ["archive_freeze"] * 3 + ["archive_release"] * 3
    with h.database.connect() as db, db.transaction():
        restore = retention.request_restore(db, access, tid, eid, "restore-key")
        assert retention.request_restore(db, access, tid, eid, "restore-key") == restore
        deadline = db.execute("SELECT expires_at FROM hub_task WHERE id=%s", (tid,)).fetchone()[
            "expires_at"
        ]
        assert retention.collect(db, h.pid, deadline - timedelta(seconds=1)) == []
        borrower = db.execute(
            "SELECT environment_id FROM hub_operation WHERE id=%s", (restore,)
        ).fetchone()["environment_id"]
    assert worker.tick(restore)["status"] == "completed"
    with h.database.connect() as db, db.transaction():
        due = retention.collect(db, h.pid, deadline)
        assert len(due) == 2
        with pytest.raises(Problem):
            retention.pin(db, h.pid, due[0]["point_id"], tid, "late")
        with pytest.raises(Problem):
            retention.request_restore(db, access, tid, eid, "late-restore")
    with pytest.raises(TimeoutError):
        retention.reclaim(h.database, access, provider)
    assert retention.reclaim(h.database, access, provider) == 2
    assert len(provider.removed) == 2
    with h.database.connect() as db, db.transaction():
        db.execute("UPDATE hub_environment SET status='retired' WHERE id=%s", (borrower,))
    assert retention.reclaim(h.database, access, provider) == 1
    assert retention.reclaim(h.database, access, provider) == 0
    assert len(h.get(path)["candidates"]) == 2
