"""Server-side identities and versioned grants, independent of the demo role chooser."""

import hashlib
import json
import re
import secrets
from dataclasses import dataclass

from psycopg.types.json import Jsonb

from ..db import uid


class Problem(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def require(value, status=404, code="missing", message="Resource unavailable"):
    if not value:
        raise Problem(status, code, message)
    return value


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def issue(db, name, role="owner", workspace_id=None, *, workspace_name="Relay"):
    if workspace_id is None:
        require(role == "owner", 422, "owner_required", "Create the workspace with an owner")
        workspace_id = uid("ws")
        db.execute("INSERT INTO hub_workspace VALUES (%s,%s)", (workspace_id, workspace_name))
    token = secrets.token_urlsafe(32)
    actor_id = uid("usr")
    db.execute(
        "INSERT INTO hub_actor(id,workspace_id,name,role,token_digest) VALUES (%s,%s,%s,%s,%s)",
        (actor_id, workspace_id, name, role, token_hash(token)),
    )
    return actor_id, workspace_id, token


def authenticate(db, header):
    if re.fullmatch(r"Bearer [-_a-zA-Z0-9]{43}", header):
        row = db.execute(
            "SELECT id,workspace_id,name,role,version FROM hub_actor WHERE token_digest=%s FOR SHARE",
            (token_hash(header[7:]),),
        ).fetchone()
        if row:
            return row
    raise Problem(401, "authentication", "Sign in with a valid Hub token")


@dataclass(frozen=True)
class Grant:
    actor_id: str
    actor_version: int
    project_id: str
    member_version: int
    role: str


def grant(db, actor_id, pid, role="viewer"):
    row = require(
        db.execute(
            """SELECT a.version AS actor_version,m.version AS member_version,m.role
        FROM hub_member m JOIN hub_actor a ON a.id=m.actor_id WHERE a.id=%s AND m.project_id=%s
        AND a.token_digest IS NOT NULL AND m.role<>'revoked' FOR SHARE OF a,m""",
            (actor_id, pid),
        ).fetchone()
    )
    levels = {"owner": 3, "developer": 2, "viewer": 1}
    require(levels[row["role"]] >= levels[role], 403, "forbidden", "Insufficient project permissions")
    return Grant(actor_id, project_id=pid, **row)


def audit(db, actor, pid, event, oid, **detail):
    db.execute(
        "INSERT INTO hub_audit(actor_id,project_id,event,object_id,detail) VALUES (%s,%s,%s,%s,%s)",
        (actor, pid, event, oid, Jsonb(detail)),
    )


def set_role(db, access, member, role):
    require(
        access.role == "owner" and member != access.actor_id,
        403,
        "forbidden",
        "Another owner must change your access",
    )
    row = require(
        db.execute(
            """INSERT INTO hub_member(workspace_id,project_id,actor_id,role)
          SELECT p.workspace_id,p.id,a.id,%s FROM hub_project p JOIN hub_actor a USING(workspace_id)
          WHERE a.id=%s AND p.id=%s AND a.token_digest IS NOT NULL
          ON CONFLICT(project_id,actor_id) DO UPDATE SET role=excluded.role,version=hub_member.version+1
          RETURNING actor_id AS id,role,version""",
            (role, member, access.project_id),
        ).fetchone()
    )
    audit(
        db, access.actor_id, access.project_id, "membership", member, role=role, version=row["version"]
    )
    return row


def once(db, actor, key, data, action, *, pending=None):
    """Authorization must precede even a cached response. Serialize identical retry keys."""
    require(re.fullmatch(r"[A-Za-z0-9_:.-]{1,128}", key), 400, "key", "Provide an Idempotency-Key")
    fingerprint = digest(data)
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (actor + ":" + key,))
    old = db.execute(
        "SELECT digest,response FROM hub_request WHERE actor_id=%s AND request_key=%s", (actor, key)
    ).fetchone()
    if old:
        require(old["digest"] == fingerprint, 409, "conflict", "Request key already used")
        if pending is None or old["response"] != pending:
            return old["response"]
    result = action()
    if old:
        # A pending response binds the key to this exact request. Only the
        # original caller can replace it, under the same advisory lock.
        if result != pending:
            db.execute(
                "UPDATE hub_request SET response=%s WHERE actor_id=%s AND request_key=%s",
                (Jsonb(result), actor, key),
            )
        return result
    db.execute(
        "INSERT INTO hub_request(actor_id,request_key,digest,response) VALUES (%s,%s,%s,%s)",
        (actor, key, fingerprint, Jsonb(result)),
    )
    return result
