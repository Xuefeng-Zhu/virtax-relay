import re

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import Field

from . import catalog_source, compute, form_source, journey_policy, journey_source
from . import github_routes as gh

_ADVISORY_LOCK_KEY = 204199
_MAX_SOURCES_PER_TENANT = 32
_TABLE_NAME = "github_form_sources"
_REF_RE = re.compile(r"[0-9a-f]{64}")


class FormImport(gh.Pin):
    path: str = Field(max_length=180)


def _authorize(database, actor, key, service):
    gh.authorize(database, actor, key)
    if (
        getattr(actor, "tenant", None) != "atlas"
        or getattr(actor, "role", None) != "owner"
        or getattr(service, "form_gate", None) is None
    ):
        raise HTTPException(status_code=403, detail="forbidden")


def _public_view(ref, snap):
    return {
        "ref": ref,
        "repo": snap["repo"],
        "branch": snap["branch"],
        "revision": snap["revision"],
        "path": snap["path"],
        "sha256": snap["sha256"],
        "license_path": snap["license_path"],
        "fields": snap["fields"],
    }


class ClarifyBody(gh.Read):
    ref: str = Field(min_length=1, max_length=256)
    field_id: str = Field(min_length=1, max_length=256)
    brief: str = Field(min_length=1, max_length=4096)


_URL_RE = re.compile(r"https?://|www\.", re.I)


def install(app, database, Actor, Key, service):
    @app.post("/api/repository/github/clarify")
    def clarify(body: ClarifyBody, actor: Actor, key: Key):
        _authorize(database, actor, key, service)
        if not getattr(service.form_gate, "journey", False):
            raise HTTPException(403, "journey gate is disabled")
        with database.connect() as db:
            snapshot = resolve(db, actor, body.ref)
            if snapshot.get("schema") != "journey/1":
                raise HTTPException(422, "snapshot schema must be journey/1")
            field = next(
                (f for f in snapshot["fields"] if f.get("id") == body.field_id),
                None,
            )
            if field is None:
                raise HTTPException(404, "field not found")
            brief = body.brief
            if not isinstance(brief, str) or not 12 <= len(brief) <= 450:
                raise HTTPException(422, "brief must be 12..450 chars")
            if any(ord(c) < 32 or ord(c) == 127 for c in brief):
                raise HTTPException(422, "brief contains control characters")
            if _URL_RE.search(brief):
                raise HTTPException(422, "brief must not contain URLs")
            if catalog_source._SECRET_RE.search(brief):
                raise HTTPException(422, "brief contains a secret pattern")
            try:
                return journey_policy.clarify(field, brief)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc

    @app.post("/api/repository/github/html-files")
    def html_files(body: gh.Branch, actor: Actor, key: Key):
        _authorize(database, actor, key, service)
        discoveryfunc = (
            journey_source.discover
            if getattr(service.form_gate, "journey", False)
            else form_source.discover
        )
        return gh.read(discoveryfunc, body.repo, body.branch)

    @app.post("/api/repository/github/html-import")
    def html_import(body: FormImport, actor: Actor, key: Key):
        _authorize(database, actor, key, service)
        fetchfunc = (
            journey_source.fetch if getattr(service.form_gate, "journey", False) else form_source.fetch
        )
        snap = gh.read(fetchfunc, body.repo, body.branch, body.revision, body.path)
        ref = catalog_source.digest(snap)
        tenant = actor.tenant
        with database.connect() as conn:
            with conn.transaction():
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS github_form_sources ("
                    "tenant text NOT NULL, "
                    "ref text NOT NULL, "
                    "data jsonb NOT NULL, "
                    "PRIMARY KEY (tenant, ref))"
                )
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_ADVISORY_LOCK_KEY,))
                compute.validate_actor(conn, actor, lock=True)
                existing = conn.execute(
                    "SELECT 1 AS one FROM github_form_sources WHERE tenant = %s AND ref = %s",
                    (tenant, ref),
                ).fetchone()
                if existing is None:
                    row = conn.execute(
                        "SELECT count(*) AS n FROM github_form_sources WHERE tenant = %s",
                        (tenant,),
                    ).fetchone()
                    if row["n"] >= _MAX_SOURCES_PER_TENANT:
                        raise HTTPException(status_code=409, detail="form source limit reached")
                    conn.execute(
                        "INSERT INTO github_form_sources (tenant, ref, data) "
                        "VALUES (%s, %s, %s) "
                        "ON CONFLICT (tenant, ref) DO NOTHING",
                        (tenant, ref, Jsonb(snap)),
                    )
        return _public_view(ref, snap)

    return app


def resolve(db, actor, ref):
    if not isinstance(ref, str) or _REF_RE.fullmatch(ref) is None:
        raise HTTPException(status_code=422, detail="invalid ref")
    row = db.execute("SELECT to_regclass(%s) AS reg", (_TABLE_NAME,)).fetchone()
    if row is None or row["reg"] is None:
        raise HTTPException(status_code=404, detail="not found")
    row = db.execute(
        "SELECT data FROM github_form_sources WHERE tenant = %s AND ref = %s",
        (actor.tenant, ref),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="not found")
    snap = row["data"]
    try:
        if catalog_source.digest(snap) != ref:
            raise ValueError("stored digest mismatch")
        (journey_source.validate if snap.get("schema") == "journey/1" else form_source.validate)(snap)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="invalid stored snapshot") from exc
    return snap
