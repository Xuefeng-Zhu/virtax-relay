"""Bounded local BYOC workspace, consent and dispatch policies. No remote transport."""

from typing import Literal

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .access import Access, authenticate
from .compatibility import catalog
from .controller import Command, Conflict, submit
from .db import uid
from .jobs import FINAL, Manifest, event

TENANTS = ("atlas", "cedar")
ROLES = ("owner", "operator", "viewer")
OFFLINE_ACTIONS = {"cancel", "cleanup", "revoke", "reconcile"}
# The local connector emits a heartbeat only for active, explicitly linked pools.
# A stopped controller cannot refresh itself by looking at the dashboard.
HEALTH = """CASE WHEN status='ready' AND last_seen < statement_timestamp()-interval '45 seconds'
            THEN 'stale' ELSE status END"""
CONTROL = """(j.status='cleaning' OR r.deadline_at<=statement_timestamp()
              OR o.kind IS NOT DISTINCT FROM 'reconcile_ci'
              OR (o.kind IS NOT DISTINCT FROM 'publish' AND o.attempts>0
                  AND o.status IN ('pending','running') AND EXISTS (
                      SELECT 1 FROM reservations sent WHERE sent.operation_id=o.id
                       AND sent.run_id=j.run_id AND sent.status IN ('sent','spent'))))"""
# Called under Fleet's dispatch lock. Infrastructure selection never follows a client URL.
PLACEMENT = """
 LEFT JOIN compute_pools cp ON cp.tenant=j.tenant AND cp.pool_id=j.pool_id
 LEFT JOIN LATERAL (
    SELECT node FROM unnest(cp.nodes) AS n(node)
     WHERE cp.status='ready' AND cp.last_seen>=statement_timestamp()-interval '45 seconds'
       AND NOT EXISTS (SELECT 1 FROM fleet_jobs busy WHERE busy.tenant=j.tenant
          AND busy.pool_id=j.pool_id AND busy.slot IS NOT NULL AND busy.compute_turn
          AND busy.placed_node=n.node)
     ORDER BY (n.node IS NOT DISTINCT FROM j.placed_node) DESC, n.node LIMIT 1
 ) lane ON true
"""


class CloudManifest(Manifest):
    pool_generation: int | None = Field(default=None, ge=1, lt=2**31)
    pool_id: Literal["linux", "cluster"]


class PoolChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["link", "disconnect", "reconnect", "stale", "unlink"]
    pool_id: Literal["cluster", "linux", "incompatible"]
    generation: int = Field(ge=0, lt=2**31 - 1)
    nodes: list[str] | None = Field(default=None, min_length=1, max_length=2)

    @model_validator(mode="after")
    def explicit_consent(self):
        if self.action == "link":
            if not self.nodes or len(set(self.nodes)) != len(self.nodes):
                raise ValueError("Choose distinct nodes")
        elif "nodes" in self.model_fields_set:
            raise ValueError("Node consent is only accepted when linking")
        return self


class MemberChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operator_enabled: bool


def identify(database, path, request):
    headers = request.headers.getlist("authorization")
    profiles = request.headers.getlist("x-relay-profile")
    if len(profiles) != 1 or profiles[0] not in {f"{t}-{r}" for t in TENANTS for r in ROLES}:
        raise HTTPException(401, "Choose a local workspace identity")
    tenant, role = profiles[0].split("-")
    # Only the isolated mock launcher allows a profile alone. With an operator
    # file neither the workspace nor role can be chosen by the header.
    if path is not None or headers:
        verified = authenticate(path, headers, cloud=True)
        if (verified.tenant, verified.role) != (tenant, role):
            raise HTTPException(401, "Workspace identity changed")
    actor = Access(tenant, role, fleet=True)
    if role == "operator":
        with database.connect() as db:
            validate_actor(db, actor)
    return actor


def validate_actor(db, actor, *, lock=False):
    row = db.execute(
        "SELECT operator_enabled FROM cloud_workspaces WHERE tenant=%s" + (" FOR SHARE" if lock else ""),
        (actor.tenant,),
    ).fetchone()
    if not row or actor.role not in ROLES or (actor.role == "operator" and not row["operator_enabled"]):
        raise HTTPException(401, "Workspace access revoked")
    return row["operator_enabled"]


def pool_rows(db, tenant):
    return db.execute(
        f"""SELECT pool_id,generation,nodes,last_seen,{HEALTH} AS status
        FROM compute_pools WHERE tenant=%s ORDER BY pool_id""",
        (tenant,),
    ).fetchall()


def workspace(db, actor, *, inventory=catalog):
    enabled = validate_actor(db, actor)
    candidates = inventory(actor.tenant)
    pools = []
    for row in pool_rows(db, actor.tenant):
        pid = row["pool_id"]
        candidate = next(c for c in candidates if c["id"] == pid)
        jobs = db.execute(
            """SELECT run_id,placed_node,slot,compute_turn,status FROM fleet_jobs
             WHERE tenant=%s AND pool_id=%s AND status<>ALL(%s::text[])""",
            (actor.tenant, pid, list(FINAL)),
        ).fetchall()
        active = {r["placed_node"]: r["run_id"] for r in jobs if r["slot"] and r["compute_turn"]}
        nodes = [
            dict(n, capacity=1, used=int(n["id"] in active), active_run_id=active.get(n["id"]))
            for n in candidate["nodes"]
            if n["id"] in row["nodes"]
        ]
        pools.append(
            dict(
                id=pid,
                name=candidate["name"],
                generation=row["generation"],
                status=row["status"],
                last_seen=row["last_seen"],
                capacity=len(nodes),
                used=len(active),
                nodes=nodes,
                active_jobs=len(jobs),
            )
        )
    return dict(
        tenant=actor.tenant,
        profile=f"{actor.tenant}-{actor.role}",
        role=actor.role,
        simulated=inventory is catalog,
        operator_enabled=enabled,
        catalog=candidates,
        pools=pools,
    )


def active_jobs(db, tenant, pid=None):
    return db.execute(
        """SELECT j.run_id, j.status, r.provider FROM fleet_jobs j JOIN runs r ON r.id=j.run_id
         WHERE j.tenant=%s AND (%s::text IS NULL OR j.pool_id=%s)
         AND j.status<>ALL(%s::text[]) ORDER BY j.run_id FOR UPDATE OF j""",
        (tenant, pid, pid, list(FINAL)),
    ).fetchall()


def invalidate(db, tenant, rows, reason):
    # Change the binding even if the allow bit stays the same. The receiver
    # checks this version under the same run lock immediately before commit.
    for row in rows:
        rid = row["run_id"]
        db.execute("SELECT id FROM runs WHERE tenant=%s AND id=%s FOR UPDATE", (tenant, rid))
        allowed = db.execute(
            "SELECT allowed FROM policies WHERE run_id=%s ORDER BY version DESC LIMIT 1", (rid,)
        ).fetchone()["allowed"]
        op = submit(
            db,
            row["provider"],
            uid("fence"),
            Command(kind="policy", allowed=allowed),
            rid,
            tenant=tenant,
        )
        event(db, rid, "authority", f"{reason} · review again under policy v{op['result']['version']}")


def change_pool(db, tenant, cmd, *, inventory=catalog):
    pid = cmd.pool_id
    candidate = next((c for c in inventory(tenant) if c["id"] == pid), None)
    if not candidate:
        raise Conflict("Pool outside inventory")
    row = next((p for p in pool_rows(db, tenant) if p["pool_id"] == pid), None)
    generation = row["generation"] if row else 0
    if generation != cmd.generation:
        raise Conflict("Compute changed. Refresh before making another decision.")
    status = row["status"] if row else "absent"
    transitions = {
        "link": ({"absent", "unlinked"}, "ready"),
        "stale": ({"ready"}, "stale"),
        "disconnect": ({"ready", "stale"}, "disconnected"),
        "reconnect": ({"stale", "disconnected"}, "ready"),
        "unlink": ({"disconnected"}, "unlinked"),
    }
    expected, new = transitions[cmd.action]
    if status not in expected:
        raise Conflict(f"Cannot {cmd.action} a {status} pool")
    nodes = cmd.nodes if cmd.action == "link" else row["nodes"]
    if new == "ready" and (
        not candidate["compatible"] or not set(nodes).issubset({n["id"] for n in candidate["nodes"]})
    ):
        raise Conflict("Compatibility or workspace node consent check failed")
    jobs = active_jobs(db, tenant, pid)
    if new == "unlinked" and jobs:
        raise Conflict("Cancel or clean up bound jobs before unlinking")
    db.execute(
        """INSERT INTO compute_pools(tenant,pool_id,generation,nodes,status)
        VALUES (%s,%s,%s,%s,%s) ON CONFLICT(tenant,pool_id) DO UPDATE SET
        status=excluded.status,generation=excluded.generation,nodes=excluded.nodes,
        last_seen=CASE WHEN excluded.status='ready' THEN clock_timestamp() ELSE compute_pools.last_seen END""",
        (tenant, pid, generation + 1, nodes, new),
    )
    reason = f"{candidate['name']} · {new} · generation {generation + 1}"
    if new in ("stale", "disconnected") or (new == "ready" and status == "stale"):
        invalidate(db, tenant, jobs, reason)
    for j in jobs:
        event(db, j["run_id"], "compute", reason)


def bind_request(actor, key):
    # A scoped bearer can be reassigned between a lost reply and retry.
    # The browser binds its keys to the workspace it actually displayed.
    # The authenticated actor still supplies all authority.
    if key.startswith("relay.ui1:") and not key.startswith(f"relay.ui1:{actor.tenant}:{actor.role}:"):
        raise HTTPException(401, "Workspace changed. Sign in again.")


def configure(database, actor, key, body, *, inventory=catalog):
    bind_request(actor, key)
    if actor.role != "owner":
        raise HTTPException(403, "Only the workspace owner can change access or compute")
    tenant = actor.tenant
    intent = body.model_dump(exclude_none=True)
    with database.connect() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(204185)")
        before = db.execute(
            "SELECT operator_enabled FROM cloud_workspaces WHERE tenant=%s FOR UPDATE", (tenant,)
        ).fetchone()
        prior = db.execute(
            "SELECT intent FROM cloud_requests WHERE tenant=%s AND key=%s", (tenant, key)
        ).fetchone()
        if prior:
            if prior["intent"] != intent:
                raise Conflict("Request key belongs to a different workspace change")
            return workspace(db, actor, inventory=inventory)
        if isinstance(body, PoolChange):
            change_pool(db, tenant, body, inventory=inventory)
        else:
            if before["operator_enabled"] == body.operator_enabled:
                raise Conflict("Operator access has already changed")
            db.execute(
                "UPDATE cloud_workspaces SET operator_enabled=%s WHERE tenant=%s",
                (body.operator_enabled, tenant),
            )
            if not body.operator_enabled:
                invalidate(db, tenant, active_jobs(db, tenant), "Operator access revoked")
        db.execute(
            "INSERT INTO cloud_requests(tenant,key,intent) VALUES (%s,%s,%s)",
            (tenant, key, Jsonb(intent)),
        )
        return workspace(db, actor, inventory=inventory)


def heartbeat(db):
    # Called only from a live local scheduler. Once expired, a link requires
    # explicit owner reconnection. UI reads and process restart can't revive it.
    db.execute("""UPDATE compute_pools SET last_seen=statement_timestamp()
                  WHERE status='ready' AND last_seen>=statement_timestamp()-interval '45 seconds'
                  AND last_seen<statement_timestamp()-interval '10 seconds'""")


def require_pool(db, actor, pid):
    pool = next((p for p in pool_rows(db, actor.tenant) if p["pool_id"] == pid), None)
    if not pool or pool["status"] != "ready":
        raise Conflict("Choose a connected, ready pool in this workspace")
    return pool["generation"]


def placement(job, pools):
    pool = pools[job["pool_id"]]
    return dict(
        pool_id=pool["id"],
        pool_name=pool["name"],
        status=pool["status"],
        node_id=job["placed_node"],
        generation=job["pool_generation"],
    )
