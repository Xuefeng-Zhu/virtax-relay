from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row


def uid(prefix):
    return f"{prefix}_{uuid4().hex}"


class DB:
    def __init__(self, url):
        self.url = url

    def connect(self):
        return psycopg.connect(self.url, row_factory=dict_row, autocommit=True)

    def migrate(self):
        with self.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(204182)")
            if db.execute("SELECT to_regclass('hub_ledger') AS marker").fetchone()["marker"]:
                if db.execute("SELECT mode FROM hub_ledger").fetchone()["mode"] != "attached":
                    raise RuntimeError("This ledger belongs to the Hub controller")
            db.execute(Path(__file__).with_name("schema.sql").read_text())

    def bind_native(self, endpoint):
        # Do not replay previously queued work against a different cluster.
        with self.connect() as db, db.transaction():
            db.execute(
                "INSERT INTO native_binding(endpoint) VALUES (%s) ON CONFLICT DO NOTHING", (endpoint,)
            )
            if db.execute("SELECT endpoint FROM native_binding").fetchone()["endpoint"] != endpoint:
                raise RuntimeError("This ledger is bound to a different Virtax API endpoint")


def policy(db, run_id):
    return db.execute(
        "SELECT * FROM policies WHERE run_id=%s ORDER BY version DESC LIMIT 1", (run_id,)
    ).fetchone()


def budget(db, run):
    totals = db.execute(
        """SELECT count(*) FILTER (WHERE status='spent') AS spent,
                           count(*) FILTER (WHERE status IN ('held','sent')) AS held
                           FROM reservations WHERE run_id=%s""",
        (run["id"],),
    ).fetchone()
    return {"limit": run["budget_limit"], **totals}


def public(op):
    return {k: v for k, v in op.items() if k not in {"provider_args", "next_attempt", "request_key"}}


def snapshot(db, run):
    rid = run["id"]

    def rows(table, order="created_at"):
        return db.execute(f"SELECT * FROM {table} WHERE run_id=%s ORDER BY {order}", (rid,)).fetchall()

    ops = db.execute(
        """SELECT *, round(1000*extract(epoch from (finished_at-created_at)),2)::float AS elapsed_ms
                        FROM operations WHERE run_id=%s ORDER BY seq""",
        (rid,),
    ).fetchall()
    return {
        **run,
        "branches": rows("branches"),
        "checkpoints": rows("checkpoints"),
        "resources": rows("resources", "id"),
        "policy": policy(db, rid),
        "policies": rows("policies", "version"),
        "budget": budget(db, run),
        "receipts": rows("receipts"),
        "reservations": rows("reservations", "operation_id"),
        "selected": next(iter(rows("artifacts")), None),
        "operations": [public(o) for o in ops],
    }
