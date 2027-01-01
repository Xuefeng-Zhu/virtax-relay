import re

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import Field

from . import app_source, catalog_source, compute
from . import github_routes as gh

_ADVISORY_LOCK_KEY = 204203
_MAX_SOURCES_PER_TENANT = 32
_TABLE_NAME = "github_app_sources"
_REF_RE = re.compile(r"[0-9a-f]{64}")


class AppImport(gh.Pin):
    path: str = Field(max_length=180)


def _authorize(database, actor, key, service):
    gh.authorize(database, actor, key)
    if (
        getattr(actor, "tenant", None) != "atlas"
        or getattr(actor, "role", None) != "owner"
        or getattr(service, "app_gate", None) is None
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
        "adapter": snap["adapter"],
    }


def install(app, database, Actor, Key, service):
    @app.post("/api/repository/github/app-files")
    def app_files(body: gh.Branch, actor: Actor, key: Key):
        _authorize(database, actor, key, service)
        return gh.read(app_source.discover, body.repo, body.branch)

    @app.post("/api/repository/github/app-import")
    def app_import(body: AppImport, actor: Actor, key: Key):
        _authorize(database, actor, key, service)
        snap = gh.read(app_source.fetch, body.repo, body.branch, body.revision, body.path)
        ref = catalog_source.digest(snap)
        tenant = actor.tenant
        with database.connect() as conn:
            with conn.transaction():
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS github_app_sources ("
                    "tenant text NOT NULL, "
                    "ref text NOT NULL, "
                    "data jsonb NOT NULL, "
                    "PRIMARY KEY (tenant, ref))"
                )
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_ADVISORY_LOCK_KEY,))
                compute.validate_actor(conn, actor, lock=True)
                existing = conn.execute(
                    "SELECT 1 AS one FROM github_app_sources WHERE tenant = %s AND ref = %s",
                    (tenant, ref),
                ).fetchone()
                if existing is None:
                    row = conn.execute(
                        "SELECT count(*) AS n FROM github_app_sources WHERE tenant = %s",
                        (tenant,),
                    ).fetchone()
                    if row["n"] >= _MAX_SOURCES_PER_TENANT:
                        raise HTTPException(status_code=409, detail="app source limit reached")
                    conn.execute(
                        "INSERT INTO github_app_sources (tenant, ref, data) "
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
        "SELECT data FROM github_app_sources WHERE tenant = %s AND ref = %s",
        (actor.tenant, ref),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="not found")
    snap = row["data"]
    try:
        if catalog_source.digest(snap) != ref:
            raise ValueError("stored digest mismatch")
        app_source.validate(snap)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="invalid stored snapshot") from exc
    return snap
