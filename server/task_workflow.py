"""Bridge approved Fleet runs to the standalone durable scheduler.

Fleet owns placement and current grant checks. The engine owns attempt tokens,
checkpoints, recovery and the result decision. Never expose the internal queue
as an externally dispatchable action registry.
"""

import re
import socket
from uuid import uuid4

from durable import Engine

from .controller import Conflict
from .jobs import event

QUEUE = "relay.workstreams.v1"
DECISION = "review/then/select"


def _graph(live):
    return {
        "steps": {
            "evaluate": {
                "kind": "activity",
                "name": "relay.external" if live else "relay.local",
                "attempts": 1 if live else 3,
                "backoff": 0,
            },
            "review": {
                "kind": "if",
                "condition": {"$eq": [{"$ref": "steps.evaluate.stage"}, "tested"]},
                "after": ["evaluate"],
                "then": {
                    "steps": {
                        "select": {
                            "kind": "approval",
                            "name": "select-passing-result",
                        },
                    }
                },
                "input": {"$ref": "steps.evaluate"},
                "else": {"steps": {}, "output": None},
            },
        }
    }


class TaskWorkflow:
    # A released Fleet slot alone is not sufficient authority for takeover.
    eligible = """NOT EXISTS (
        SELECT 1 FROM dw_steps s WHERE s.run_id=j.run_id AND s.path='evaluate'
        AND s.status='running' AND s.due_at>statement_timestamp())"""

    local = f"""EXISTS (
        SELECT 1 FROM dw_runs d JOIN dw_steps s ON s.run_id=d.id AND s.path='evaluate'
        WHERE d.id=j.run_id AND d.tenant=j.tenant AND d.queue='{QUEUE}' AND s.name='relay.local')"""

    def __init__(self, database):
        self.engine = Engine(database, queue=QUEUE, lease_seconds=15)
        host = re.sub(r"[^A-Za-z0-9_.-]", "-", socket.gethostname())[:64] or "worker"
        self.worker = f"{host}.{uuid4().hex}"

    @staticmethod
    def configure(db, slots, tenant_slots):
        # Only the controller sets capacity. Joining workers share those slots.
        db.execute("""CREATE TABLE IF NOT EXISTS ws_dispatch (
            singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
            slots int NOT NULL CHECK(slots BETWEEN 1 AND 8),
            tenant_slots int NOT NULL CHECK(tenant_slots BETWEEN 1 AND 8))""")
        db.execute(
            """INSERT INTO ws_dispatch(slots,tenant_slots) VALUES (%s,%s)
               ON CONFLICT(singleton) DO UPDATE SET slots=excluded.slots,tenant_slots=excluded.tenant_slots""",
            (slots, tenant_slots),
        )

    @staticmethod
    def limits(db):
        limits = db.execute("""SELECT slots,tenant_slots FROM ws_dispatch, fleet_mode
            WHERE cloud AND NOT native AND NOT scoped""").fetchone()
        if not limits:
            raise RuntimeError("Expected a migrated Relay task ledger")
        return limits

    def reclaim(self, db, *, local_only):
        # A standby may poll a different slot. Free all abandoned workstream
        # placements so that dead owners cannot pin a tenant's only pool node.
        candidates = db.execute(
            f"""SELECT j.run_id FROM fleet_jobs j WHERE j.slot IS NOT NULL
                AND j.manifest->>'task'='workstream' AND {self.eligible}
                AND {self.local if local_only else "TRUE"} ORDER BY j.run_id"""
        ).fetchall()
        for row in candidates:
            rid = row["run_id"]
            # A heartbeat might have been committing when we observed expiry.
            # Serialize with that heartbeat and recheck under a fresh snapshot.
            db.execute("SELECT 1 FROM dw_runs WHERE id=%s FOR UPDATE", (rid,))
            if db.execute(
                f"""UPDATE fleet_jobs j SET slot=NULL WHERE j.run_id=%s
                    AND j.slot IS NOT NULL AND {self.eligible}""",
                (rid,),
            ).rowcount:
                event(db, rid, "restart", "Reclaimed workstream placement after lease ended")

    def admit(self, db, tenant, stream_id, v, live):
        rid = v["run_id"]
        self.engine.start(
            tenant,
            rid,
            _graph(live),
            {"stream": stream_id, "version": v["number"], "digest": v["digest"]},
            db=db,
            run_id=rid,
        )

    def begin(self, db, rid, slot):
        lease = self.engine.claim(
            f"{self.worker}.{slot}", ["relay.local", "relay.external"], run_id=rid, db=db
        )
        if not lease:
            raise Conflict("Activity could not acquire its lease")
        return lease

    def exists(self, db, tenant, rid):
        return (
            db.execute(
                "SELECT 1 FROM dw_runs WHERE id=%s AND queue=%s AND tenant=%s",
                (rid, QUEUE, tenant),
            ).fetchone()
            is not None
        )

    def recoverable(self, db, tenant, v, *, startup=False):
        if v.get("engine") != "fleet" or not v.get("run_id") or not v.get("digest"):
            return False
        step = db.execute(
            """SELECT s.name,s.attempt,s.max_attempts,s.due_at>clock_timestamp() AS active
               FROM dw_steps s JOIN dw_runs r ON r.id=s.run_id
               WHERE s.run_id=%s AND r.tenant=%s AND r.queue=%s AND r.status='running'
                 AND s.path='evaluate' AND s.status='running' AND s.input->>'digest'=%s""",
            (v["run_id"], tenant, QUEUE, v["digest"]),
        ).fetchone()
        if not step:
            return False
        if step["active"]:
            return startup
        return step["name"] == "relay.local" and step["attempt"] < step["max_attempts"]

    def hold(self, db, rid, reason):
        row = db.execute("SELECT tenant FROM runs WHERE id=%s", (rid,)).fetchone()
        if row and self.exists(db, row["tenant"], rid):
            self.engine.stop(row["tenant"], rid, reason, held=True, db=db)

    def selected(self, db, tenant, v, actor):
        rid = v["run_id"]
        if self.exists(db, tenant, rid):
            choice = v["selection"]
            key = f"select:{choice['branch']}:{choice['sha256']}"
            self.engine.approve(tenant, rid, DECISION, key, actor, True, db=db)

    def supersede(self, db, tenant, v):
        rid = v.get("run_id")
        if v["stage"] == "tested" and rid and self.exists(db, tenant, rid):
            self.engine.stop(tenant, rid, "superseded by a new version", db=db)
