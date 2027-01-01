"""A dedicated HTTPS origin per preview. The upstream is a registered, isolated loopback tunnel."""

import http.client
import re
import secrets
from dataclasses import asdict, dataclass
from urllib.parse import parse_qs, quote, urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from .db import uid
from .hub.identity import Problem, audit, digest, grant, require, token_hash
from .hub.lifecycle import epoch

COOKIE = "__Host-RelayPreview"
TOKEN = re.compile(r"[-_a-zA-Z0-9]{43}")
MAX_UPLOAD = 1024 * 1024
MAX_DOWNLOAD = 8 * MAX_UPLOAD
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
UPLOADS = {"application/json", "application/x-www-form-urlencoded", "text/plain"}
CONTENT = UPLOADS | {
    "text/html",
    "text/css",
    "application/javascript",
    "text/javascript",
    "image/png",
    "image/webp",
    "image/jpeg",
    "image/gif",
    "image/svg+xml",
    "font/woff",
    "font/woff2",
    "application/octet-stream",
}


@dataclass(frozen=True)
class Settings:
    control_origin: str
    preview_domain: str

    def __post_init__(self):
        ctl = urlsplit(self.control_origin)
        app = urlsplit("https://" + self.preview_domain)
        local = ctl.hostname in ("localhost", "127.0.0.1")
        if (
            not ctl.hostname
            or not app.hostname
            or self.control_origin != f"{ctl.scheme}://{ctl.netloc}"
            or self.preview_domain != app.netloc
            or ctl.scheme != "https"
            and not (local and ctl.scheme == "http")
            or not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", ctl.netloc)
            or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z0-9-]+(?::[0-9]{1,5})?", app.netloc)
            or ctl.hostname == app.hostname
            or ctl.hostname.endswith("." + app.hostname)
            or app.hostname.endswith("." + ctl.hostname)
            or ctl.port == 0
            or app.port == 0
        ):
            raise ValueError("Use a dedicated preview domain outside the Hub origin")

    def origin(self, scope):
        return f"https://{scope.key[:48]}.{self.preview_domain}"


@dataclass(frozen=True)
class Scope:
    project_id: str
    environment_id: str
    generation: int
    vm_id: str
    mode: str
    target_id: str
    revision: str
    feature_epoch: int

    @property
    def key(self):
        return digest(asdict(self))


class Ticket(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    digest: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=2000)
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    version: int = Field(ge=1)


def _candidate(db, pid, cid):
    c = require(
        db.execute(
            """SELECT * FROM hub_candidate WHERE project_id=%s AND id=%s FOR SHARE""", (pid, cid)
        ).fetchone()
    )
    report = c["report"] or {}
    require(
        c["status"] in ("review", "accepted")
        and c["preview"]
        and c["preview_id"]
        and c["digest"] == digest(c["manifest"]) == report.get("digest")
        and report.get("passed") is True
        and report.get("source_point") == c["source_point"]
    )
    return c


def comment(db, access, cid, body):
    from .hub.preview_power import context

    pid = access.project_id
    c, _ = context(db, pid, cid, lock=False)
    require((c["version"], c["digest"]) == (body.version, body.digest), 409, "stale", "Build changed")
    oid = uid("comment")
    db.execute(
        """INSERT INTO hub_preview_comment(id,project_id,actor_id,candidate_id,version,digest,message)
        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (oid, pid, access.actor_id, cid, body.version, body.digest, body.message),
    )
    audit(db, access.actor_id, pid, "preview_comment", cid, version=body.version)
    return {"id": oid}


def resolve(db, access, mode, oid):
    """Only look up existing running environments. No provisioning, wake or fallback to another build."""
    pid = access.project_id
    gate = epoch(db, pid, "preview")
    if mode == "fixed":
        from .hub.preview_power import context

        candidate, _ = context(db, pid, oid, lock=False)
        eid, kind = candidate["preview_id"], "preview"
        revision = candidate["digest"]
    else:
        require(mode == "live" and access.role in ("owner", "developer"))
        task = require(
            db.execute(
                """SELECT environment_id,branch_id FROM hub_task WHERE project_id=%s AND id=%s
            AND live_preview IS NOT NULL AND expires_at IS NULL
            AND status NOT IN ('archived','abandoned','merged','suspended','suspending','syncing','resuming')
            FOR SHARE""",
                (pid, oid),
            ).fetchone()
        )
        eid, kind = task["environment_id"], "task"
        revision = digest([task["branch_id"], epoch(db, pid, "fork")])
    env = require(
        db.execute(
            """SELECT e.generation,e.source_point,r.external_id FROM hub_environment e
        JOIN hub_resource r ON (r.project_id,r.environment_id,r.generation)=(e.project_id,e.id,e.generation)
        WHERE e.project_id=%s AND e.id=%s AND e.kind=%s AND e.status='ready'
        AND (e.expires_at IS NULL OR e.expires_at>clock_timestamp()) AND r.kind='vm'
        AND r.released_at IS NULL FOR SHARE OF e,r""",
            (pid, eid, kind),
        ).fetchone()
    )
    if mode == "fixed":
        require(env["source_point"] == candidate["source_point"])
    return Scope(pid, eid, env["generation"], env["external_id"], mode, oid, revision, gate)


def _mint(db, access, scope, phase):
    token = secrets.token_urlsafe(32)
    db.execute(
        """INSERT INTO hub_preview_access VALUES
        (%s,%s,%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+%s * interval '1 second')""",
        (
            token_hash(token),
            phase,
            scope.project_id,
            access.actor_id,
            access.actor_version,
            access.member_version,
            scope.mode,
            scope.target_id,
            scope.key,
            30 if phase == "ticket" else 900,
        ),
    )
    return token


def issue_ticket(db, access, settings, mode, oid, body):
    scope = resolve(db, access, mode, oid)
    require((scope.revision if mode == "fixed" else None) == body.digest, 409, "stale", "Build changed")
    db.execute("DELETE FROM hub_preview_access WHERE expires_at<=clock_timestamp()")
    audit(db, access.actor_id, access.project_id, "preview_ticket", oid, mode=mode)
    return {"origin": settings.origin(scope), "ticket": _mint(db, access, scope, "ticket")}


def _authorize(db, settings, origin, token, phase):
    require(TOKEN.fullmatch(token))
    query = (
        "DELETE FROM hub_preview_access WHERE token_digest=%s AND phase=%s "
        "AND expires_at>clock_timestamp() RETURNING *"
        if phase == "ticket"
        else "SELECT * FROM hub_preview_access WHERE token_digest=%s AND phase=%s "
        "AND expires_at>clock_timestamp() FOR SHARE"
    )
    row = require(db.execute(query, (token_hash(token), phase)).fetchone())
    access = grant(db, row["actor_id"], row["project_id"])
    require(
        (access.actor_version, access.member_version) == (row["actor_version"], row["member_version"])
    )
    scope = resolve(db, access, row["mode"], row["target_id"])
    require(scope.key == row["binding"] and settings.origin(scope) == origin)
    return access, scope


def _proxy(port, method, path, mime, body):
    # Only the operator can register a tunnel. Never use a URL from the guest or from a browser.
    require(type(port) is int and 0 < port < 65536)
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        client.request(method, path, body=body, headers={"Content-Type": mime} if mime else {})
        upstream = client.getresponse()
        require(200 <= upstream.status <= 599 and not 300 <= upstream.status < 400)
        data = upstream.read(MAX_DOWNLOAD + 1)
        require(len(data) <= MAX_DOWNLOAD)
        content_type = (
            upstream.getheader("Content-Type", "application/octet-stream").split(";")[0].strip().lower()
        )
        require(content_type in CONTENT)
        return Response(data, status_code=upstream.status, media_type=content_type)
    finally:
        client.close()


def gateway(database, settings: Settings, port_for):
    """Serve on an independent TLS listener. port_for(scope) is a read-only tunnel registry lookup."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)

    def redeem(origin, token):
        with database.connect() as db, db.transaction():
            access, scope = _authorize(db, settings, origin, token, "ticket")
            value = _mint(db, access, scope, "session")
            audit(
                db, access.actor_id, access.project_id, "preview_open", scope.target_id, mode=scope.mode
            )
        # The intermediate document allows a fresh same-origin navigation with a Strict cookie.
        result = HTMLResponse(
            '<!doctype html><title>Relay</title><meta http-equiv="refresh" content="0;url=/">'
            '<a href="/">Open preview</a>'
        )
        result.set_cookie(COOKIE, value, secure=True, httponly=True, samesite="strict", max_age=900)
        return result

    def forward(origin, session, method, path, mime, body):
        with database.connect() as db, db.transaction():
            _, scope = _authorize(db, settings, origin, session, "session")
            return _proxy(port_for(scope), method, path, mime, body)

    @app.middleware("http")
    async def boundary(request, call_next):
        try:
            result = await call_next(request)
        except (Problem, ValueError, UnicodeError, OSError, http.client.HTTPException):
            result = Response("Preview unavailable", status_code=404)
        result.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Cross-Origin-Opener-Policy": "same-origin",
                "Origin-Agent-Cluster": "?1",
                "Content-Security-Policy": (
                    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                    "worker-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
                ),
            }
        )
        return result

    @app.api_route("/{path:path}", methods=list(METHODS))
    async def serve(request: Request, path: str):
        headers = request.headers
        require(request.url.scheme == "https" and len(headers.getlist("host")) == 1)
        origin = "https://" + headers["host"]
        require("service-worker" not in headers and "authorization" not in headers)
        require(headers.get("sec-fetch-dest") != "serviceworker")
        mime = headers.get("content-type", "").split(";")[0].strip().lower()
        method = request.method
        exchange = path == "__relay/redeem"
        if exchange:
            require(method == "POST" and headers.get("origin") == settings.control_origin)
            require(mime == "application/x-www-form-urlencoded" and not request.url.query)
        else:
            require(not path.startswith("__relay/") and not path.startswith("/"))
            require(headers.get("sec-fetch-site", "none") in ("none", "same-origin"))
            if method not in ("GET", "HEAD"):
                require(headers.get("origin") == origin and mime in UPLOADS)
            else:
                require(headers.get("origin", origin) == origin)
                mime = ""
        body = bytearray()
        async for chunk in request.stream():
            require(len(body) + len(chunk) <= (128 if exchange else MAX_UPLOAD))
            body.extend(chunk)
        if exchange:
            fields = parse_qs(body.decode("ascii"), strict_parsing=True)
            require(set(fields) == {"ticket"} and len(fields["ticket"]) == 1)
            return await run_in_threadpool(redeem, origin, fields["ticket"][0])
        require(method not in ("GET", "HEAD") or not body)
        target = "/" + quote(path, safe="/-._~")
        if request.url.query:
            target += "?" + request.url.query
        require(len(target) <= 8192)
        return await run_in_threadpool(
            forward, origin, request.cookies.get(COOKIE, ""), method, target, mime, bytes(body)
        )

    return app
