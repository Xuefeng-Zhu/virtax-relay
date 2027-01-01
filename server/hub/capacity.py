"""PostgreSQL capacity reservations for the development investigation pool.

Inventory `host` is the trusted physical-host identity. `free` is the measured
count of unoccupied slots, so only pending reservations are subtracted from it.
Call `activate` once the measured `free` reflects the environment's slot.
All `db` functions need a psycopg connection with dict rows, inside a transaction.
"""

from collections import Counter
from copy import deepcopy

POOL = "development"


def _host(value: object) -> str:
    return value.strip().rstrip(".").casefold() if isinstance(value, str) else ""


def eligible(nodes: list[dict], production_hosts, now: int) -> list[dict]:
    """Return detached copies of usable nodes, including full ones for preemption."""
    if isinstance(production_hosts, str):
        raise TypeError("production_hosts must be a collection of hosts")
    blocked = {_host(h) for h in production_hosts}
    # Any alias not explicitly non-production taints its host, even if expired.
    blocked |= {_host(n.get("host")) for n in nodes if n.get("production") is not False}
    ids = Counter(n["id"] for n in nodes if isinstance(n.get("id"), str))
    return [
        deepcopy(n)
        for n in nodes
        if isinstance(n.get("id"), str)
        and n["id"].strip()
        and ids[n["id"]] == 1
        and _host(n.get("host"))
        and _host(n["host"]) not in blocked
        and n.get("pool") == POOL
        and n.get("production") is False
        and n.get("isolated") is True
        and n.get("healthy") is True
        and type(n.get("valid_until")) is int
        and n["valid_until"] > now
        and type(n.get("free")) is int
        and n["free"] >= 0
        and isinstance(n.get("tasks"), list)
    ]


def _slots(nodes: list[dict]) -> dict[str, int]:
    """Aliases share one machine, so trust the lowest measurement per host."""
    slots: dict[str, int] = {}
    for node in nodes:
        host = _host(node["host"])
        slots[host] = min(node["free"], slots.get(host, node["free"]))
    return slots


def available(db, nodes: list[dict], production_hosts, now: int) -> list[dict]:
    """Return an advisory snapshot. Aliases repeat their host's slots; do not sum them."""
    result = eligible(nodes, production_hosts, now)
    rows = db.execute(
        "SELECT host_id, count(*) AS n FROM hub_capacity WHERE state = 'pending' GROUP BY host_id"
    ).fetchall()
    pending = {row["host_id"]: row["n"] for row in rows}
    slots = _slots(result)
    for node in result:
        host = _host(node["host"])
        node["free"] = max(0, slots[host] - pending.get(host, 0))
    return result


def reserve(
    db, nodes: list[dict], production_hosts, now: int, node_id: str, environment_id: str
) -> bool:
    """Claim a pending slot. Locks are held until the caller's transaction ends."""
    usable = eligible(nodes, production_hosts, now)
    node = next((n for n in usable if n["id"] == node_id), None)
    if node is None or not isinstance(environment_id, str) or not environment_id.strip():
        return False
    # A repeatable-read snapshot would miss claims committed while we waited.
    level = db.execute("SELECT current_setting('transaction_isolation') AS level").fetchone()
    if level["level"] == "repeatable read":
        raise RuntimeError("reserve requires read committed or serializable isolation")
    host = _host(node["host"])
    for key in sorted((f"hub-capacity:host:{host}", f"hub-capacity:node:{node_id}")):
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))

    def existing():
        return db.execute(
            "SELECT node_id, host_id, state, valid_until FROM hub_capacity WHERE environment_id = %s",
            (environment_id,),
        ).fetchone()

    def matches(row) -> bool:
        return (
            row is not None
            and row["node_id"] == node_id
            and row["host_id"] == host
            and row["state"] in ("pending", "active")
            and row["valid_until"] > now
        )

    if (row := existing()) is not None:
        return matches(row)
    pending = db.execute(
        "SELECT count(*) AS n FROM hub_capacity WHERE state = 'pending' AND host_id = %s",
        (host,),
    ).fetchone()["n"]
    if pending >= _slots(usable)[host]:
        return False
    inserted = db.execute(
        "INSERT INTO hub_capacity (environment_id, node_id, host_id, state, valid_until) "
        "VALUES (%s, %s, %s, 'pending', %s) ON CONFLICT (environment_id) DO NOTHING",
        (environment_id, node_id, host, node["valid_until"]),
    ).rowcount
    # The same environment may have been claimed concurrently under other locks.
    return inserted == 1 or matches(existing())


def activate(db, environment_id: str, node_id: str, host_id: str, now: int) -> bool:
    return (
        db.execute(
            "UPDATE hub_capacity SET state = 'active' WHERE environment_id = %s "
            "AND node_id = %s AND host_id = %s AND state IN ('pending', 'active') "
            "AND valid_until > %s",
            (environment_id, node_id, _host(host_id), now),
        ).rowcount
        == 1
    )


def release(db, environment_id: str) -> bool:
    """Call only after release of the environment's resources is confirmed."""
    return (
        db.execute(
            "UPDATE hub_capacity SET state = 'released' "
            "WHERE environment_id = %s AND state IN ('pending', 'active')",
            (environment_id,),
        ).rowcount
        == 1
    )
