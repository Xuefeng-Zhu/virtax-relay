"""Observe and promote the actual storage, delivery and ingress database from one R01 trial."""

import json
import re
import shlex

from scripts.hub_protection import wait
from scripts.hub_protection_pg import Cluster
from server.hub_protection import lsn, reconcile_orders, require

CONFIRMED = [101, 103]
FIELDS = ("id", "xid", "format", "state")


class ProtectedOrders:
    """An independent client observes successful writes. Only the operator can issue canaries."""

    def __init__(self, lab, scope_key):
        require(re.fullmatch(r"relay-fence-[a-f0-9]{16}\|production", scope_key), "Wrong lab scope")
        self.lab, self.key = lab, scope_key
        self.keys = (scope_key, scope_key + "|route", scope_key + "|external")
        self.receipts = []

    def boot(self):
        self.cluster = Cluster(self.lab)
        self.cluster.bootstrap()

    def receipt(self, order_id):
        """Call only after the HTTP observer has acknowledged this exact order."""
        require(order_id in CONFIRMED, "Unexpected source receipt")
        return self._record("source", order_id, 1, "a")

    def _record(self, node, number, generation, host):
        row = json.loads(
            self.cluster.query(
                node,
                f"""
                SELECT row_to_json(r) FROM (
                    SELECT id,xid,format,state,pg_current_wal_flush_lsn() AS lsn,
                           (pg_control_checkpoint()).timeline_id AS timeline
                    FROM relay_trial_order
                    WHERE scope='{self.key}' AND id={number} AND generation={generation}
                      AND host='{host}' AND current_setting('synchronous_commit')='on'
                ) r
                """,
                client=True,
            )
        )
        require(
            row["id"] == number
            and row["xid"].isdigit()
            and lsn(row["lsn"])
            and row["timeline"] == (1 if node == "source" else 2),
            "Missing receipt or wrong writer timeline",
        )
        receipts = self.lab.journal("confirmed.jsonl", [row])
        require(receipts == [*self.receipts, row], "Unexpected observer history")
        self.receipts = receipts
        return row

    def _snapshot(self, node):
        # Each database is private to this run. Extras, including any route orders, are failures.
        return json.loads(
            self.cluster.query(
                node,
                """
                SELECT json_build_object(
                  'fences', (SELECT json_object_agg(scope, ARRAY[state, previous]) FROM relay_trial_fence),
                  'orders', (SELECT json_agg(o ORDER BY seq) FROM relay_trial_order o))
                """,
                client=True,
            )
        )

    def _check(self, snapshot, *, canary=False, active=False):
        fence = ["2|b", "1|a|b"] if active else ["1|a|b", "1|a"]
        require(snapshot["fences"] == dict.fromkeys(self.keys, fence), "Unexpected PostgreSQL fences")
        permitted = CONFIRMED + ([106, 109] if active else [])
        storage = sorted(permitted + ([105] if canary else []))
        orders = snapshot["orders"]
        require(
            all(o["scope"] in (self.key, self.key + "|external") for o in orders),
            "Unknown order scope",
        )
        for key, ids in ((self.key, storage), (self.key + "|external", permitted)):
            actual = [(o["id"], o["generation"], o["host"]) for o in orders if o["scope"] == key]
            expected = [(i, 1, "a") if i in CONFIRMED else (i, 2, "b") for i in ids]
            require(actual == expected, "Unexpected order or writer after replication")
        rows = [{k: o[k] for k in FIELDS} for o in orders if o["scope"] == self.key]
        observed = [o for o in rows if o["id"] in (*CONFIRMED, 105)]
        reconcile_orders(
            self.receipts, observed, confirmed=CONFIRMED + ([105] if canary else []), unknown=[104]
        )
        return rows

    def _replicated(self, writer, standby, timeline, **stage):
        current = self._snapshot(writer)
        self._check(current, **stage)
        through = self.cluster.query(writer, "SELECT pg_current_wal_flush_lsn()", client=True)
        proof = self.cluster.fence(writer, standby, timeline, through)

        def visible():
            # A replacement standby may briefly retain the canary's in-flight snapshot after replay.
            replica = self._snapshot(standby)
            return replica if replica == current else None

        replica = wait(visible, "order and fencing rows visible on standby", timeout=45)
        return proof, replica

    def _canary(self, writer, number, generation, host):
        # The operator writes storage only. Shared row locks keep all three PostgreSQL
        # destinations closed during this transaction. The separate queue stays untouched.
        c = self.cluster
        prefix = f"{c.root}/operator{number}"
        c.pg(
            "client",
            "sh",
            "-ec",
            f"""rc=0
PGAPPNAME=order{number} psql -XqAt -U postgres -h {shlex.quote(self.lab.host(writer))} \
-v ON_ERROR_STOP=1 >{prefix}.ack 2>{prefix}.log <<'SQL' || rc=$?
BEGIN;
SET LOCAL synchronous_commit = on;
WITH held AS MATERIALIZED (
    SELECT scope FROM relay_trial_fence
    WHERE scope IN {self.keys} AND state='1|a|b' AND previous='1|a' FOR SHARE
)
INSERT INTO relay_trial_order(scope,id,generation,host)
SELECT '{self.key}',{number},{generation},'{host}' WHERE (SELECT count(*) FROM held)=3
RETURNING xid
\\g {prefix}.xid
COMMIT;
SELECT {number};
SQL
echo "$rc" >{prefix}.exit""",
            background=True,
        )
        elapsed = c.blocked(writer, number)
        xid = c.pg("client", "cat", prefix + ".xid")
        require(xid.isdigit() and not c.pg("client", "cat", prefix + ".ack"), "Unproven blocked write")
        timeline = int(c.query(writer, "SELECT (pg_control_checkpoint()).timeline_id"))
        require(timeline == (1 if writer == "source" else 2), "Wrong canary timeline")
        return dict(id=number, xid=xid, timeline=timeline, wait_event="SyncRep", observed_wait_s=elapsed)

    def _outcome(self, number, *, acknowledged):
        c = self.cluster
        prefix = f"{c.root}/operator{number}"
        code = wait(
            lambda: c.pg("client", "sh", "-ec", f"if test -s {prefix}.exit; then cat {prefix}.exit; fi"),
            "operator client exit",
        )
        ack = c.pg("client", "cat", prefix + ".ack")
        require(
            (code == "0" and ack == str(number)) if acknowledged else (code != "0" and not ack),
            "Unexpected operator acknowledgment",
        )

    def promote(self):
        c = self.cluster
        before, original = self._replicated("source", "standby", 1)
        c.pg("standby", "pg_ctl", "-D", c.db, "-w", "-m", "fast", "stop")
        uncertain = self._canary("source", 104, 1, "a")
        self.lab.journal("uncertain.jsonl", [dict(uncertain, result="observer_deadline")])
        stopped = self.lab.crash("source")
        require(
            stopped["name"] == "source" and stopped["state"] == "exited:137",
            "Missing hard stop confirmation",
        )
        self._outcome(104, acknowledged=False)
        c.start("standby")
        prior = json.loads(
            c.query(
                "standby",
                """
                SELECT json_build_object('in_recovery', pg_is_in_recovery(),
                    'replay_lsn', pg_last_wal_replay_lsn(),
                    'system_id', (pg_control_system()).system_identifier::text,
                    'timeline', (pg_control_checkpoint()).timeline_id)
                """,
            )
        )
        require(
            prior["in_recovery"] is True
            and prior["system_id"] == c.system_id
            and prior["timeline"] == 1
            and lsn(prior["replay_lsn"]) >= lsn(before["through"])
            and self._snapshot("standby") == original,
            "Restarted standby lost protected data or fences",
        )
        c.pg("standby", "pg_ctl", "-D", c.db, "-w", "promote")
        c.query("standby", "CHECKPOINT")
        recovered = self._snapshot("standby")
        require(recovered == original, "Promotion changed storage or fences")
        rows = self._check(recovered)
        pending = self._canary("standby", 105, 2, "b")
        c.follow("standby", "resync")
        self._outcome(105, acknowledged=True)
        receipt = self._record("standby", 105, 2, "b")
        require(
            all(receipt[k] == pending[k] for k in ("id", "timeline", "xid")),
            "Canary transaction changed",
        )
        after, replica = self._replicated("standby", "resync", 2, canary=True)
        return dict(
            before=before,
            after=after,
            system_id=c.system_id,
            timeline=1,
            receiver="standby",
            replacement="resync",
            confirmed=CONFIRMED,
            first_write=105,
            unknown=[104],
            receipts=self.receipts,
            recovered=rows,
            replica=self._check(replica, canary=True),
            old_writer=stopped,
            before_promotion=prior,
            uncertain=uncertain,
            before_resync=pending,
            held=original,
            reprotected=replica,
        )

    def check_after(self):
        sync, peer = self._replicated("standby", "resync", 2, canary=True, active=True)
        return dict(sync=sync, replica=peer)
