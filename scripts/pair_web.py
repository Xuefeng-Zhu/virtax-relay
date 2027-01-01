"""Private browser entry for the dedicated two-worker trial. No cloud client."""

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
from fastapi.responses import HTMLResponse, JSONResponse

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web/pair.html"
LINK = ROOT / ".local/byoc-pair/link.sock"
HOST = "127.0.0.1"
PORT = 8760
AUTHORITY = f"{HOST}:{PORT}"
ORIGIN = f"http://{AUTHORITY}"
PROFILE = "atlas-owner"
KEY = re.compile("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
COMMANDS = {
    "/api/link": {"nodes": ["worker-1", "worker-0"]},
    "/api/run": {"task": "duration"},
    "/api/release": {},
}
MAX_REQUEST = 4096
MAX_RESPONSE = 2 << 20
TIMEOUT = 12


class Link(http.client.HTTPConnection):
    """The peer is always the owner's SSH forward. No TCP or URL fallback."""

    def connect(self):
        folder, item = LINK.parent.lstat(), LINK.lstat()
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


def unique_object(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError
    return obj


def forward(path, key):
    """One exchange. A dropped reply can follow a committed operation."""
    headers = {"X-Relay-Profile": PROFILE, "Connection": "close"}
    data = None
    if key:
        headers["Content-Type"] = "application/json"
        headers["Idempotency-Key"] = key
        data = json.dumps(COMMANDS[path], separators=(",", ":")).encode()
    try:
        with closing(Link(HOST, timeout=TIMEOUT)) as conn:
            conn.request("POST" if key else "GET", path, data, headers)
            with conn.getresponse() as reply:
                if not (
                    (reply.status in (200, 202) or 400 <= reply.status < 500)
                    and reply.getheader("Content-Type", "").split(";")[0] == "application/json"
                    and reply.length is not None
                    and 0 < reply.length <= MAX_RESPONSE
                ):
                    raise ValueError
                result = json.loads(reply.read().decode("utf-8"), object_pairs_hook=unique_object)
                if not isinstance(result, dict):
                    raise ValueError
                return JSONResponse(result, status_code=reply.status)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return JSONResponse({"detail": "Worker link offline"}, status_code=503)


async def intent(request):
    h = request.headers
    keys = h.getlist("idempotency-key")
    if len(keys) != 1 or not KEY.fullmatch(keys[0]):
        raise HTTPException(400, "A canonical intent UUID is required")
    lengths = h.getlist("content-length")
    if (
        len(lengths) != 1
        or not re.fullmatch("[0-9]{1,4}", lengths[0])
        or not 2 <= int(lengths[0]) <= MAX_REQUEST
    ):
        raise HTTPException(413, "Expected a bounded body")
    if h.getlist("content-type") != ["application/json"]:
        raise HTTPException(415, "Expected JSON")
    raw = await request.body()
    if len(raw) != int(lengths[0]):
        raise HTTPException(400, "Inconsistent body length")
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        if obj != COMMANDS[request.url.path]:
            raise ValueError
    except (ValueError, RecursionError):
        raise HTTPException(422, "Unsupported trial request") from None
    return keys[0]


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
            or h.getlist("sec-fetch-site") not in ([], ["same-origin"], ["none"])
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
                "Referrer-Policy": "same-origin",
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                    "connect-src 'self'; img-src data:; frame-ancestors 'none'; "
                    "base-uri 'none'; form-action 'none'"
                ),
            }
        )
        return response

    @app.get("/")
    def home():
        return HTMLResponse(PAGE.read_text(encoding="utf-8"))

    @app.get("/api/state")
    @app.post("/api/link")
    @app.post("/api/run")
    @app.post("/api/release")
    async def api(request: Request):
        h = request.headers
        if h.getlist("x-relay-profile") != [PROFILE]:
            raise HTTPException(403, "This trial is owner-only")
        if "transfer-encoding" in h or "content-encoding" in h:
            raise HTTPException(400, "Encoded requests refused")
        key = None
        if request.method == "POST":
            key = await intent(request)
        elif "idempotency-key" in h or h.getlist("content-length") not in ([], ["0"]):
            raise HTTPException(400, "Expected a read without a body or intent")
        return await run_in_threadpool(forward, request.url.path, key)

    return app


if __name__ == "__main__":
    if len(sys.argv) != 1 or not PAGE.is_file():
        sys.exit("Requires web/pair.html. No parameters accepted.")
    uvicorn.run(application(), host=HOST, port=PORT, proxy_headers=False, access_log=False, ws="none")
