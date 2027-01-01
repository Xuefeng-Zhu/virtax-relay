"""Private Postgres, actual queue projections and real loopback HTTP. No app VM or cloud provider."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import action, advance, new, prepare

from server.hub.api import create_app
from server.hub.identity import grant
from server.hub.lifecycle import enable
from server.hub_preview import COOKIE, Settings, gateway

SETTINGS = Settings("https://hub.test", "review.test")


class LabApp(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.headers_seen.append(dict(self.headers))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "https://unreachable.invalid")
        else:
            self.send_response(200)
        self.send_header("Set-Cookie", "guest=discard")
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(self.server.orders).encode())

    def do_POST(self):
        self.server.orders.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.do_GET()


@pytest.fixture
def lab(hub):
    h = hub
    prepare(h)
    h.task_path = new(h)
    path = h.task_path
    action(h, path, "plan")
    h.tid = advance(h, path, "fork")["id"]
    with h.database.connect() as db:
        db.execute("UPDATE hub_task SET live_preview='https://live.invalid/app' WHERE id=%s", (h.tid,))
    action(h, path, "approve_plan")
    advance(h, path, "agent")
    advance(h, path, "qa", True)
    advance(h, path, "agent")
    advance(h, path, "qa")
    action(h, path, "share_preview")
    row = advance(h, path, "preview")
    assert row["live_preview"] is None and row["candidates"][0]["preview"] is None
    assert ".invalid/" not in json.dumps(h.get(h.path + "/tasks"))
    h.client.close()
    h.client = TestClient(create_app(h.database, preview=SETTINGS), base_url=SETTINGS.control_origin)
    row = h.get(path)
    h.fixed = row["candidates"][0]
    assert h.fixed["version"] == 2 and h.fixed["preview"].startswith("#/p/")
    assert row["live_preview"] and ".invalid/" not in json.dumps(row)
    h.routes, h.accessed = {}, []
    registry_lock = threading.Lock()

    def tunnel(scope):
        with registry_lock:
            h.accessed.append(scope)
            if scope not in h.routes:
                service = ThreadingHTTPServer(("127.0.0.1", 0), LabApp)
                service.orders = []
                service.headers_seen = []
                threading.Thread(target=service.serve_forever, daemon=True).start()
                h.routes[scope] = service
            return h.routes[scope].server_port

    h.gateway = gateway(h.database, SETTINGS, tunnel)
    try:
        yield h
    finally:
        for service in h.routes.values():
            service.shutdown()
            service.server_close()


def ticket(h, token=None, *, candidate=None, live=False, **kwargs):
    item = candidate or h.fixed
    target = "live/" + h.tid if live else "fixed/" + item["id"]
    body = {} if live else {"digest": item["digest"]}
    return h.post(h.path + "/preview/" + target + "/ticket", body, token, **kwargs)


def redeem(client, issued, origin=SETTINGS.control_origin):
    return client.post("/__relay/redeem", data={"ticket": issued["ticket"]}, headers={"Origin": origin})


def open_preview(h, **kwargs):
    issued = ticket(h, **kwargs)
    session = TestClient(h.gateway, base_url=issued["origin"])
    response = redeem(session, issued)
    assert response.status_code == 200
    for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"):
        assert flag in response.headers["set-cookie"]
    assert "Domain=" not in response.headers["set-cookie"]
    return session


def test_shared_preview_and_pinned_feedback(lab):
    h = lab

    def visit(token):
        member = open_preview(h, token=token)
        assert member.get("/").json() == []
        return member

    with ThreadPoolExecutor(max_workers=2) as pool:
        owner, dev = pool.map(visit, [h.token, h.dev])
    assert len(h.routes) == 1
    with h.database.connect() as db:
        preview = db.execute(
            "SELECT preview_id FROM hub_candidate WHERE id=%s", (h.fixed["id"],)
        ).fetchone()
        assert h.accessed[0].environment_id == preview["preview_id"]
        assert (
            db.execute(
                "SELECT count(*) AS n FROM hub_environment WHERE project_id=%s AND kind='preview'",
                (h.pid,),
            ).fetchone()["n"]
            == 1
        )
    result = owner.post(
        "/orders", json={"order": "1105"}, headers={"Origin": str(owner.base_url).rstrip("/")}
    )
    assert result.status_code == 200
    assert dev.get("/orders").json() == [{"order": "1105"}]
    live = open_preview(h, live=True)
    assert live.base_url != owner.base_url and live.get("/orders").json() == []
    assert h.accessed[-1].mode == "live"
    path = h.path + "/preview/fixed/" + h.fixed["id"] + "/comments"
    body = dict(message="Verify order 1105", version=2, digest=h.fixed["digest"])
    h.post(path, body | {"version": 1}, status=409)
    h.post(path, body | {"digest": "0" * 64}, status=409)
    first = h.post(path, body, h.dev, key="review")
    assert h.post(path, body, h.dev, key="review") == first
    versions = h.get(h.task_path)["candidates"]
    assert [c["message"] for c in versions[0]["comments"]] == [body["message"]]
    assert not versions[1]["comments"]
    ticket(h, candidate=versions[1], status=404)
    # Start a later attempt. v2 keeps its VM while v3 is in QA and after v3 is published.
    action(h, h.task_path, "revise")
    assert h.get(h.task_path)["candidate_id"] is None
    action(h, h.task_path, "approve_plan")
    advance(h, h.task_path, "agent")
    assert owner.get("/orders").json() == [{"order": "1105"}]
    advance(h, h.task_path, "qa")
    action(h, h.task_path, "share_preview")
    next_build = advance(h, h.task_path, "preview")["candidates"][0]
    assert next_build["version"] == 3 and not next_build["comments"]
    next_session = open_preview(h, candidate=next_build)
    assert next_session.base_url != owner.base_url and next_session.get("/orders").json() == []
    assert open_preview(h).get("/orders").json() == [{"order": "1105"}]
    assert len(h.routes) == 3


def test_revoke_and_expiry_never_contact_app(lab):
    h = lab
    ticket(h, h.dev2, status=404)
    one = ticket(h, h.dev, key="one")
    ticket(h, h.dev, key="one", status=409)
    anonymous = TestClient(h.gateway, base_url=one["origin"])
    assert anonymous.get("/").status_code == 404
    assert redeem(anonymous, one, "https://other.test").status_code == 404
    assert (
        h.client.post(
            "/api/hub" + h.path + "/preview/fixed/" + h.fixed["id"] + "/ticket",
            json={"digest": h.fixed["digest"]},
        ).status_code
        == 401
    )
    old = open_preview(h, token=h.dev)
    h.member("revoked")
    ticket(h, h.dev, status=404)
    assert redeem(anonymous, one).status_code == 404
    assert old.get("/").status_code == 404
    h.member("viewer")
    assert old.get("/").status_code == 404
    assert h.get(h.task_path, h.dev)["live_preview"] is None
    ticket(h, h.dev, live=True, status=404)
    active = open_preview(h, token=h.dev)
    with h.database.connect() as db:
        db.execute("UPDATE hub_preview_access SET expires_at=now() WHERE project_id=%s", (h.pid,))
    assert active.get("/").status_code == 404
    gated = open_preview(h)
    with h.database.connect() as db:
        enable(db, grant(db, h.owner, h.pid), "previews", False, "lab")
    assert gated.get("/").status_code == 404
    assert h.accessed == []


def test_ticket_and_http_boundary(lab):
    h = lab
    issued = ticket(h)
    client = TestClient(h.gateway, base_url=issued["origin"])
    wrong = TestClient(h.gateway, base_url="https://different.review.test")
    assert redeem(wrong, issued).status_code == 404
    assert redeem(client, issued).status_code == 200
    assert redeem(client, issued).status_code == 404
    wrong.cookies.set(COOKIE, client.cookies[COOKIE])
    assert wrong.get("/").status_code == 404
    assert (
        client.post("/orders", json={"order": 42}, headers={"Origin": "https://wrong.test"}).status_code
        == 404
    )
    assert client.get("/", headers={"Service-Worker": "script"}).status_code == 404
    assert client.get("/", headers={"Authorization": "Bearer ignored"}).status_code == 404
    assert h.accessed == []
    reply = client.get("/", headers={"X-Extra": "private", "Referer": "https://private.test"})
    assert reply.status_code == 200 and "worker-src 'none'" in reply.headers["content-security-policy"]
    assert "set-cookie" not in reply.headers and "access-control-allow-origin" not in reply.headers
    assert client.get("/redirect", follow_redirects=False).status_code == 404
    assert all(
        set(headers).isdisjoint({"Cookie", "X-Extra", "Authorization", "Referer", "Origin"})
        for headers in next(iter(h.routes.values())).headers_seen
    )
    with h.database.connect() as db:
        rows = db.execute("SELECT * FROM hub_request WHERE actor_id=%s", (h.owner,)).fetchall()
        assert issued["ticket"] not in str(rows) and client.cookies[COOKIE] not in str(rows)
        db.execute(
            "UPDATE hub_environment SET generation=generation+1 WHERE project_id=%s AND kind='preview'",
            (h.pid,),
        )
    assert client.get("/").status_code == 404
    assert len(h.accessed) == 2


@pytest.mark.parametrize(
    "origin,domain",
    [
        ("https://hub.test", "hub.test"),
        ("https://hub.test", "preview.hub.test"),
        ("https://site.hub.test", "hub.test"),
        ("http://hub.test", "preview.test"),
        ("https://hub.test", "https://preview.test"),
    ],
)
def test_distinct_origins(origin, domain):
    with pytest.raises(ValueError):
        Settings(origin, domain)
