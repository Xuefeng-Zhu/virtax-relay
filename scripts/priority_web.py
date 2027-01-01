"""Two fixed browser operations on a privately forwarded Intermission socket."""

import http.client
import json
import os
import socket
import stat
from contextlib import closing

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from scripts.pair_web import (
    HOST,
    KEY,
    MAX_REQUEST,
    MAX_RESPONSE,
    PROFILE,
    ROOT,
    TIMEOUT,
    unique_object,
)

LINK = ROOT / ".local/byoc-priority/link.sock"
BODY = {"task": "intermission"}


async def validate(request: Request, path: str):
    """Validate at both ends. Fleet's outer bridge separately checks browser origin."""
    h = request.headers
    if (
        h.getlist("x-relay-profile") != [PROFILE]
        or "authorization" in h
        or "proxy-authorization" in h
        or request.scope["query_string"]
    ):
        raise HTTPException(403, "Owner link required")
    if "transfer-encoding" in h or "content-encoding" in h:
        raise HTTPException(400, "Encoded requests refused")
    lengths = h.getlist("content-length")
    keys = h.getlist("idempotency-key")
    if (request.method, path) == ("GET", "/api/state"):
        if lengths not in ([], ["0"]) or keys:
            raise HTTPException(400, "Expected an observation only")
        return None
    if (request.method, path) != ("POST", "/api/run"):
        raise HTTPException(404, "Unsupported operation")
    if len(keys) != 1 or not KEY.fullmatch(keys[0]):
        raise HTTPException(400, "A canonical intent UUID is required")
    if (
        len(lengths) != 1
        or not 1 <= len(lengths[0]) <= 4
        or not lengths[0].isascii()
        or not lengths[0].isdigit()
        or not 2 <= int(lengths[0]) <= MAX_REQUEST
    ):
        raise HTTPException(413, "Expected a bounded body")
    if h.getlist("content-type") != ["application/json"]:
        raise HTTPException(415, "Expected JSON")
    raw = await request.body()
    if len(raw) != int(lengths[0]):
        raise HTTPException(400, "Inconsistent body length")
    try:
        if json.loads(raw.decode(), object_pairs_hook=unique_object) != BODY:
            raise ValueError
    except (ValueError, RecursionError):
        raise HTTPException(422, "Only the fixed Intermission task is available") from None
    return keys[0]


class Link(http.client.HTTPConnection):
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
            raise OSError("Private socket unavailable")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(TIMEOUT)
        self.sock.connect(os.fspath(LINK))


def forward(key):
    """A single exchange. Never automatically replay a lost response."""
    headers = {"X-Relay-Profile": PROFILE, "Connection": "close"}
    if key:
        headers.update({"Idempotency-Key": key, "Content-Type": "application/json"})
    try:
        with closing(Link(HOST, timeout=TIMEOUT)) as conn:
            if key:
                conn.request("POST", "/api/run", json.dumps(BODY).encode(), headers)
            else:
                conn.request("GET", "/api/state", headers=headers)
            with conn.getresponse() as reply:
                if (
                    reply.status not in (200, 202, 400, 403, 409, 422)
                    or reply.getheader("Content-Type", "").split(";")[0] != "application/json"
                    or reply.length is None
                    or not 0 < reply.length <= MAX_RESPONSE
                ):
                    raise ValueError
                obj = json.loads(reply.read().decode(), object_pairs_hook=unique_object)
                if not isinstance(obj, dict):
                    raise ValueError
                return JSONResponse(obj, status_code=reply.status)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return JSONResponse({"detail": "Worker link offline"}, status_code=503)


async def endpoint(request: Request, path: str):
    return await run_in_threadpool(forward, await validate(request, path))
