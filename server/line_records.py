"""Exhausted POSIX fork lineage, never an allocated VM or resumable snapshot."""

import hashlib
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from .controller import Conflict
from .db import uid
from .jobs import event

_MODE = "local-fork"
_BINDING = "posix"
_GENERATION = 1
_PHASE = "finished"
_PARENT_NAME = "prepared"


_BRANCH_INSERT = """
INSERT INTO branches
    (id, run_id, name, generation, binding,
     machine_id, worker_id, phase, checkpoint_id, state)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def record(db: Connection, rid: str, report: dict[str, Any]) -> None:
    """Record a validated local-fork proof as branch/checkpoint lineage."""
    mode = report.get("mode")
    if mode != _MODE:
        raise Conflict(f"record requires mode {_MODE!r}, got {mode!r}")

    proof = report["proof"]
    marker = proof["marker"]
    base_sha256 = proof["base_sha256"]

    parent_id = uid("br")
    db.execute(
        _BRANCH_INSERT,
        (
            parent_id,
            rid,
            _PARENT_NAME,
            _GENERATION,
            _BINDING,
            None,
            None,
            _PHASE,
            None,
            Jsonb({"marker": marker, "base_sha256": base_sha256}),
        ),
    )
    event(db, rid, "branch", f"prepared parent branch {parent_id}")

    checkpoint_id = uid("cp")
    db.execute(
        """
INSERT INTO checkpoints
    (id, run_id, branch_id, generation, state, binding,
     point_id, simulated, shared_ready)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
""",
        (
            checkpoint_id,
            rid,
            parent_id,
            _GENERATION,
            Jsonb(
                {
                    "marker": marker,
                    "base_sha256": base_sha256,
                    "kind": _MODE,
                    "exhausted": True,
                    "recoverable": False,
                    "supported_operations": [],
                }
            ),
            _BINDING,
            None,
            False,
            False,
        ),
    )
    event(db, rid, "checkpoint", f"checkpoint {checkpoint_id} of exhausted local-fork source")

    for branch in report["branches"]:
        attempts = branch["attempts"]
        final = attempts[-1]
        branch_id = uid("br")
        db.execute(
            _BRANCH_INSERT,
            (
                branch_id,
                rid,
                branch["name"],
                _GENERATION,
                _BINDING,
                None,
                None,
                _PHASE,
                checkpoint_id,
                Jsonb(
                    {
                        "parent_branch_id": parent_id,
                        "sha256": final["sha256"],
                        "passed": final["passed"],
                        "attempt_count": len(attempts),
                    }
                ),
            ),
        )
        event(
            db,
            rid,
            "branch",
            f"child branch {branch['name']} {branch_id} with {len(attempts)} verified attempts",
        )


def select(db: Connection, rid: str, selection: dict[str, Any], source: str) -> None:
    """Record the artifact for the strictly passed branch matching selection."""
    sha256 = selection["sha256"]
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    if digest != sha256:
        raise Conflict(f"source sha256 {digest} does not match selection {sha256}")

    row = db.execute(
        """
SELECT id, generation
FROM branches
WHERE run_id = %s
  AND name = %s
  AND binding = %s
  AND generation = %s
  AND state->>'sha256' = %s
  AND state->'passed' = 'true'::jsonb
""",
        (rid, selection["branch"], _BINDING, _GENERATION, sha256),
    ).fetchone()
    if row is None:
        raise Conflict(
            f"no passed {_BINDING} branch {selection['branch']!r} at sha256 {sha256} for run {rid}"
        )

    db.execute(
        """
INSERT INTO artifacts (run_id, branch_id, generation, sha256, source)
VALUES (%s, %s, %s, %s, %s)
""",
        (rid, row["id"], row["generation"], sha256, source),
    )
    event(db, rid, "selected", f"branch {row['id']} at sha256 {sha256}")
