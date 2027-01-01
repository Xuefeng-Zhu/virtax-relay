from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints

from . import factory_rules as rules, factory_link as link, factory_release as release, compute


class Publish(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    approval: Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')]
    confirm: Literal['create-ready-pr']


def install(app, s, Actor, Key):
    def _owner(actor):
        if getattr(actor, 'role', None) != 'owner':
            raise HTTPException(status_code=403, detail='Forbidden')

    @app.get('/api/factory')
    def get_factory(actor: Actor):
        with s.database.connect() as db, db.transaction():
            compute.validate_actor(db, actor, lock=True)
            out = {'blueprints': rules.history(db, actor.tenant), 'connection': None, 'unavailable': False}
            wire = s.wire_for(actor)
            if wire is not None:
                try:
                    conn = link.inspect(db, wire)
                    out['connection'] = conn
                    if not conn.get('revoked'):
                        conn['revision'] = wire.head(conn['default_branch'])
                except Exception:
                    out['unavailable'] = True
            return out

    @app.get('/api/factory/issues/{number}')
    def get_issue(number: int, actor: Actor):
        _owner(actor)
        with s.database.connect() as db, db.transaction():
            compute.validate_actor(db, actor, lock=True)
            wire = s.wire_for(actor)
            if wire is None:
                raise HTTPException(status_code=404, detail='Not found')
            if link.inspect(db, wire).get('revoked'):
                raise HTTPException(status_code=403, detail='Forbidden')
            return wire.issue(number)

    @app.post('/api/factory/versions')
    def post_version(body: rules.Change, actor: Actor, key: Key):
        _owner(actor)
        with s.database.connect() as db, db.transaction():
            compute.validate_actor(db, actor, lock=True)
            return rules.append(db, actor.tenant, body)

    @app.get('/api/factory/tasks/{sid}/publication')
    def get_publication(sid: str, actor: Actor):
        return release.preview(s, actor, sid)

    @app.post('/api/factory/tasks/{sid}/publication')
    def post_publication(sid: str, body: Publish, actor: Actor, key: Key):
        return release.publish(s, actor, sid, body.approval)

    @app.post('/api/factory/tasks/{sid}/publication/reconcile')
    def post_reconcile(sid: str, actor: Actor, key: Key):
        return release.reconcile(s, actor, sid)

import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from psycopg.types.json import Jsonb


def wire_for(s, actor):
    return s.github_wires.get(actor.tenant)


def init(s, db):
    db.execute(rules.SCHEMA)
    db.execute(link.SCHEMA)
    path = os.environ.get("RELAY_DEMO_RECEIVER")
    if path is None:
        return
    p = Path(path)
    if not p.is_absolute() or p.is_symlink():
        raise HTTPException(500, "invalid demo receiver path")
    if s.github_wires:
        return
    from .github_demo import DemoWire
    from .workstreams import BASE_PIN
    from . import repo_patch
    s.github_wires["atlas"] = DemoWire(p, BASE_PIN, repo_patch.base())


def configure_app(s, tenant, wire):
    if wire.mode != "app" or s._started or tenant in s.github_wires:
        raise HTTPException(409, "app gateway not configurable")
    s.github_wires[tenant] = wire


def webhook_app(database, wire, secret: bytes):
    if len(secret) < 32:
        raise HTTPException(500, "webhook secret too short")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/github/events")
    async def github_events(request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > 256 * 1024:
                raise HTTPException(413, "payload too large")
        body = bytes(raw)
        try:
            with database.connect() as db:
                with db.transaction():
                    link.webhook(db, wire, secret, request.headers, body)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, "webhook processing failed")
        return {"ok": True}

    return app
