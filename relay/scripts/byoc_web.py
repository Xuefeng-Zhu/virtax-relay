"""Loopback-only UI for the one-worker trial. SSH owns the private Unix socket."""

import http.client
import json
import os
import re
import socket
import stat
import sys
from contextlib import closing
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from server.compute import CloudManifest, PoolChange  # noqa: E402
from server.jobs import Action  # noqa: E402
from server.native_pool import NativePool  # noqa: E402

WEB = ROOT / "web/dist"
LINK = ROOT / ".local/byoc-web/link.sock"
HOST = "127.0.0.1"
PORT = 8759
AUTHORITY = f"{HOST}:{PORT}"
ORIGIN = f"http://{AUTHORITY}"
PROFILE = "atlas-owner"
RID = r"run_[0-9a-f]{32}"
PATHS = {
    "GET": re.compile(rf"/api/(?:jobs(?:/{RID})?|workspace|runs/{RID}/artifact)"),
    "POST": re.compile(rf"/api/(?:jobs(?:/{RID}/actions)?|workspace/compute|link/pulse)"),
}
PULSE = "/api/link/pulse"
KEY = re.compile(r"relay\.ui1:atlas:owner:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
MAX_REQUEST = 4096
MAX_RESPONSE = 2 << 20
TIMEOUT = 12


class Link(http.client.HTTPConnection):
    """One HTTP exchange per connection. No DNS, proxy, redirect or replay."""

    def connect(self):
        folder = LINK.parent.lstat()
        item = LINK.lstat()
        if (
            not stat.S_ISDIR(folder.st_mode)
            or folder.st_mode & 0o077
            or not stat.S_ISSOCK(item.st_mode)
            or folder.st_uid != os.getuid()
            or item.st_uid != os.getuid()
            or LINK.resolve() != LINK
        ):
            raise OSError("Private tunnel unavailable")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(TIMEOUT)
        self.sock.connect(os.fspath(LINK))


def forward(method, path, data, key):
    headers = {"X-Relay-Profile": PROFILE, "Connection": "close"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Idempotency-Key"] = key
    try:
        with closing(Link(HOST, timeout=TIMEOUT)) as conn:
            conn.request(method, path, data, headers)
            with conn.getresponse() as reply:
                if reply.status == 204 and path == PULSE:
                    return Response(status_code=204)
                artifact = path.endswith("/artifact") and reply.status == 200
                expected = "text/plain" if artifact else "application/json"
                if not (
                    (reply.status in (200, 202) or 400 <= reply.status < 500)
                    and reply.getheader("Content-Type", "").split(";")[0] == expected
                    and reply.length is not None
                    and 0 < reply.length <= MAX_RESPONSE
                ):
                    raise ValueError
                content = reply.read()
                if artifact:
                    return Response(
                        content,
                        media_type=expected,
                        headers={"Content-Disposition": 'attachment; filename="duration.py"'},
                    )
                return JSONResponse(json.loads(content), status_code=reply.status)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        # A lost reply can follow a committed write. Never retry inside the bridge.
        return JSONResponse({"detail": "Worker link offline"}, status_code=503)


def unique_object(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError
    return obj


def checked_body(path, raw):
    """Only forward the fixed synthetic workload and the existing bounded commands."""
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(obj, dict):
        raise ValueError
    if path == PULSE:
        if obj:
            raise ValueError
        return b"{}"
    if path == "/api/jobs":
        spec = CloudManifest.model_validate(obj)
        expected = dict(
            title="Duration parser",
            task="duration",
            model="fixture",
            budget=1,
            deadline_seconds=600,
            pool_id="linux",
            pool_generation=spec.pool_generation,
        )
        if not spec.pool_generation or obj != expected:
            raise ValueError
    elif path == "/api/workspace/compute":
        spec = PoolChange.model_validate(obj)
        if spec.pool_id != "linux" or spec.action == "stale":
            raise ValueError
        if spec.action == "link" and spec.nodes != ["worker-0"]:
            raise ValueError
    else:
        spec = Action.model_validate(obj)
        if spec.action not in NativePool.actions:
            raise ValueError
    return spec.model_dump_json(exclude_unset=True).encode()


def application():
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @app.middleware("http")
    async def local(request: Request, next_handler):
        h = request.headers
        origin = h.getlist("origin")
        if (
            h.getlist("host") != [AUTHORITY]
            or (origin and origin != [ORIGIN])
            or (request.method == "POST" and origin != [ORIGIN])
            or h.get("sec-fetch-site", "none") not in ("same-origin", "none")
            or "authorization" in h
            or "proxy-authorization" in h
            or request.scope["query_string"]
            or request.scope.get("raw_path") != request.url.path.encode()
        ):
            return JSONResponse({"detail": "Local browser required"}, status_code=403)
        response = await next_handler(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
            }
        )
        return response

    @app.api_route("/api/{route:path}", methods=["GET", "POST"])
    async def api(request: Request):
        path, method, h = request.url.path, request.method, request.headers
        if not PATHS[method].fullmatch(path):
            raise HTTPException(404, "Unsupported operation")
        if h.getlist("x-relay-profile") != [PROFILE]:
            raise HTTPException(403, "This trial is owner-only")
        if "transfer-encoding" in h or "content-encoding" in h:
            raise HTTPException(400, "Encoded requests refused")
        keys = h.getlist("idempotency-key")
        key = data = None
        if method == "POST":
            if path != PULSE:
                if len(keys) != 1 or not KEY.fullmatch(keys[0]):
                    raise HTTPException(400, "Expected the workspace intent key")
                key = keys[0]
            lengths = h.getlist("content-length")
            if (
                len(lengths) != 1
                or not re.fullmatch("[0-9]{1,4}", lengths[0])
                or not 2 <= int(lengths[0]) <= MAX_REQUEST
            ):
                raise HTTPException(413, "Expected a bounded body")
            if h.getlist("content-type") != ["application/json"]:
                raise HTTPException(415, "Expected JSON")
            try:
                data = checked_body(path, await request.body())
            except (ValueError, RecursionError):
                raise HTTPException(422, "Unsupported trial request") from None
        elif h.getlist("content-length") not in ([], ["0"]):
            raise HTTPException(400, "Unexpected request body")
        if keys and not key:
            raise HTTPException(400, "Unexpected intent key")
        return await run_in_threadpool(forward, method, path, data, key)

    @app.get("/")
    @app.get("/index.html")
    def home():
        index = (WEB / "index.html").read_text()
        return HTMLResponse(
            index.replace(
                "<html ", '<html data-cloud="true" data-native-pool="true" data-fleet="true" ', 1
            )
        )

    app.mount("/", StaticFiles(directory=WEB))
    return app


if __name__ == "__main__":
    if len(sys.argv) != 1 or not (WEB / "index.html").is_file():
        sys.exit("Build web/dist with npm --prefix web run build. No parameters accepted.")
    uvicorn.run(application(), host=HOST, port=PORT, proxy_headers=False, access_log=False)
