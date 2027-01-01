"""End-to-end Hub API and worker protocol with deterministic, disconnected provider doubles."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub

from durable.engine import UnknownOutcome
from server.db import uid
from server.hub import development, operations
from server.hub.catalog import record
from server.hub.identity import Problem, digest, grant
from server.hub.jobs import Runner
from server.hub.lifecycle import (
    archive,
    enable,
    recommend,
    release_expired,
    retain,
    retained,
    save_revision,
)
from server.hub_build import northwind_services, revision

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def snapshot(db, h, eid, *, synthetic=True):
    env = db.execute("SELECT * FROM hub_environment WHERE id=%s", (eid,)).fetchone()
    point = uid("point")
    manifest = {
        "environment_id": eid,
        "generation": env["generation"],
        "revision_id": env["revision_id"],
        "memory": "ram",
        "ready": True,
        "disks": dict(boot="boot", postgres="pg", redis="cache"),
        "synthetic_only": synthetic,
        "production_access": False,
    }
    retain(db, h.pid, eid, point, manifest, NOW)
    return point


def release(db, h, version):
    return save_revision(
        db,
        h.pid,
        revision(
            northwind_services({k: "sha256:" + digest(k) for k in ("web", "api", "worker")}, version)
        ),
    )


def prepare(h, version=42, synthetic=True):
    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid)
        rid = release(db, h, version)
        eid = uid("env")
        db.execute(
            """INSERT INTO hub_environment(id,project_id,name,kind,status,revision_id)
            VALUES (%s,%s,'Development Base','development_base','ready',%s)""",
            (eid, h.pid, rid),
        )
        point = snapshot(db, h, eid, synthetic=synthetic)
        recommend(db, h.pid, version, point)
        if version == 42:
            for feature in (
                "tasks",
                "previews",
                "pr",
                "release",
                "recovery",
                "investigation",
                "compensation",
            ):
                if (
                    feature == "release"
                    and db.execute(
                        "SELECT 1 FROM hub_feature WHERE project_id=%s AND feature='release'", (h.pid,)
                    ).fetchone()
                ):
                    continue
                enable(db, access, feature, True, "isolated-test")
            db.execute(
                """UPDATE hub_environment SET status='ready',revision_id=%s
                WHERE id=%s AND status='unconfigured'""",
                (release(db, h, 41), h.eid),
            )
    return point


def new(h):
    name = h.post(
        h.path + "/tasks", {"service_id": h.sid, "name": "Refund", "description": "Refund twice"}, h.dev
    )["id"]
    return h.path + "/tasks/" + name


def action(h, path, name, status=200, **kw):
    row = h.get(path)
    payload = {"action": name, "version": row["version"]}
    if name in ("share_preview", "accept", "open_pr"):
        payload["candidate_id"] = row["candidate_id"]
    return h.post(path + "/actions", payload | kw, status=status)


class Driver:
    project = staticmethod(development.project)

    def __init__(self, h, fail=False):
        self.h = h
        self.fail = fail

    def apply(self, op, guard):
        guard()
        h = self.h
        info = op["intent"]
        receipt = {
            "operation_id": op["id"],
            "digest": op["digest"],
            "generation": op["generation"],
            "external_id": uid("lab"),
            "isolated": True,
            "production_access": False,
            "ready": True,
            "point_id": info.get("point_id"),
        }
        if op["kind"] == "fork":
            with h.database.connect() as db, db.transaction():
                snap = snapshot(db, h, op["environment_id"])
            receipt.update(
                before_point=snap, writes=0, plan="Reproduce and update refund", exploration=["probe"]
            )
        elif op["kind"] == "agent":
            files = {
                "api.py": digest(op["id"]),
                "migrations/1.sql": digest("migration"),
                "tests/refund.py": digest("verify"),
            }
            receipt.update(
                manifest={
                    "repo": "Xuefeng-Zhu/relay-lab-northwind-api",
                    "tree_sha256": digest(files),
                    "branch": "main",
                    "base_sha": "a" * 40,
                    "files": files,
                    "image": "sha256:" + digest(files),
                    "diff": "+ refund",
                    "migrations": ["refund"],
                    "tests": ["refund"],
                    "services": ["api"],
                }
            )
        elif op["kind"] == "qa":
            receipt.update(
                report={
                    "digest": info["digest"],
                    "source_point": info["point_id"],
                    "original_reproduced": True,
                    "postgres": True,
                    "redis": True,
                    "worker": True,
                    "page": True,
                    "migration": True,
                    "tests": not self.fail,
                }
            )
        elif op["kind"] == "preview":
            receipt.update(
                url="https://review.invalid/v2", members_only=True, digest_candidate=info["digest"]
            )
        elif op["kind"] == "suspend":
            with h.database.connect() as db, db.transaction():
                receipt.update(point_id=snapshot(db, h, op["environment_id"]), released=True)
        return receipt


def advance(h, path, kind, fail=False):
    runner = Runner(h.database)
    run = h.get(path)["run_id"]
    lease = runner.claim("lab", [kind], run)
    assert lease
    runner.execute(lease, Driver(h, fail))
    return h.get(path)


def test_planning_fixes_point_on_concurrent_retry_and_switch(hub):
    h = hub
    path = new(h)
    assert h.get(path)["actions"] == []
    action(h, path, "plan", 409)
    assert len(h.get(h.path + "/environments")["items"]) == 1
    prepare(h)

    def submit(_):
        return h.post(path + "/actions", {"action": "plan", "version": 1}, h.dev, key="plan")

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(submit, range(10)))
    assert all(item == results[0] for item in results)
    with pytest.raises(Problem):
        prepare(h, 43, False)
    assert h.get("")["projects"][0]["base_version"] == 42
    prepare(h, 43)
    path2 = new(h)
    action(h, path2, "plan")
    assert h.get(path2)["base_version"] == 43
    assert h.get(path)["base_version"] == 42
    assert len([e for e in h.get(h.path + "/environments")["items"] if e["kind"] == "task"]) == 2
    row = advance(h, path, "fork")
    assert row["status"] == "plan_review" and row["plan"]
    assert row["environment_id"] != h.get(path2)["environment_id"]
    action(h, path, "suspend")
    assert advance(h, path, "suspend")["status"] == "suspended"
    action(h, path, "resume")
    assert advance(h, path, "resume")["environment_id"] == row["environment_id"]


def test_steer_immutable_qa_acceptance_and_single_review_environment(hub):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    row = h.get(path)
    for _ in range(2):
        h.post(
            path + "/actions",
            {"action": "steer", "version": row["version"], "message": "检查重复退款"},
            h.dev,
            key="instruction",
        )
    runner = Runner(h.database)
    lease = runner.claim("lab", ["agent"], row["run_id"])
    with h.database.connect() as db, db.transaction():
        op = runner.guard(lease, db)
        assert development.step(db, op, "one", can_apply=lambda _: True) == ["检查重复退款"]
        assert development.step(db, op, "two", can_apply=lambda _: True) == []
    runner.execute(lease, Driver(h))
    first = advance(h, path, "qa", True)
    assert first["status"] == "running" and first["candidates"][0]["status"] == "failed"
    failed = first["candidates"][0]["qa"]
    assert failed["state"] == "failed" and failed["checks"]["tests"] is False
    action(h, path, "accept", 409)
    advance(h, path, "agent")
    second = advance(h, path, "qa")
    assert second["status"] == "passed"
    passed, prior = second["candidates"]
    assert prior["qa"] == failed
    assert passed["qa"] == {
        "state": "passed",
        "checks": dict.fromkeys(development.QA_CHECKS, True),
        "source_point": failed["source_point"],
        "service_version": 1,
    }
    action(h, path, "share_preview")
    assert h.get(path)["status"] == "preparing_preview"
    ready = advance(h, path, "preview")
    assert h.get(path, h.dev)["candidates"][0]["preview"] == ready["candidates"][0]["preview"]
    assert len([e for e in h.get(h.path + "/environments")["items"] if e["kind"] == "preview"]) == 1
    with h.database.connect() as db:
        candidates = db.execute("SELECT * FROM hub_candidate WHERE task_id=%s", (row["id"],)).fetchall()
        assert (
            len({c["source_point"] for c in candidates}) == 1
            and len({c["qa_id"] for c in candidates}) == 2
        )
    review = h.get("")["reviews"][0]
    action(h, path, "open_pr", 409)
    action(h, path, "accept", 409, candidate_id=first["candidate_id"], review_id=review["id"])
    action(h, path, "accept", review_id=review["id"])
    assert h.get("")["reviews"] == []
    assert h.get(path)["status"] == "accepted"
    action(h, path, "open_pr")
    assert h.get(path)["status"] == "delivering"
    assert not h.get(h.path + "/deployments")["items"]


@pytest.mark.parametrize(
    "damage", ["service", "flag", "extra", "point", "audit", "missing", "duplicate"]
)
def test_review_requires_the_exact_completed_qa(hub, damage):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    advance(h, path, "agent")
    task = advance(h, path, "qa")
    action(h, path, "share_preview")
    advance(h, path, "preview")
    review = h.get("")["reviews"][0]
    with h.database.connect() as db:
        if damage == "service":
            db.execute("UPDATE hub_service SET version=version+1 WHERE id=%s", (h.sid,))
        elif damage in ("extra", "flag"):
            patch = '{"worker":1}' if damage == "flag" else '{"private":"never-expose-this"}'
            db.execute(
                "UPDATE hub_candidate SET report=report || %s::jsonb WHERE id=%s",
                (patch, task["candidate_id"]),
            )
        elif damage == "point":
            db.execute("UPDATE hub_task SET before_point=base_point WHERE id=%s", (task["id"],))
        elif damage == "missing":
            db.execute("UPDATE hub_operation SET status='held' WHERE id=%s", (task["run_id"],))
        elif damage == "audit":
            db.execute(
                "UPDATE hub_audit SET detail='{}' WHERE event='completed' AND object_id=%s",
                (task["run_id"],),
            )
        else:
            db.execute(
                """INSERT INTO hub_audit(actor_id,project_id,event,object_id,detail)
                SELECT actor_id,project_id,event,object_id,detail FROM hub_audit
                WHERE event='completed' AND object_id=%s""",
                (task["run_id"],),
            )
    changed = h.get(path)
    assert changed["candidates"][0]["qa"]["state"] == "unverified"
    assert "never-expose-this" not in str(changed)
    assert "accept" not in changed["actions"] and "revise" in changed["actions"]
    action(h, path, "accept", 409, review_id=review["id"])
    assert h.get("")["reviews"] == [review] and h.get(path)["status"] == "review"


def test_outdated_qa_cannot_create_a_preview(hub):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    advance(h, path, "agent")
    advance(h, path, "qa")
    with h.database.connect() as db:
        db.execute("UPDATE hub_service SET version=version+1 WHERE id=%s", (h.sid,))
    action(h, path, "share_preview", 409)
    assert "share_preview" not in h.get(path)["actions"]
    assert not any(e["kind"] == "preview" for e in h.get(h.path + "/environments")["items"])
    action(h, path, "revise")
    assert h.get(path)["status"] == "plan_review"


@pytest.mark.parametrize("damage", ["service", "receipt"])
def test_unstarted_preview_does_not_consume_invalid_qa(hub, damage):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    advance(h, path, "agent")
    passed = advance(h, path, "qa")
    action(h, path, "share_preview")
    run = h.get(path)["run_id"]
    with h.database.connect() as db:
        if damage == "service":
            db.execute("UPDATE hub_service SET version=version+1 WHERE id=%s", (h.sid,))
        else:
            db.execute(
                "UPDATE hub_operation SET receipt=receipt-'report' WHERE id=%s", (passed["run_id"],)
            )
    assert Runner(h.database).claim("lab", ["preview"], run) is None
    task = h.get(path)
    assert task["status"] == "passed" and "share_preview" not in task["actions"]
    assert task["candidates"][0]["qa"]["state"] == "unverified"
    assert h.get("")["reviews"] == []
    with h.database.connect() as db:
        assert db.execute(
            """SELECT e.status,c.preview_id FROM hub_operation o
            JOIN hub_environment e ON e.id=o.environment_id
            JOIN hub_candidate c ON c.id=o.intent->>'candidate_id' WHERE o.id=%s""",
            (run,),
        ).fetchone() == dict(status="retired", preview_id=None)
    action(h, path, "revise")


def test_retention_and_project_disable(hub):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    task = advance(h, path, "fork")
    action(h, path, "suspend")
    advance(h, path, "suspend")
    eid = task["environment_id"]
    with h.database.connect() as db, db.transaction():
        access = grant(db, h.owner, h.pid)
        db.execute("UPDATE hub_task SET status='abandoned' WHERE id=%s", (task["id"],))
        task = record(db, h.pid, "tasks", task["id"])
        point = snapshot(db, h, eid)
        archive(db, task, {eid: point}, NOW)
        assert retained(db, access, task["id"], eid, NOW + timedelta(hours=167)) == point
        with pytest.raises(Problem):
            retained(db, access, task["id"], eid, NOW + timedelta(hours=168))
        assert not release_expired(db, NOW + timedelta(hours=167))
        assert len(release_expired(db, NOW + timedelta(days=7))) == 1
        assert not release_expired(db, NOW + timedelta(days=7))
    path = new(h)
    action(h, path, "plan")
    with h.database.connect() as db, db.transaction():
        enable(db, grant(db, h.owner, h.pid), "tasks", False, "pause")
    assert Runner(h.database).claim("disabled", ["fork"], h.get(path)["run_id"]) is None
    assert h.get(path)["actions"] == []


def observe(h):
    signal = {
        "project_id": h.pid,
        "environment_id": h.eid,
        "service_id": h.sid,
        "deployment_id": "v42",
        "at": 500,
        "id": "e1",
        "kind": "missing_order",
        "object_id": "1",
    }
    with h.database.connect() as db, db.transaction():
        iid = operations.observe(db, h.pid, signal)
        assert operations.observe(db, h.pid, signal) == iid
        assert not db.execute(
            "SELECT 1 FROM hub_outbox WHERE incident_id=%s AND action='recover'", (iid,)
        ).fetchone()
        for n in range(2, 17):
            assert operations.observe(db, h.pid, dict(signal, id=f"e{n}", object_id=str(n))) == iid
        effects = db.execute("SELECT action FROM hub_outbox WHERE incident_id=%s", (iid,)).fetchall()
        assert sorted(e["action"] for e in effects) == ["capture", "notify", "recover"]
    return iid


class Business:
    def __init__(self, unknown=False):
        self.calls = {}
        self.unknown = unknown

    def execute(self, action, item, key):
        assert key not in self.calls
        self.calls[key] = item
        if item == "13":
            raise TimeoutError
        return self.lookup(key)

    def lookup(self, key):
        if self.unknown and self.calls[key] == "13":
            return None
        return {"applied": True, "key": key}


@pytest.mark.parametrize("unknown", [True, False])
def test_incident_compensation_and_release_are_independent(hub, unknown):
    h = hub
    prepare(h)
    iid = observe(h)
    path = h.path + "/incidents/" + iid
    impact = h.get(path)
    assert impact["severity"] == "P1" and impact["status"] == "queued" and "internal" not in impact
    with h.database.connect() as db, db.transaction():
        operations.scope_compensation(db, h.pid, iid, "reconcile_refund", ["1"])
        operations.scope_compensation(db, h.pid, iid, "reconcile_refund", [str(n) for n in range(1, 17)])
        did = operations.deployment(db, h.pid, h.sid, h.eid, release(db, h, 42))
        proof = {
            "authorized_repo": "Xuefeng-Zhu/relay-lab-northwind-api",
            "version": "v42",
            "budget": 3,
            "reproduced": True,
            "sanitized_case": "a" * 64,
        }
        access = grant(db, h.owner, h.pid)
        task = operations.repair(db, access, iid, proof)
        assert task and operations.repair(db, access, iid, proof) == task
    reviews = {r["kind"]: r for r in h.get("")["reviews"]}
    assert len(reviews) == 2
    business = Business(unknown)
    driver = operations.Compensation(h.database, business)
    runner = Runner(h.database)
    assert not runner.claim("none", ["compensate"]) and not business.calls
    action(h, path, "approve_compensation", 409, review_id=reviews["deployment"]["id"])
    action(h, path, "approve_compensation", review_id=reviews["compensation"]["id"])
    assert len(h.get("")["reviews"]) == 1
    lease = runner.claim("billing", ["compensate"])
    if unknown:
        with pytest.raises(UnknownOutcome):
            runner.execute(lease, driver)
        assert h.get(path)["compensation_status"] == "unknown"
        assert not runner.claim("billing", ["compensate"])
        assert runner.reconcile(h.pid, lease.run_id, driver) is None
        before = len(business.calls)
        business.unknown = False
        result = runner.reconcile(h.pid, lease.run_id, driver)
        assert result["reconciled"] and len(business.calls) == before
        runner.execute(runner.claim("billing", ["compensate"]), driver)
        assert len(business.calls) == 16 and h.get(path)["compensation_status"] == "completed"
    else:
        runner.execute(lease, driver)
        assert len(business.calls) == 16 and h.get(path)["compensation_status"] == "completed"
    deployment = h.path + "/deployments/" + did
    action(
        h,
        deployment,
        "approve_deployment",
        409,
        environment_id="different",
        review_id=reviews["deployment"]["id"],
    )
    with h.database.connect() as db:
        db.execute("UPDATE hub_environment SET generation=generation+1 WHERE id=%s", (h.eid,))
    action(
        h,
        deployment,
        "approve_deployment",
        409,
        environment_id=h.eid,
        review_id=reviews["deployment"]["id"],
    )
    assert len(h.get("")["reviews"]) == 1


@pytest.mark.parametrize("mode", ["normal", "lost", "unreadable", "unauthorized", "scope"])
def test_approved_multifile_edit_and_reconciliation(hub, mode):
    from server.hub.agent import Editor
    from server.hub.workspace import tree_digest
    from server.hub_build import source_for

    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    row = h.get(path)
    binding = source_for("api", h.pid, 1, 1)
    source = {k: binding[k] for k in ("repo_id", "repo", "branch", "directory")}

    class Workspace:
        files = {"api.py": b"v1"}
        old = dict(files)
        calls = 0
        base_sha = "a" * 40
        repo = binding["repo"] if mode != "unauthorized" else "different/repo"
        offline = False

        def read(self, op):
            if self.offline:
                raise TimeoutError
            return dict(self.files)

        def read_tree(self, op, old):
            return self.old

        def compare_and_set(self, op, old, after):
            assert old == tree_digest(self.files)
            self.calls += 1
            self.files = after
            if mode == "unreadable":
                self.offline = True
            if mode in ("lost", "unreadable"):
                raise TimeoutError

    class Agent:
        def in_scope(self, text):
            return mode != "scope"

        def propose(self, plan, before, instructions):
            return {"api.py": b"v2", "test.py": b"tests", "db/02.sql": b"migration"}

    def build(op, files):
        return dict(
            tree_sha256=tree_digest(files),
            image="sha256:" + tree_digest(files),
            migrations=["02"],
            tests=["refund"],
            services=["api"],
        )

    session = Workspace()
    editor = Editor(
        h.database,
        session,
        Agent(),
        build,
        lambda op: dict(
            project_id=h.pid,
            source=binding,
            installation_id=1,
            generation=1,
            repositories=[source],
            active=True,
            write_repo_id=binding["repo_id"],
        ),
    )
    if mode == "scope":
        action(h, path, "steer", message="Change a different repository")
    runner = Runner(h.database)
    lease = runner.claim("editor", ["agent"], row["run_id"])
    if mode in ("unreadable", "unauthorized", "scope"):
        with pytest.raises(UnknownOutcome):
            runner.execute(lease, editor)
        if mode != "unreadable":
            assert session.calls == 0
            if mode == "scope":
                assert h.get(path)["status"] == "plan_review"
            return
        session.offline = False
        runner.reconcile(h.pid, lease.run_id, editor)
    else:
        runner.execute(lease, editor)
    assert session.calls == 1 and len(session.files) == 3
    assert h.get(path)["status"] == "testing"
    assert "db/02.sql" in h.get(path)["candidates"][0]["diff"]
