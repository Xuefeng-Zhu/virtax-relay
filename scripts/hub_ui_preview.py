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
        status = f"Order {orders[0]}" if orders else "No orders"
        return HTMLResponse(f"""<!doctype html><html lang="en"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>Northwind Orders</title>
        <style>
          body {{ margin:0; background:#f6f8fa; color:#182331; font:18px system-ui }}
          main {{ max-width:640px; margin:20vh auto 0; padding:24px }}
          header {{ display:flex; align-items:center; gap:10px; font-weight:600 }}
          header svg {{ color:#057961 }}
          h1 {{ font-size:14px; font-weight:500; margin-left:auto; color:#47556a }}
          section {{ background:white; border:1px solid #dae1e8; border-radius:12px;
                     padding:32px; margin-top:18px }}
          h2 {{ margin:0; font-size:30px; letter-spacing:-.03em }}
          p {{ padding:22px 0; border-block:1px solid #ecf0f3; margin:22px 0 }}
          button {{ border:0; border-radius:7px; padding:12px 18px; background:#096e58;
                    font:600 16px system-ui; color:white; cursor:pointer }}
          button:disabled {{ cursor:default; color:#145949; background:#e5f5ef }}
        </style>
        <main><header><svg width="28" height="28" aria-hidden="true" viewBox="0 0 28 28">
          <path fill="currentColor" d="M2 24V4h6l12 12V4h6v20h-6L8 12v12z"/></svg>
          Northwind<h1>Sample {mode} app</h1></header>
          <section><h2>Orders</h2><p role="status">{status}</p>
          <button {"disabled" if orders else ""}>{"Order added" if orders else "Add order"}</button>
          </section></main>
        <script>
          const button = document.querySelector('button')
          button.onclick = async () => {{
            button.disabled = true
            const response = await fetch('/orders', {{method:'POST',
                headers:{{'Content-Type':'application/json'}}, body:'{{}}'}})
            if (!response.ok) return location.reload()
            const order = await response.json()
            document.querySelector('[role=status]').textContent = 'Order ' + order.id
            button.textContent = 'Order added'
          }}
        </script></html>""")

    @app.post("/orders")
    def add():
        assert not orders
        orders.append(1105)
        return {"added": True, "id": orders[0]}

    return app


def preview_certificate(work):
    """Generate a disposable wildcard certificate and its Chrome public-key pin."""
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
    return cert, key, pin


@contextmanager
def preview_lab(work, database, meta):
    from server.app import application

    cert, key, pin = preview_certificate(work)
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
