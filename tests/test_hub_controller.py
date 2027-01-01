"""Real postgres. No VM provider is installed in the Hub API process."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from test_hub_w1_c01 import seed_history

from durable.engine import Conflict, UnknownOutcome
from server.app import application
from server.db import DB
from server.hub.catalog import create_project, decide, request_review, reviews
from server.hub.history import import_line
from server.hub.identity import Problem, authenticate, digest, grant, issue
from server.hub.jobs import Runner, enqueue
from server.hub.lifecycle import enable
from server.hub.models import Project
from server.hub.store import migrate
from server.local import postgres


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    with postgres(tmp_path_factory.mktemp("hub") / "ledger") as url:
        db = DB(url)
        migrate(db)
        yield db


class Hub:
    def __init__(self, database):
        self.database = database
        self.client = TestClient(application(database.url, "hub"))
        with database.connect() as db, db.transaction():
            self.owner, self.workspace, self.token = issue(db, "owner")
            self.user, _, self.dev = issue(db, "developer", "developer", self.workspace)
            self.other, _, self.dev2 = issue(db, "developer", "developer", self.workspace)
        self.pid = self.post("/projects", {"name": "Northwind", "workspace_id": self.workspace})["id"]
        self.path = "/projects/" + self.pid
        self.member("developer")
        self.sid = self.post(
            self.path + "/services",
            {
                "name": "api",
                "kind": "app",
                "source": {"type": "github", "repo": "Xuefeng-Zhu/relay-lab-northwind-api"},
            },
        )["id"]
        self.eid = self.get(self.path + "/environments")["items"][0]["id"]

    def member(self, role):
        return self.post(self.path + "/members", {"actor_id": self.user, "role": role})

    def post(self, path, body, token=None, *, key=None, status=200):
        result = self.client.post(
            "/api/hub" + path,
            json=body,
            headers={
                "Authorization": "Bearer " + (token or self.token),
                "Idempotency-Key": key or str(uuid4()),
            },
        )
        assert result.status_code == status, result.text
        return result.json()

    def get(self, path, token=None, status=200):
        result = self.client.get(
            "/api/hub" + path, headers={"Authorization": "Bearer " + (token or self.token)}
        )
        assert result.status_code == status, result.text
        return result.json()

    def enqueue(self, key="one", intent=None):
        with self.database.connect() as db, db.transaction():
            if not db.execute("SELECT 1 FROM hub_feature WHERE project_id=%s", (self.pid,)).fetchone():
                enable(db, grant(db, self.owner, self.pid), "tasks", True, "test")
            return enqueue(
                db,
                grant(db, self.user, self.pid),
                key,
                "fork",
                self.eid,
                intent or {"copy": "first"},
                sid=self.sid,
            )


@pytest.fixture
def hub(database):
    h = Hub(database)
    yield h
    h.client.close()


def test_attach_legacy_twice_restart(tmp_path):
    with postgres(tmp_path / "old") as url:
        database = DB(url)

        def snapshot():
            with database.connect() as db:
                return [
                    db.execute(
                        f"SELECT count(*) n,md5(jsonb_agg(t)::text) hash FROM {table} t"
                    ).fetchone()
                    for table in (
                        "runs",
                        "ws_lines",
                        "operations",
                        "fleet_mode",
                        "cloud_workspaces",
                        "fleet_jobs",
                    )
                ]

        with database.connect() as db:
            seed_history(db)
        before = snapshot()
        with pytest.raises(RuntimeError):
            migrate(database)
        for _ in range(3):
            application(url, "hub", hub_attached=True)
        assert before == snapshot()
        with database.connect() as db:
            db.execute("UPDATE fleet_mode SET cloud=false")
        with pytest.raises(RuntimeError):
            migrate(database, attached=True)


def test_history_by_explicit_inventory(tmp_path):
    with postgres(tmp_path / "old") as url:
        database = DB(url)
        with database.connect() as db:
            item = seed_history(db)
        migrate(database, attached=True)
        with database.connect() as db, db.transaction():
            _, workspace, token = issue(db, "owner")
            actor = authenticate(db, "Bearer " + token)
            pid, other = [
                create_project(db, actor, Project(name=n, workspace_id=workspace))["id"]
                for n in ("A", "B")
            ]
            for _ in range(2):
                assert import_line(db, pid, "atlas", item["id"], digest(item)) == ["read_only"]
            with pytest.raises(Problem):
                import_line(db, other, "atlas", item["id"], digest(item))
            with pytest.raises(Problem):
                import_line(db, other, "cedar", item["id"], digest(item))
            assert db.execute("SELECT count(*) n FROM hub_history").fetchone()["n"] == 1
            for table in ("dw_runs", "hub_review", "hub_operation"):
                assert not db.execute(f"SELECT 1 FROM {table}").fetchone()
            assert db.execute("SELECT count(*) n FROM hub_member").fetchone()["n"] == 2


def test_separate_modes_secure_default(hub):
    with pytest.raises(ValueError):
        application(hub.database.url, "hub", cloud=True)
    with pytest.raises(RuntimeError):
        hub.database.migrate()
    with pytest.raises(RuntimeError):
        migrate(hub.database, attached=True)
    assert hub.client.get("/api/hub", headers={"x-relay-profile": "atlas-owner"}).status_code == 401
    assert hub.client.get("/api/hub", headers={"Origin": "https://other.invalid"}).status_code == 403
    assert hub.get("")["projects"][0]["dispatch_enabled"] is False
    assert hub.get(hub.path + "/services")["items"][0]["status"] == "unconfigured"


def test_actor_scope_retry_and_revocation(hub):
    assert hub.get("", hub.dev)["user"]["id"] != hub.get("", hub.dev2)["user"]["id"]
    assert hub.get("", hub.dev2)["projects"] == []
    hub.get(hub.path + "/tasks", hub.dev2, 404)
    body = {"name": "Issue", "description": "Reproduce refund", "service_id": hub.sid}
    path = hub.path + "/tasks"
    first = hub.post(path, body, hub.dev, key="issue")
    assert first == hub.post(path, body, hub.dev, key="issue")
    hub.post(path, {**body, "description": "changed"}, hub.dev, key="issue", status=409)
    hub.member("revoked")
    hub.post(path, body, hub.dev, key="issue", status=404)
    hub.get(path, hub.dev, 404)
    hub.member("viewer")
    hub.post(path, body, hub.dev, key="issue", status=403)
    assert len(hub.get(path, hub.dev)["items"]) == 1


def test_source_and_log_boundaries(hub):
    other = Hub(hub.database)
    try:
        hub.get(hub.path + "/services?environment_id=" + other.eid, status=404)
        hub.get(hub.path + "/services/" + hub.sid + "/logs?environment_id=" + other.eid, status=404)
        hub.post(
            hub.path + "/tasks",
            {"name": "one", "service_id": other.sid, "description": "none"},
            status=404,
        )
        hub.post(
            hub.path + "/services", {"name": "db", "kind": "postgres", "source": {"type": "managed"}}
        )
        hub.post(
            hub.path + "/services",
            {"name": "cache", "kind": "redis", "source": {"type": "managed", "mode": "cache"}},
        )
        bad = {
            "name": "bad",
            "kind": "app",
            "source": {"type": "image", "image": "image:latest", "password": "do_not_echo"},
        }
        assert "do_not_echo" not in str(hub.post(hub.path + "/services", bad, status=422))
        rows = hub.get(hub.path + "/services")["items"]
        assert next(s for s in rows if s["name"] == "db")["source"]["mode"] == "strict"
        assert hub.get(hub.path + "/incidents") == {"items": [], "monitoring": False}
        with hub.database.connect() as db, pytest.raises(ForeignKeyViolation):
            db.execute("INSERT INTO hub_resource VALUES ('vm','no',%s,%s,1,null)", (hub.pid, other.eid))
    finally:
        other.client.close()


class Effect:
    def __init__(self):
        self.writes = 0
        self.visible = False

    def apply(self, op, guard):
        guard()
        self.writes += 1
        self.receipt = {
            "operation_id": op["id"],
            "generation": op["generation"],
            "digest": op["digest"],
            "external_id": op["id"] + "-vm",
        }
        if not self.visible:
            raise TimeoutError
        return self.receipt

    def lookup(self, op):
        return self.receipt if self.visible else None

    def project(self, db, op, receipt):
        db.execute("UPDATE hub_environment SET status='ready' WHERE id=%s", (op["environment_id"],))


def test_lease_authority_and_write_after_revoke(hub):
    runner = Runner(hub.database)
    op = hub.enqueue()
    assert op == hub.enqueue()
    with pytest.raises(Problem):
        hub.enqueue(intent={"copy": "second"})
    hub.member("revoked")
    hub.member("developer")
    assert runner.claim("old", ["fork"], op) is None
    key = hub.enqueue("second")
    lease = runner.claim("active", ["fork"], key)
    hub.member("revoked")
    with pytest.raises(Problem):
        runner.guard(lease)
    driver = Effect()
    with pytest.raises(UnknownOutcome):
        runner.execute(lease, driver)
    assert driver.writes == 0


def test_uncertain_receipt_and_durable_environment(hub):
    op = hub.enqueue()
    runner = Runner(hub.database)
    lease = runner.claim("worker", ["fork"], op)
    driver = Effect()
    with pytest.raises(UnknownOutcome):
        runner.execute(lease, driver)
    runner = Runner(hub.database)
    assert runner.claim("new", ["fork"], op) is None
    assert runner.reconcile(hub.pid, op, driver) is None
    driver.visible = True
    for _ in range(2):
        assert runner.reconcile(hub.pid, op, driver) == driver.receipt
    assert driver.writes == 1
    with pytest.raises(Conflict):
        runner.guard(lease)
    op2 = hub.enqueue("again")
    runner.execute(runner.claim("new", ["fork"], op2), driver)
    assert hub.get(hub.path + "/environments")["items"][0]["status"] == "ready"
    with hub.database.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) n FROM hub_operation WHERE environment_id=%s AND status='completed'",
                (hub.eid,),
            ).fetchone()["n"]
            == 2
        )


def test_generation_and_one_vm(hub):
    runner = Runner(hub.database)
    lease = runner.claim("worker", ["fork"], hub.enqueue())
    with hub.database.connect() as db:
        db.execute("UPDATE hub_environment SET generation=generation+1 WHERE id=%s", (hub.eid,))
        insert = "INSERT INTO hub_resource VALUES ('vm',%s,%s,%s,2,null)"
        db.execute(insert, (hub.pid + "-1", hub.pid, hub.eid))
        with pytest.raises(UniqueViolation):
            db.execute(insert, (hub.pid + "-2", hub.pid, hub.eid))
    with pytest.raises(Problem):
        runner.guard(lease)


def test_separate_reviews(hub):
    with hub.database.connect() as db, db.transaction():
        pid = hub.pid
        access = grant(db, hub.owner, pid)
        db.execute("INSERT INTO hub_revision VALUES ('rev1',%s,'1','{}',now())", (pid,))
        db.execute(
            "INSERT INTO hub_incident(id,project_id,name,status,severity) VALUES ('i',%s,'test','open','P1')",
            (pid,),
        )
        db.execute(
            "INSERT INTO hub_deployment(id,project_id,name,status,environment_id,revision_id) VALUES ('d',%s,'test','ready',%s,'rev1')",
            (pid, hub.eid),
        )
        db.execute(
            "INSERT INTO hub_task(id,project_id,name,description,service_id) VALUES ('t',%s,'fix','fix',%s)",
            (pid, hub.sid),
        )
        for _ in range(2):
            for kind, key in (("task", "t"), ("compensation", "i"), ("deployment", "d")):
                request_review(db, pid, kind, key, 1, "Review")
        assert len(reviews(db, hub.owner)) == 3
        assert reviews(db, hub.user) == []
        for left, row in zip((2, 1, 0), reviews(db, hub.owner)):
            decide(db, access, row["kind"], {"id": row["target_id"], "version": 1}, row["id"])
            assert len(reviews(db, hub.owner)) == left
