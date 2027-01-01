"""Emulator-only loss trials. A database fence precedes any replacement work."""

from psycopg.types.json import Jsonb

from . import workload
from .actions import Denied
from .db import uid
from .provider import ReviewRequired


def superseded(db, op):
    """An older observation can complete after the operator has fenced its VM."""
    return db.execute(
        """SELECT 1 FROM operations WHERE run_id=%s AND kind='worker_loss'
           AND params->>'branch_id'=%s AND seq>%s LIMIT 1""",
        (op["run_id"], op["params"]["branch_id"], op["seq"]),
    ).fetchone()


# Follow only actual restore edges, stopping at each source Point. A manual
# rewind must not make abandoned later edits eligible for automatic replay.
_LINEAGE = """
    WITH RECURSIVE lineage(generation, cutoff, depth) AS (
        SELECT %(generation)s::integer, %(seq)s::bigint, 1
        UNION ALL
        SELECT c.generation, capture.seq + 1, l.depth + 1
        FROM lineage l JOIN operations rewind
          ON rewind.run_id=%(run_id)s AND rewind.params->>'branch_id'=%(branch_id)s
          AND rewind.kind IN ('restore','worker_loss') AND rewind.status='succeeded'
          AND rewind.params->>'generation'=(l.generation - 1)::text AND rewind.seq < l.cutoff
        JOIN checkpoints c ON c.id=coalesce(rewind.params->>'checkpoint_id',rewind.result->>'checkpoint_id')
          AND c.run_id=rewind.run_id AND c.branch_id=%(branch_id)s AND c.generation < l.generation
        JOIN resources r ON r.id=c.point_id
        JOIN operations capture ON capture.id=r.operation_id
        WHERE l.depth < 64
    )
"""


def _scope(op):
    return dict(op["params"], run_id=op["run_id"], seq=op["seq"])


def _point(db, op):
    return db.execute(
        _LINEAGE
        + """
        SELECT c.*, o.seq FROM lineage l JOIN checkpoints c ON c.generation=l.generation
        JOIN resources r ON r.id=c.point_id AND r.run_id=c.run_id AND r.kind='point'
        JOIN operations o ON o.id=r.operation_id AND o.run_id=c.run_id AND o.seq < l.cutoff
        JOIN fake_objects f ON f.id=c.point_id
        WHERE c.run_id=%(run_id)s AND c.branch_id=%(branch_id)s AND c.shared_ready AND c.simulated
          AND NOT r.destroyed AND NOT r.removing
          AND o.kind='checkpoint' AND o.status='succeeded'
          AND o.result->>'evidence'='verified before capture' AND o.result->>'checkpoint_id'=c.id
          AND o.result->>'point_id'=c.point_id AND o.params->>'branch_id'=c.branch_id
          AND o.params->>'generation'=c.generation::text
          AND f.data->>'run_id'=c.run_id AND f.data->>'point_owner'=o.id
          AND f.data->'shared_ready'='true'::jsonb AND f.data->'state'=c.state
          AND NOT EXISTS (SELECT 1 FROM operations d WHERE d.run_id=c.run_id AND d.kind='destroy'
              AND d.seq < %(seq)s AND d.params->>'resource_id'=c.point_id
              AND d.status IN ('queued','running','pending'))
        ORDER BY o.seq DESC LIMIT 1""",
        _scope(op),
    ).fetchone()


def _lost_edits(db, op, point):
    # A repeat of the current patch has the same progress and costs no edit.
    return db.execute(
        _LINEAGE
        + """
        SELECT DISTINCT ON (progress) o.id AS operation_id, l.generation,
               (o.result->'state'->>'progress')::int AS progress,
               o.result->'state'->>'strategy' AS strategy, o.result->'state'->>'sha256' AS sha256
        FROM lineage l JOIN operations o ON o.seq < l.cutoff AND o.params->>'generation'=l.generation::text
        WHERE o.run_id=%(run_id)s AND o.params->>'branch_id'=%(branch_id)s
          AND o.kind='mutate' AND o.status='succeeded' AND o.seq > %(point_seq)s
          AND (o.result->'state'->>'progress')::int > %(progress)s
        ORDER BY progress, o.seq LIMIT 64""",
        dict(_scope(op), point_seq=point["seq"], progress=point["state"]["progress"]),
    ).fetchall()


def fence(db, op):
    """Called under the run lock shared by authorization and mock dispatch."""
    rid, params = op["run_id"], op["params"]
    old = db.execute(
        """SELECT b.* FROM branches b JOIN resources r ON r.id=b.machine_id AND r.run_id=b.run_id
           WHERE b.run_id=%s AND b.id=%s AND b.generation=%s AND b.phase='running'
             AND b.worker_id IS NOT NULL AND NOT r.removing AND NOT r.destroyed
           FOR UPDATE OF r,b""",
        (rid, params["branch_id"], params["generation"]),
    ).fetchone()
    if not old:
        raise Denied("Worker loss requires the current running generation")
    db.execute("UPDATE branches SET phase='uncertain',worker_id=NULL WHERE id=%s", (old["id"],))
    db.execute("UPDATE resources SET destroyed=true WHERE id=%s", (old["machine_id"],))
    db.execute("DELETE FROM fake_objects WHERE id=%s AND data->>'run_id'=%s", (old["machine_id"], rid))
    # Sent reservations remain charged until a receipt resolves them, even if
    # the worker crashed before importing it.
    db.execute(
        """UPDATE reservations r SET status='released' FROM operations o
           WHERE r.operation_id=o.id AND r.run_id=%s AND r.status='held'
           AND o.params->>'branch_id'=%s AND o.params->>'generation'=%s""",
        (rid, old["id"], str(old["generation"])),
    )
    point = _point(db, op)
    report = dict(
        simulated=True,
        safe_to_drain=False,
        shared_ready=bool(point),
        branch_id=old["id"],
        previous_generation=old["generation"],
        previous_machine_id=old["machine_id"],
        previous_worker_id=old["worker_id"],
        previous_sha256=old["state"]["sha256"],
        checkpoint_id=None,
        point_id=None,
        checkpoint_generation=None,
        replay_gap=None,
        lost_work=[],
    )
    plan = {"run_id": rid}
    if point:
        gap = old["state"]["progress"] - point["state"]["progress"]
        edits = _lost_edits(db, op, point)
        report.update(
            checkpoint_id=point["id"],
            point_id=point["point_id"],
            checkpoint_generation=point["generation"],
            replay_gap=gap,
            lost_work=edits,
            lost_work_truncated=gap > len(edits),
        )
        plan.update(
            point_id=point["point_id"],
            machine_id=uid("sim_vm"),
            worker_id="local-02" if old["worker_id"] != "local-02" else "local-01",
        )
    return db.execute(
        "UPDATE operations SET provider_args=%s,result=%s WHERE id=%s RETURNING *",
        (Jsonb(plan), Jsonb(report), op["id"]),
    ).fetchone()


def replace(db, op_id, args):
    """The emulator stores object, ownership and acknowledgement in one transaction.

    Locking the intent makes a missing receipt conclusive even after a crash.
    Only the precommitted identity may be allocated, with no upsert or external RPC.
    """
    op = db.execute(
        """SELECT o.* FROM operations o JOIN runs r ON r.id=o.run_id
           WHERE o.id=%s AND o.kind='worker_loss' AND o.status='running' AND r.provider='emulator'
           FOR UPDATE OF o""",
        (op_id,),
    ).fetchone()
    if not op or op["provider_args"] != args:
        raise ReviewRequired("Recovery intent mismatch")
    if not args.get("point_id"):
        raise ReviewRequired("No verified shared-ready emulator Point on this branch. Review required.")
    prior = db.execute("SELECT result FROM fake_calls WHERE operation_id=%s", (op_id,)).fetchone()
    if prior:
        return prior["result"]
    point = _point(db, op)
    if not point or point["point_id"] != args["point_id"]:
        raise ReviewRequired("Recovery Point no longer verified")
    machine = args["machine_id"]
    if db.execute(
        """SELECT 1 FROM resources WHERE id=%s OR operation_id=%s
           UNION ALL SELECT 1 FROM fake_objects WHERE id=%s""",
        (machine, op_id, machine),
    ).fetchone():
        raise ReviewRequired("Conflicting replacement identity")
    result = dict(machine_id=machine, worker_id=args["worker_id"], state=point["state"])
    db.execute(
        "INSERT INTO resources(id,run_id,operation_id,kind) VALUES (%s,%s,%s,'machine')",
        (machine, op["run_id"], op_id),
    )
    db.execute(
        "INSERT INTO fake_objects VALUES (%s,%s)", (machine, Jsonb(dict(result, run_id=op["run_id"])))
    )
    db.execute("INSERT INTO fake_calls VALUES (%s,%s)", (op_id, Jsonb(result)))
    return result


def activate(db, op, result):
    """Recheck the fence, replacement identity and copied evidence before promotion."""
    args, report = op["provider_args"], op["result"]
    point = _point(db, op)
    if not point or point["id"] != report["checkpoint_id"]:
        raise ReviewRequired("Recovery Point unavailable")
    state = point["state"]
    expected = dict(machine_id=args["machine_id"], worker_id=args["worker_id"], state=state)
    if (
        not workload.same_state(result, expected)
        or not workload.same_state(workload.execute(state["strategy"], state), state)
        or report["replay_gap"] < 0
        or report["previous_worker_id"] == args["worker_id"]
    ):
        raise ReviewRequired("Unverified replacement evidence")
    row = db.execute(
        """UPDATE branches b SET machine_id=r.id,worker_id=%s,phase='running',generation=generation+1,
                  checkpoint_id=%s,state=%s FROM resources r JOIN fake_objects f ON f.id=r.id
           WHERE r.id=%s AND r.run_id=b.run_id AND r.operation_id=%s AND NOT r.destroyed AND NOT r.removing
             AND f.data=%s AND b.id=%s AND b.run_id=%s AND b.generation=%s AND b.machine_id=%s
             AND b.phase='uncertain' AND b.worker_id IS NULL RETURNING b.generation""",
        (
            args["worker_id"],
            point["id"],
            Jsonb(state),
            args["machine_id"],
            op["id"],
            Jsonb(dict(expected, run_id=op["run_id"])),
            report["branch_id"],
            op["run_id"],
            report["previous_generation"],
            report["previous_machine_id"],
        ),
    ).fetchone()
    if not row:
        raise ReviewRequired("Fenced generation or replacement changed")
    return dict(report, **expected, generation=row["generation"])
