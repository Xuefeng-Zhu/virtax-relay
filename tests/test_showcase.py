import time

import pytest
from fastapi.testclient import TestClient

from server.local import postgres
from server.showcase import create_app


@pytest.fixture
def url(tmp_path):
    with postgres(tmp_path / "public") as dsn:
        yield dsn


def test_visitor_journey(url):
    app = create_app(url)
    headers = {"x-relay-demo": "1"}
    base = "https://testserver"
    with TestClient(app, base_url=base) as client:

        def read():
            res = client.get("/demo/state")
            assert res.status_code == 200
            return res.json()

        def advance(name):
            result = client.post("/demo/" + name, headers=headers)
            assert result.status_code == 200, result.text

        def until(key, status="waiting"):
            for _ in range(100):
                state = read()
                if state["steps"].get(key, {}).get("status") == status:
                    return state
                time.sleep(0.05)
            pytest.fail(str(state))

        assert read()["status"] == "new"
        original = client.cookies.get("relay_visit")
        assert client.get("/api/hub").status_code == 404
        assert client.post("/demo/create").status_code == 403
        assert (
            client.post("/demo/create", headers={**headers, "sec-fetch-site": "cross-site"}).status_code
            == 403
        )
        assert client.post("/demo/fork", headers=headers).status_code == 404
        assert client.post("/demo/deploy", headers=headers).status_code == 409
        advance("create")
        assert until("deploy")["steps"]["prepare"]["result"]["checks"] == 7
        assert client.post("/demo/retry", headers=headers).status_code == 409
        with TestClient(create_app(url), base_url=base) as other:
            assert other.get("/demo/state").json()["status"] == "new"
            assert other.cookies.get("relay_visit") != original
            assert other.post("/demo/deploy", headers=headers).status_code == 409
        advance("deploy")
        advance("deploy")
        assert until("investigate")["steps"]["monitor"]["result"]["stuck"] == 16
        advance("investigate")
        fork = until("release")["steps"]["fork"]["result"]
        assert fork["marker"] == client.get("/demo/evidence").json()["marker"]
    with TestClient(create_app(url), base_url=base) as client:
        client.cookies.set("relay_visit", original, domain="testserver.local", path="/demo")
        advance("release")
        until("retry")
        advance("retry")
        final = until("recover", "succeeded")
        assert final["steps"]["recover"]["result"] == {"requeued": 16, "shipped": 18}
        assert final["status"] == "succeeded"
        advance("reset")
        assert read()["status"] == "new"
        assert client.cookies.get("relay_visit") != original
