"""A synthetic 'post build report' service. The effect identity is (run, report key).

Reservations, delivery and receipt import deliberately commit separately. Neither
the VM nor a checkpoint can authorize a delivery, or return budget to the run.
"""

from .db import budget, policy, uid
from .provider import Pending, ReviewRequired


class Denied(Exception):
    pass


def lock_run(db, rid):
    return db.execute("SELECT * FROM runs WHERE id=%s FOR UPDATE", (rid,)).fetchone()


def authorize(db, run_id, params):
    branch = db.execute(
        """SELECT b.generation, r.destroyed FROM branches b JOIN resources r ON b.machine_id=r.id
                        AND b.phase='running' AND NOT r.removing
                        WHERE b.run_id=%s AND b.id=%s""",
        (run_id, params["branch_id"]),
    ).fetchone()
    if not branch or branch["generation"] != params["generation"] or branch["destroyed"]:
        raise Denied("Stale or inactive branch generation")
    current = policy(db, run_id)
    if not current["allowed"]:
        raise Denied(f"Report permission revoked · policy v{current['version']}")
    return current["version"]


def reserve(db, op):
    rid, params = op["run_id"], op["params"]
    key = params["effect_key"]
    with db.transaction():
        run = lock_run(db, rid)
        if db.execute(
            "SELECT 1 FROM reservations WHERE operation_id=%s AND status='released'", (op["id"],)
        ).fetchone():
            raise Denied("Authorization changed before delivery")
        existing = db.execute(
            """SELECT * FROM reservations WHERE run_id=%s AND effect_key=%s
                                 AND status != 'released'""",
            (rid, key),
        ).fetchone()
        # Resume our own delivery even after revocation. Accounting for a write
        # that already happened never authorizes another write.
        if existing and existing["operation_id"] == op["id"]:
            return existing["status"]
        version = authorize(db, rid, params)
        if existing:
            if existing["status"] != "spent":
                raise ReviewRequired("This report already has an unresolved reservation")
            return "spent"
        totals = budget(db, run)
        if totals["held"] + totals["spent"] >= totals["limit"]:
            raise Denied("Shared run budget exhausted")
        db.execute("INSERT INTO reservations VALUES (%s,%s,%s,%s,'held')", (op["id"], rid, key, version))
        return "held"


def dispatch(db, op):
    rid, params = op["run_id"], op["params"]
    with db.transaction():
        lock_run(db, rid)
        # Policy updates take the same row lock. Revocation linearizes either
        # before the mock service write or after it, never in between.
        try:
            version = authorize(db, rid, params)
        except Denied:
            db.execute(
                "UPDATE reservations SET status='released' WHERE operation_id=%s AND status='held'",
                (op["id"],),
            )
            return False
        sent = db.execute(
            """UPDATE reservations SET status='sent', version=%s
                          WHERE operation_id=%s AND status='held' RETURNING effect_key""",
            (version, op["id"]),
        ).fetchone()
        if sent and params["simulate"] != "unknown":
            db.execute(
                """INSERT INTO deliveries(run_id,effect_key,operation_id,version)
                          VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (rid, params["effect_key"], op["id"], version),
            )
        return True


def perform(db, op):
    rid, params = op["run_id"], op["params"]
    status = reserve(db, op)
    if status == "held":
        if not dispatch(db, op):
            raise Denied("Authorization changed before delivery")
        if params["simulate"] == "lost_ack":
            raise Pending("Mock acknowledgement lost. Looking up delivery.")
    with db.transaction():
        lock_run(db, rid)
        record = db.execute(
            "SELECT * FROM deliveries WHERE run_id=%s AND effect_key=%s", (rid, params["effect_key"])
        ).fetchone()
        if not record:
            raise ReviewRequired("Delivery uncertain. One unit held for manual review. Do not resend.")
        db.execute(
            """INSERT INTO receipts VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (
                uid("rcpt"),
                rid,
                record["effect_key"],
                record["operation_id"],
                record["version"],
                record["delivered_at"],
            ),
        )
        db.execute(
            "UPDATE reservations SET status='spent' WHERE operation_id=%s", (record["operation_id"],)
        )
        receipt = db.execute(
            "SELECT id FROM receipts WHERE run_id=%s AND effect_key=%s", (rid, params["effect_key"])
        ).fetchone()
        return {
            "receipt_id": receipt["id"],
            "reused": record["operation_id"] != op["id"],
            "effect_key": record["effect_key"],
            "version": record["version"],
        }
