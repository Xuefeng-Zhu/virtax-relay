"""Disposable TLS preview hosts. The guest is an offline sample HTTP app, never a real user workload."""

import base64
import hashlib
import os
import subprocess
from contextlib import ExitStack, contextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from scripts.hub_ui_baseline import loopback
from server.hub_preview import Settings, gateway


def sample(mode, report):
    app = FastAPI(docs_url=None, redoc_url=None)
    orders = []

    @app.middleware("http")
    async def check_headers(request: Request, call_next):
        assert not {"authorization", "cookie", "origin", "referer"}.intersection(request.headers)
        report.append([mode, request.method, request.url.path])
        return await call_next(request)

    @app.get("/")
    def page():
        return HTMLResponse(f"""<!doctype html><title>Local preview test</title>
        <h1>Sample {mode} app</h1><p>{"Order 1105" if orders else "No orders"}</p>
        <button onclick="fetch('/orders', {{method:'POST',headers:{{'Content-Type':'application/json'}},
          body:'{{}}'}}).then(r=>{{if(r.ok) location.reload()}})">Add order</button>""")

    @app.post("/orders")
    def add():
        assert not orders
        orders.append(1105)
        return {"added": True}

    return app


@contextmanager
def preview_lab(work, database, meta):
    from server.app import application

    cert, key = (str(work / name) for name in ("guest.pem", "guest.key"))
    subprocess.run(
        [
            "openssl",
            "req",
            "-newkey",
            "rsa:2048",
            "-x509",
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=*.relaypreview.test",
            "-addext",
            "subjectAltName=DNS:*.relaypreview.test",
            "-keyout",
            key,
            "-out",
            cert,
        ],
        check=True,
        capture_output=True,
    )
    public = subprocess.check_output(["openssl", "x509", "-in", cert, "-pubkey", "-noout"])
    spki = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "der"], input=public)
    pin = base64.b64encode(hashlib.sha256(spki).digest()).decode()
    report = meta["guest_fixture_requests"] = []
    leases = {}
    with ExitStack() as stack:
        ports = {}
        for mode in ("live", "fixed"):
            url = stack.enter_context(loopback(lambda _: sample(mode, report)))
            ports[mode] = urlsplit(url).port

        def register(scope):
            assert scope.vm_id.startswith("controlled-fixture-")
            assert leases.setdefault(scope.mode, scope.key) == scope.key
            return ports[scope.mode]

        def controller(port):
            origin = f"http://127.0.0.1:{port}"

            def guest(guest_port):
                settings = Settings(origin, f"relaypreview.test:{guest_port}")
                os.environ["RELAY_HUB_CONTROL_ORIGIN"] = settings.control_origin
                os.environ["RELAY_HUB_PREVIEW_DOMAIN"] = settings.preview_domain
                return gateway(database, settings, register)

            stack.enter_context(loopback(guest, certificate=(cert, key)))
            return application(database.url, "hub")

        origin = stack.enter_context(loopback(controller))
        yield dict(origin=origin, domain=os.environ["RELAY_HUB_PREVIEW_DOMAIN"], pin=pin)
