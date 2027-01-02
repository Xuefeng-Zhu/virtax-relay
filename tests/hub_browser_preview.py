"""Open a fixed candidate using Hub's actual ticket exchange and its running private Web service."""

import json
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from scripts.hub_ui_baseline import loopback
from scripts.hub_ui_preview import preview_certificate
from server.hub.api import create_app
from server.hub.identity import grant
from server.hub_preview import Settings, gateway, resolve

# The observer is already inside the candidate's private Docker network. Forward only
# two GETs, with a verified TLS hostname and CA. Neither Docker nor Northwind listens
# on any public port. No guest-provided URL, command, header or redirect is accepted.
READ = """import http.client,json,ssl,sys
domain,ca,path = json.load(sys.stdin)
assert path in ("/", "/orders")
client = http.client.HTTPSConnection(domain,8443,timeout=3,context=ssl.create_default_context(cadata=ca))
client.request("GET", path)
res = client.getresponse()
assert res.status == 200
assert res.headers.get_content_type() == ("text/html" if path == "/" else "application/json")
body = res.read(1048577)
assert len(body) <= 1048576
sys.stdout.buffer.write(body)
"""


def tunnel(host, requests):
    site = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    ca = (host.directory / "ca.crt").read_text()
    observer = host.inventory()["observer"]

    @site.get("/")
    @site.get("/orders")
    def forward(request: Request):
        assert not request.url.query
        assert not {"authorization", "cookie", "origin", "referer"}.intersection(request.headers)
        path = request.url.path
        requests.append(path)
        data = json.dumps([host.domain, ca, path]).encode()
        body = host.docker("exec", "-i", observer, "python", "-B", "-c", READ, data=data, timeout=4)
        return Response(body, media_type="text/html" if path == "/" else "application/json")

    return site


@contextmanager
def preview_hub(hub, work):
    ports = {}
    with ExitStack() as stack:
        keys = stack.enter_context(TemporaryDirectory(dir=work))
        cert, key, pin = preview_certificate(Path(keys))

        def control(port):
            def guest(guest_port):
                nonlocal settings
                settings = Settings(f"http://127.0.0.1:{port}", f"relaypreview.test:{guest_port}")
                return gateway(hub.database, settings, ports.get)

            stack.enter_context(loopback(guest, certificate=(cert, key)))
            app = create_app(hub.database, preview=settings)
            nonlocal client
            client = TestClient(app, base_url=settings.control_origin)
            stack.callback(client.close)
            return app

        settings = client = None
        origin = stack.enter_context(loopback(control))
        assert settings.control_origin == origin

        def open_preview(call, candidate, host, vm_id):
            cid = candidate["id"]
            with hub.database.connect() as db:
                scope = resolve(db, grant(db, hub.owner, hub.pid), "fixed", cid)
            assert (scope.project_id, scope.environment_id, scope.generation) == host.scope
            assert scope.environment_id != hub.eid and scope.vm_id == vm_id
            assert scope.revision == candidate["digest"]
            assert not ports
            denied = client.post(
                f"/api/hub{hub.path}/preview/fixed/{cid}/ticket",
                json={"digest": scope.revision},
                headers={"Authorization": "Bearer " + hub.dev2, "Idempotency-Key": str(uuid4())},
            )
            assert denied.status_code == 404
            requests = []
            with loopback(lambda _: tunnel(host, requests)) as url:
                ports[scope] = urlsplit(url).port
                try:
                    result = call(
                        "view_preview",
                        target=settings.origin(scope),
                        candidate=cid,
                        digest=scope.revision,
                        version=candidate["version"],
                    )
                finally:
                    del ports[scope]
            assert requests == ["/", "/orders"]
            assert result == {"api_version": 42, "orders": [[1121, "shipped"]], "shipped_count": 1}
            with hub.database.connect() as db:
                for event in ("preview_ticket", "preview_open"):
                    assert (
                        db.execute(
                            """SELECT count(*) AS n FROM hub_audit
                           WHERE project_id=%s AND object_id=%s AND actor_id=%s AND event=%s""",
                            (hub.pid, cid, hub.owner, event),
                        ).fetchone()["n"]
                        == 1
                    )
            return result

        yield settings, pin, open_preview
