"""Line ledger: DB adapter for scheduled, approved local POSIX fork work.

Caller provides transaction, tenant lock, checked consent, idempotency,
key and actor validation. This module performs no commits and uses no
SQL interpolation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from psycopg import Connection
from psycopg.types.json import Jsonb

from .access import Access
from .controller import Conflict, finish
from .db import policy, uid
from .execution import operation_intent
from .jobs import event


@dataclass(frozen=True)
class Binding:
    stream_id: str
    number: int
    digest: str
    pool_id: str
    pool_generation: int
    role: str
    revision: str
    policy_version: int = 1


def _binding(actor, stream_id, v, revision):
    return Binding(
        stream_id, v["number"], v["digest"], v["pool_id"], v["pool_generation"], actor.role, revision
    )


def _intent(db, rid, kind, key, params, *, running=False):
    intent = operation_intent(rid, kind, key, params)
    op_id = uid("op")
    db.execute(
        """INSERT INTO operations(id,run_id,request_key,kind,params,status,attempts)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (
            op_id,
            intent["run_id"],
            intent["request_key"],
            intent["kind"],
            Jsonb(intent["params"]),
            "running" if running else intent["status"],
            int(running),
        ),
    )
    return op_id


def admit(db: Connection, actor: Access, key: str, stream_id: str, v: dict, revision: str) -> str:
    from .fleet import require_capacity

    require_capacity(db, actor)

    run_id: str = v["run_id"]
    db.execute(
        "INSERT INTO runs (id, tenant, provider, task, budget_limit, deadline_at) "
        "VALUES (%s, %s, %s, %s, %s, clock_timestamp() + %s * interval '1 minute')",
        (run_id, actor.tenant, "local-fork", "workstream", v["budget"], v.get('factory', {}).get('minutes', 15),),
    )
    db.execute(
        "INSERT INTO policies (run_id, version, allowed) VALUES (%s, %s, %s)",
        (run_id, 1, True),
    )

    binding = _binding(actor, stream_id, v, revision)
    op_id = _intent(db, run_id, "evaluate_line", key, asdict(binding))
    manifest = {
        "task": "workstream",
        "stream_id": stream_id,
        "version": v["number"],
        "pool_id": v["pool_id"],
        **({"agents": dict(v["agents"])} if "agents" in v else {}),
        "model": (
            v["agents"]["coding"]["model"]
            if "agents" in v and v.get("blueprint") in ("orders_live", "github_form", "github_app")
            else "mistral-5-0-flash"
            if "agents" not in v and v.get("blueprint") in ("orders_live", "github_form", "github_app")
            else "recorded"
        ),
        "rendered": {
            "revision": revision,
            "role": actor.role,
            "digest": v["digest"],
            "pool_generation": v["pool_generation"],
        },
    }
    db.execute(
        "INSERT INTO fleet_jobs (run_id, tenant, manifest, status, stage, reason, "
        "operation_id, pool_id, pool_generation) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            run_id,
            actor.tenant,
            Jsonb(manifest),
            "queued",
            "Prepare local fork",
            "Waiting for a dispatch slot",
            op_id,
            v["pool_id"],
            v["pool_generation"],
        ),
    )
    event(db, run_id, "queued", f"stream={stream_id} revision={revision} op={op_id}")
    return op_id


_CURRENT = """
SELECT r.id AS run_id, j.slot, j.placed_node, o.id AS operation_id
FROM runs r
JOIN fleet_jobs j
  ON j.run_id = r.id
 AND j.tenant = r.tenant
 AND j.slot IS NOT NULL
 AND j.placed_node IS NOT NULL
 AND j.compute_turn
 AND j.status = 'running'
 AND j.pool_id = %(pool_id)s
 AND j.pool_generation = %(pool_generation)s
JOIN operations o
  ON o.id = j.operation_id
 AND o.run_id = r.id
 AND o.kind = 'evaluate_line'
 AND o.attempts = 1
 AND o.status = 'running'
 AND o.params = %(params)s
WHERE r.id = %(run_id)s
  AND r.tenant = %(tenant)s
  AND r.provider = 'local-fork'
  AND r.task = 'workstream'
  AND r.budget_limit = %(budget)s
  AND r.deadline_at > clock_timestamp()
  AND (SELECT count(*) FROM reservations res WHERE res.run_id = r.id) = %(spent)s
"""


def current(db: Connection, actor: Access, stream_id: str, v: dict, revision: str):
    binding = _binding(actor, stream_id, v, revision)
    params = {
        "run_id": v["run_id"],
        "tenant": actor.tenant,
        "budget": v["budget"],
        "spent": v["spent"],
        "pool_id": v["pool_id"],
        "pool_generation": v["pool_generation"],
        "params": Jsonb(asdict(binding)),
    }
    row = db.execute(_CURRENT, params).fetchone()
    if row is None:
        raise Conflict("Evaluation lease or approval changed")
    p = policy(db, row["run_id"])
    if p["version"] != 1 or not p["allowed"]:
        raise Conflict("Evaluation lease or approval changed")
    return row


def reserve(db: Connection, rid: str, branch: str, attempt: int, binding_digest: str) -> str:
    key = f"evaluate:{branch}:{attempt}"
    params = {"branch": branch, "attempt": attempt, "digest": binding_digest}
    op_id = _intent(db, rid, "evaluation", key, params, running=True)
    db.execute(
        "INSERT INTO reservations (operation_id, run_id, effect_key, version, status) "
        "VALUES (%s, %s, %s, %s, %s)",
        (op_id, rid, key, 1, "held"),
    )
    event(db, rid, "reserved", f"branch={branch} attempt={attempt} op={op_id}")
    return op_id


def verify_reservation(db, rid, branch, attempt, digest):
    row = db.execute(
        """SELECT o.params FROM operations o JOIN reservations r
             ON r.operation_id=o.id AND r.run_id=o.run_id AND r.effect_key=o.request_key
           WHERE o.run_id=%s AND o.kind='evaluation' AND o.request_key=%s
             AND o.status='running' AND r.status='held' AND r.version=1""",
        (rid, f"evaluate:{branch}:{attempt}"),
    ).fetchone()
    if not row or row["params"] != {"branch": branch, "attempt": attempt, "digest": digest}:
        raise Conflict("Reservation no longer matches this assessment")


def resolve(db: Connection, rid: str, report: dict, digest: str) -> None:
    rows = db.execute(
        "SELECT o.id, o.request_key, o.status AS op_status, o.params, "
        "r.status AS reservation_status "
        "FROM operations o "
        "LEFT JOIN reservations r ON r.operation_id = o.id AND r.run_id=o.run_id AND r.effect_key=o.request_key AND r.version=1 "
        "WHERE o.run_id = %s AND o.kind = 'evaluation'",
        (rid,),
    ).fetchall()

    all_keys = {row["request_key"] for row in rows}
    candidates = {
        row["request_key"]: row
        for row in rows
        if row["op_status"] == "running" and row["reservation_status"] == "held"
    }
    seen: set[str] = set()

    for item in report["branches"]:
        name = item["name"]
        for idx, attempt_result in enumerate(item["attempts"], start=1):
            key = f"evaluate:{name}:{idx}"
            seen.add(key)
            row = candidates.get(key)
            if row is None:
                if key in all_keys:
                    raise Conflict(f"wrong status for evaluation: {key}")
                raise Conflict(f"missing evaluation operation: {key}")
            params = row["params"]
            if params != {"branch": name, "attempt": idx, "digest": digest}:
                raise Conflict(f"params mismatch for evaluation: {key}")
            finish(db, row["id"], "succeeded", result=attempt_result)
            db.execute(
                "UPDATE reservations SET status = 'spent' WHERE operation_id = %s",
                (row["id"],),
            )

    extra = all_keys - seen
    if extra:
        raise Conflict(f"extra evaluation operations: {sorted(extra)}")


def observations(db: Connection, tenant: str, run_ids: list[str]) -> dict[str, dict]:
    """Return status and latest 20 events per run for the given tenant."""
    if not run_ids:
        return {}
    sql = (
        "SELECT r.id AS run_id, j.status AS status, e.seq AS seq, "
        "e.kind AS kind, e.at AS at "
        "FROM runs r "
        "JOIN fleet_jobs j ON j.run_id = r.id AND j.tenant = r.tenant "
        "LEFT JOIN LATERAL ("
        "SELECT seq, kind, at FROM fleet_events "
        "WHERE run_id = r.id ORDER BY seq DESC LIMIT 20"
        ") e ON TRUE "
        "WHERE r.id = ANY(%s::text[]) AND r.tenant = %s "
        "AND r.task = 'workstream' "
        "ORDER BY r.id, e.seq ASC"
    )
    rows = db.execute(sql, (run_ids, tenant)).fetchall()
    result: dict[str, dict] = {}
    for row in rows:
        entry = result.setdefault(row["run_id"], {"status": row["status"], "events": []})
        if row["seq"] is not None:
            entry["events"].append(
                {
                    "seq": int(row["seq"]),
                    "kind": str(row["kind"]),
                    "at": row["at"].isoformat(),
                }
            )
    return result
