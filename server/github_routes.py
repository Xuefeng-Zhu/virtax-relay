"""Explicit public GitHub reads and immutable workspace bookmarks. No GitHub writes."""

import os
import re
import threading

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import compute, github_account, github_public

_SLOTS = threading.BoundedSemaphore(2)


class Read(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    consent: bool

    @field_validator("consent")
    @classmethod
    def approved(cls, value):
        if not value:
            raise ValueError("Confirm this read first.")
        return value


class Page(Read):
    page: int = Field(ge=1, le=100)


class Repository(Read):
    repo: str = Field(min_length=1, max_length=180)


class Branch(Repository):
    branch: str = Field(min_length=1, max_length=120)


class Pin(Branch):
    revision: str = Field(pattern="^[0-9a-f]{40}$")


def migrate(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS github_pins (
            tenant text NOT NULL, repo text NOT NULL, branch text NOT NULL,
            revision text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant, repo, branch, revision))
    """)


def account(actor):
    tenant, _, login = os.getenv("RELAY_GITHUB_ACCOUNT", "").partition(":")
    if actor.role == "owner" and tenant == actor.tenant and github_account._LOGIN_RE.fullmatch(login):
        return login
    return None


def workspace(db, actor):
    enabled = os.getenv("RELAY_PUBLIC_IMPORT") == "1"
    pins = db.execute(
        "SELECT repo,branch,revision FROM github_pins WHERE tenant=%s ORDER BY created_at DESC",
        (actor.tenant,),
    ).fetchall()
    return {"github_account": enabled and bool(account(actor)), "pins": pins}


def authorize(database, actor, key):
    if os.getenv("RELAY_PUBLIC_IMPORT") != "1" or actor.role != "owner":
        raise HTTPException(403, "Only an owner on an import-enabled controller can read GitHub.")
    if not re.fullmatch(
        re.escape(f"relay.ui1:{actor.tenant}:owner:")
        + r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        str(key),
    ):
        raise HTTPException(403, "Invalid workspace request key.")
    with database.connect() as db, db.transaction():
        compute.validate_actor(db, actor, lock=True)
        compute.bind_request(actor, key)


def read(fn, *args):
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, "Two GitHub reads are in progress. Try again shortly.")
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    finally:
        _SLOTS.release()


def install(app, database, Actor, Key):
    router = APIRouter(prefix="/api/repository/github")

    @router.post("/owned")
    def owned(payload: Page, actor: Actor, key: Key):
        authorize(database, actor, key)
        login = account(actor)
        if not login:
            raise HTTPException(403, "Account browsing is off for this workspace.")
        return read(github_account.list_owned, payload.page, login)

    @router.post("/inspect")
    def inspect(payload: Repository, actor: Actor, key: Key):
        authorize(database, actor, key)
        return read(github_public.inspect_repo, payload.repo)

    @router.post("/files")
    def files(payload: Branch, actor: Actor, key: Key):
        authorize(database, actor, key)
        return read(github_public.discover, payload.repo, payload.branch)

    @router.post("/pin")
    def save_pin(payload: Pin, actor: Actor, key: Key):
        authorize(database, actor, key)
        revision, _ = read(github_public.branch_head, payload.repo, payload.branch)
        if revision != payload.revision:
            raise HTTPException(409, "This branch moved. Review its latest revision before saving.")
        with database.connect() as db, db.transaction():
            compute.validate_actor(db, actor, lock=True)
            db.execute("SELECT pg_advisory_xact_lock(204196)")
            db.execute(
                "INSERT INTO github_pins (tenant,repo,branch,revision) VALUES (%s,%s,%s,%s)"
                " ON CONFLICT DO NOTHING",
                (actor.tenant, payload.repo, payload.branch, revision),
            )
            state = workspace(db, actor)
            if len(state["pins"]) > 32:
                raise HTTPException(409, "Remove an old bookmark before adding another.")
            return state

    @router.post("/unpin")
    def remove_pin(payload: Pin, actor: Actor, key: Key):
        # Removing a local bookmark never contacts GitHub or modifies a source snapshot.
        authorize(database, actor, key)
        with database.connect() as db, db.transaction():
            compute.validate_actor(db, actor, lock=True)
            db.execute(
                "DELETE FROM github_pins WHERE tenant=%s AND repo=%s AND branch=%s AND revision=%s",
                (actor.tenant, payload.repo, payload.branch, payload.revision),
            )
            return workspace(db, actor)

    app.include_router(router)
