from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server.db import DB
from server.local import postgres
from server.showcase import BASE, COOKIE, create_app

PROJECT = "/projects/northwind"
HEADERS = {"X-Relay-Demo": "1"}


@pytest.fixture
def url(tmp_path):
    with postgres(tmp_path / "public") as dsn:
        yield dsn


def visit(url):
    return TestClient(create_app(url), base_url="https://testserver", headers=HEADERS)


def get(c, path=""):
    r = c.get(BASE + path)
    assert r.status_code == 200, r.text
    return r.json()


def post(c, path, data, key=None, status=200):
    r = c.post(BASE + path, json=data, headers={"Idempotency-Key": key or uuid4().hex})
    assert r.status_code == status, r.text
    return r.json().get("id")


def decide(c, path, action, **kw):
    item = get(c, path)
    data = dict(version=item["version"], action=action, **kw)
    if action in ("accept", "approve_deployment", "approve_compensation"):
        data["review_id"] = next(r["id"] for r in get(c)["reviews"] if r["target_id"] == item["id"])
    if action in ("accept", "open_pr", "share_preview"):
        data["candidate_id"] = item["candidate_id"]
    if action == "approve_deployment":
        data["environment_id"] = "prod"
    assert post(c, path + "/actions", data) == item["id"]
    return get(c, path)


def test_isolation_and_approval(url):
    with visit(url) as c, visit(url) as other:
        assert get(c)["projects"][0]["name"] == "Northwind Orders"
        token = c.cookies.get(COOKIE)
        assert c.get(BASE, headers={"sec-fetch-site": "cross-site"}).status_code == 403
        assert c.get("/api/control").status_code == 404
        assert c.get("/demo/state").status_code == 404
        assert get(other)["reviews"] == []
        tasks = PROJECT + "/tasks"
        data = dict(name="Shipped", description="Count", service_id="api")
        tid = post(c, tasks, data, "same")
        assert tid == post(c, tasks, data, "same")
        post(c, tasks, {**data, "name": "Changed"}, "same", 409)
        path = tasks + "/" + tid
        assert other.get(BASE + path).status_code == 404
        post(c, path + "/actions", dict(action="accept", version=1), status=409)
        decide(c, path, "steer", message="Empty list")
        item = decide(c, path, "approve_plan")
        assert "Empty list" in item["plan"]
        post(
            c,
            path + "/actions",
            dict(action="accept", version=item["version"], review_id="wrong"),
            status=409,
        )
        assert get(other)["reviews"] == []
        assert get(other, tasks)["items"] == []
        run = item["run_id"]
    with visit(url) as c:
        c.cookies.set(COOKIE, token, domain="testserver.local", path=BASE)
        for index in range(2):
            decide(c, path, "accept")
            decide(c, path, "open_pr")
            dep = decide(c, path, "check_pr")["next_deployment"]
            decide(c, PROJECT + "/deployments/" + dep, "approve_deployment")
            incident = PROJECT + "/incidents/shipments"
            info = get(c, incident)
            if index == 0:
                assert not info["actions"]
                assert c.get("/demo/evidence").json()["marker"] in str(info["evidence"])
                path = tasks + "/" + info["linked_task"]
        with DB(url).connect() as conn:
            assert (
                conn.execute("select status from dw_runs where id=%s", (run,)).fetchone()["status"]
                == "succeeded"
            )
        assert decide(c, incident, "approve_compensation")["compensation_count"] == 16
        assert decide(c, incident, "close")["status"] == "closed"
        post(c, "/reset", {})
        assert c.get(BASE + tasks).status_code == 409
        get(c)
        assert get(c, tasks)["items"] == []
        assert c.cookies.get(COOKIE) != token
        with DB(url).connect() as conn:
            assert not conn.execute("select 1 from dw_runs where id=%s", (run,)).fetchone()


def test_project_and_compute(url):
    with visit(url) as c:
        get(c)
        pid = post(c, "/projects", dict(name="Shop", workspace_id="atlas"))
        p = "/projects/" + pid
        post(c, p + "/services", dict(name="Store", kind="postgres", source={"type": "managed"}))
        assert get(c, p + "/services")["items"][0]["status"] == "pending"
        review = get(c)["reviews"][0]
        decide(c, p + "/deployments/" + review["target_id"], "approve_deployment")
        assert get(c, p + "/services")["items"][0]["health"] == "healthy"
        grant = dict(pool_id="cluster", generation=0, action="link", nodes=["cluster-0"])
        post(c, "/compute", grant)
        post(c, "/compute", grant, status=409)
        assert get(c, "/compute")["pools"][0]["capacity"] == 2
        assert get(c, "/compute")["simulated"]
        post(c, "/compute", dict(operator_enabled=True))
        assert get(c, "/compute")["operator_enabled"]
