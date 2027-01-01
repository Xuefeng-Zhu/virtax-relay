"""Transactional migrations for dedicated Hub databases or explicitly attached Cloud ledgers."""

import hashlib
from pathlib import Path

from durable.engine import Engine

MIGRATIONS = Path(__file__).with_name("migrations")
QUEUE = "relay.hub.v1"


def migrate(database, *, attached=False):
    mode = "attached" if attached else "dedicated"
    with database.connect() as db, db.transaction():
        # Same lock as the legacy initializer, including on a brand-new database.
        db.execute("SELECT pg_advisory_xact_lock(204182)")
        old = db.execute("""SELECT to_regclass('runs') IS NOT NULL AS runs,
                            to_regclass('fleet_mode') IS NOT NULL AS fleet,
                            to_regclass('ws_lines') IS NOT NULL AS lines""").fetchone()
        if attached:
            if not all(old.values()):
                raise RuntimeError("An attached Hub requires an existing Cloud ledger")
            fleet = db.execute("SELECT to_jsonb(m) AS settings FROM fleet_mode m").fetchone()
            cfg = fleet and fleet["settings"]
            if not cfg or not cfg.get("cloud") or cfg.get("native"):
                raise RuntimeError("Refusing to attach to a non-Cloud ledger")
        elif any(old.values()):
            raise RuntimeError("Use an isolated Hub database or explicitly attach a Cloud ledger")
        db.execute("""CREATE TABLE IF NOT EXISTS hub_ledger (
            singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
            mode text NOT NULL CHECK(mode IN ('dedicated','attached')))""")
        db.execute("INSERT INTO hub_ledger(mode) VALUES (%s) ON CONFLICT DO NOTHING", (mode,))
        if db.execute("SELECT mode FROM hub_ledger").fetchone()["mode"] != mode:
            raise RuntimeError("Hub ledger mode mismatch")
        db.execute("""CREATE TABLE IF NOT EXISTS hub_schema (
            version int PRIMARY KEY, digest text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
        known = db.execute("SELECT version,digest FROM hub_schema ORDER BY version").fetchall()
        files = sorted(MIGRATIONS.glob("*.sql"))
        if len(known) > len(files):
            raise RuntimeError("Hub database was upgraded by a newer controller")
        for n, path in enumerate(files, 1):
            sql = path.read_bytes()
            digest = hashlib.sha256(sql).hexdigest()
            if path.name[:4] != f"{n:03}_":
                raise RuntimeError("Missing migration")
            if n <= len(known):
                if known[n - 1] != {"version": n, "digest": digest}:
                    raise RuntimeError("Hub migration history diverged")
                continue
            db.execute(sql.decode())
            db.execute("INSERT INTO hub_schema(version,digest) VALUES (%s,%s)", (n, digest))
    Engine(database, queue=QUEUE).migrate()
