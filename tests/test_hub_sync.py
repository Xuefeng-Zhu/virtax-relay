from datetime import datetime, timezone

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import action, advance, new, prepare

from server.db import uid
from server.hub import development, sync, workspace
from server.hub.jobs import Runner
from server.hub.lifecycle import retain
from server.hub.worker import Worker


class Copy:
    def __init__(self, h, conflict, lost):
        self.h, self.conflict, self.lost = h, conflict, lost
        self.staged = {}

    def read(self, op, point):
        info = op["intent"]
        return {
            info["old_base"]: {"api": b"v42"},
            info["prior"]: {"api": b"local"},
            info["new_base"]: {"api": b"v43"} if self.conflict else {"api": b"v42", "other": b"v43"},
        }[point]

    def stage(self, op, files, guard):
        assert files == {"api": b"local", "other": b"v43"}
        guard()
        assert op["id"] not in self.staged
        snap = uid("point")
        h = self.h
        info = op["intent"]
        with h.database.connect() as db, db.transaction():
            rid = db.execute(
                "SELECT revision_id FROM hub_environment WHERE id=%s", (op["environment_id"],)
            ).fetchone()["revision_id"]
            manifest = {
                "environment_id": op["environment_id"],
                "revision_id": rid,
                "ready": True,
                "generation": op["generation"],
                "memory": "ram",
                "disks": dict(boot="boot", postgres="pg", redis="cache"),
                "tree": workspace.tree_digest(files),
                "base_point": info["new_base"],
            }
            retain(db, h.pid, op["environment_id"], snap, manifest, datetime.now(timezone.utc))
        result = dict(
            point_id=snap,
            operation_id=op["id"],
            migration_key=op["id"],
            data_preserved=True,
            isolated=True,
            migrations_applied_once=True,
            tree=workspace.tree_digest(files),
            source_point=info["prior"],
            target_point=info["new_base"],
        )
        self.staged[op["id"]] = result
        if self.lost:
            raise TimeoutError()
        return result

    def lookup(self, op):
        return self.staged.get(op["id"])


@pytest.mark.parametrize("conflict,lost", [(True, False), (False, False), (False, True)])
def test_sync_is_explicit_never_modifies_the_prior_copy(hub, conflict, lost):
    h = hub
    base = prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "suspend")
    suspended = advance(h, path, "suspend")
    assert suspended["actions"] == ["resume"]
    with h.database.connect() as db:
        before = db.execute(
            "SELECT source_point FROM hub_environment WHERE id=%s", (suspended["environment_id"],)
        ).fetchone()["source_point"]
    target = prepare(h, 43)
    assert "sync" in h.get(path)["actions"]
    action(h, path, "sync")
    op = h.get(path)["run_id"]
    copies = Copy(h, conflict, lost)
    worker = Worker(h.database, "sync", {"sync": sync.Sync(copies)})
    assert worker.tick(op)["status"] == ("held" if lost else "completed")
    if lost:
        worker.reconcile(h.pid, op)
    result = h.get(path)
    assert result["status"] == "suspended" and result["base_point"] == (base if conflict else target)
    assert result["base_version"] == (42 if conflict else 43)
    assert len(copies.staged) == (0 if conflict else 1)
    action(h, path, "resume")
    restored = advance(h, path, "resume")
    with h.database.connect() as db:
        source = db.execute(
            "SELECT intent FROM hub_operation WHERE id=%s", (restored["run_id"],)
        ).fetchone()["intent"]["point_id"]
        assert source == (before if conflict else copies.staged[op]["point_id"])
        assert (
            db.execute("SELECT status FROM hub_point WHERE id=%s", (before,)).fetchone()["status"]
            == "ready"
        )


def test_steer_revoked_and_regranted_before_next_step_is_rejected(hub):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    row = h.get(path)
    h.post(
        path + "/actions",
        {"action": "steer", "version": row["version"], "message": "old instruction"},
        h.dev,
    )
    h.member("revoked")
    h.member("developer")
    runner = Runner(h.database)
    lease = runner.claim("editor", ["agent"], row["run_id"])
    with h.database.connect() as db, db.transaction():
        op = runner.guard(lease, db)
        assert development.step(db, op, "write", can_apply=lambda _: True) == []
        assert (
            db.execute("SELECT status FROM hub_steer WHERE run_id=%s", (op["id"],)).fetchone()["status"]
            == "not_applied"
        )


@pytest.mark.parametrize("mode", ["merged", "missing", "changed"])
def test_after_sync_review_uses_new_base_and_preserves_local_files(hub, tmp_path, mode):
    from test_hub_github import grant

    from server.hub.agent import plan_diff
    from server.hub.editors import Editors

    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "suspend")
    advance(h, path, "suspend")
    prepare(h, 43)
    action(h, path, "sync")
    copies = Copy(h, False, False)
    oid = h.get(path)["run_id"]
    assert Worker(h.database, "sync", {"sync": sync.Sync(copies)}).tick(oid)["status"] == "completed"
    action(h, path, "resume")
    advance(h, path, "resume")
    action(h, path, "approve_plan")
    base = {"api": b"v42", "other": b"v43"}
    merged = base | {"api": b"local"}
    builds = []

    def restored(op, point):
        assert point == copies.staged[oid]["point_id"]
        return merged if mode == "merged" else base

    class Model:
        def in_scope(self, text):
            return False

        def propose(self, plan, before, instructions):
            assert before == merged
            return {"test": b"new"}

    def build(op, files):
        builds.append(files)
        tree = workspace.tree_digest(files)
        return dict(
            tree_sha256=tree, image="sha256:" + tree, services=["api"], migrations=[], tests=["test"]
        )

    root = tmp_path.resolve() / "root"
    root.mkdir(mode=0o700)
    driver = Editors(
        h.database,
        root,
        source_reader=lambda op, source: ("a" * 40, base),
        sync_reader=None if mode == "missing" else restored,
        model_reader=lambda op: Model(),
        grant_reader=lambda op: grant(h.pid),
        build=build,
    )
    result = Worker(h.database, "agent", {"agent": driver}).tick(h.get(path)["run_id"])
    if mode != "merged":
        assert result["status"] == "held" and not builds and not list(root.iterdir())
        return
    assert result["status"] == "completed" and builds == [merged | {"test": b"new"}]
    assert result["receipt"]["manifest"]["diff"] == plan_diff(base, builds[0])
