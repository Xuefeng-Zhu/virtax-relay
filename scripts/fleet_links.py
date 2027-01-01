"""Opt-in loopback Fleet. Forward only the explicitly selected private Unix links."""

import argparse
import asyncio
import os
import re

import uvicorn
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from scripts import byoc_web, handoff, pair_web
from server.local import ROOT, postgres

KINDS = ("single", "pair", "priority")
PREFIX = "/connect/"
HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
}


def application(local, port, enable):
    """Keep local authentication and controller lifespan separate from owner links."""
    enabled = frozenset(enable)
    if not enabled.issubset(KINDS) or not enabled:
        raise ValueError("Select at least one known connector")
    authority = f"127.0.0.1:{port}"
    links = {"single": byoc_web, "pair": pair_web}
    peers = {name: mod.application() for name, mod in links.items() if name in enabled}
    # Order local sign-offs against this gateway's explicit grant and job
    # changes. Heartbeats and read-only traffic must continue independently.
    owner_change = asyncio.Lock()
    html = (ROOT / "web/dist/index.html").read_text()
    page = html.replace(
        "<html ", f'<html data-fleet="true" data-links="{",".join(sorted(enabled))}" ', 1
    )
    single = page.replace("<html ", '<html data-cloud="true" data-native-pool="true" ', 1)
    deny = JSONResponse({"detail": "Private Fleet link unavailable"}, 403, headers=HEADERS)

    async def entry(scope, receive, send):
        if scope["type"] != "http":
            return await local(scope, receive, send)
        req = Request(scope, receive)
        path, h = scope["path"], req.headers
        method = req.method
        if h.getlist("host") != [authority]:
            return await deny(scope, receive, send)
        if path not in ("/", "/index.html") and not path.startswith(PREFIX):
            return await local(scope, receive, send)
        origin = h.getlist("origin")
        if (
            (origin and origin != ["http://" + authority])
            or (method == "POST" and not origin)
            or h.getlist("sec-fetch-site") not in ([], ["same-origin"], ["none"])
            or "authorization" in h
            or "proxy-authorization" in h
            or scope.get("raw_path") != path.encode()
            or scope["query_string"]
        ):
            return await deny(scope, receive, send)
        if method == "GET" and path in ("/", "/index.html", "/connect/single/"):
            if path.startswith(PREFIX) and "single" not in enabled:
                return await deny(scope, receive, send)
            response = HTMLResponse(single if path.startswith(PREFIX) else page, headers=HEADERS)
            return await response(scope, receive, send)

        kind, _, tail = path.removeprefix(PREFIX).partition("/")
        route = "/" + tail
        if (
            kind not in enabled
            or not re.fullmatch(r"/api/[a-z0-9_/-]+", route)
            or method not in ("GET", "POST")
            or h.getlist("x-relay-profile") != [byoc_web.PROFILE]
            or "cookie" in h
            or "transfer-encoding" in h
            or "content-encoding" in h
        ):
            return await deny(scope, receive, send)
        if kind == "priority":
            if (method, route) not in {("GET", "/api/state"), ("POST", "/api/run")}:
                return await deny(scope, receive, send)
            from scripts.priority_web import endpoint

            try:
                response = await endpoint(req, route)
            except HTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, exc.status_code)
            response.headers.update(HEADERS)
            return await response(scope, receive, send)

        match = handoff.PATH.fullmatch(route) if kind == "single" else None
        if match:
            if method == "POST" and match["export"]:
                return await deny(scope, receive, send)
            try:
                response = await handoff.endpoint(
                    req, match, getattr(local.state, "fleet", None), owner_change
                )
            except HTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            response.headers.update(HEADERS)
            return await response(scope, receive, send)

        # Reuse the exact trial validators and single-exchange transports. The
        # private origin is normalized only after checking the external origin.
        module = links[kind]
        if kind == "single" and not byoc_web.PATHS[method].fullmatch(route):
            return await deny(scope, receive, send)
        if kind == "pair" and not (
            (method == "GET" and route == "/api/state")
            or (method == "POST" and route in pair_web.COMMANDS)
        ):
            return await deny(scope, receive, send)
        headers = [(k, v) for k, v in scope["headers"] if k not in (b"host", b"origin")]
        headers.append((b"host", module.AUTHORITY.encode()))
        if origin:
            headers.append((b"origin", module.ORIGIN.encode()))
        inner = dict(scope, path=route, raw_path=route.encode(), headers=headers)
        if kind == "single" and method == "POST" and route != byoc_web.PULSE:
            async with owner_change:
                return await peers[kind](inner, receive, send)
        return await peers[kind](inner, receive, send)

    return entry


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--enable", nargs="+", choices=KINDS, required=True)
    parser.add_argument("--port", type=int, default=8744)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Select an unprivileged port")
    if any(
        os.environ.get(k) for k in ("RELAY_DATABASE_URL", "RELAY_OPERATORS_FILE", "RELAY_CI_TEST_DIR")
    ):
        parser.error("Dedicated single-owner Fleet only")
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Run npm --prefix web run build first")
    from server.app import application as fleet
    from server.receiver import running

    os.umask(0o077)
    home = ROOT / ".local/fleet"
    with postgres(home) as url, running(home / "receiver", url):
        local = fleet(url, "emulator", fleet=True, ci_folder=home / "receiver")
        uvicorn.run(
            application(local, args.port, args.enable),
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            ws="none",
            proxy_headers=False,
        )


if __name__ == "__main__":
    main()
