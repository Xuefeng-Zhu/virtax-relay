"""Real PostgreSQL streaming, archive recovery and unacknowledged-write drill."""

import json
import time
from concurrent.futures import ThreadPoolExecutor

from scripts.hub_orders import PG, write
from scripts.hub_protection import wait
from server.hub_protection import (
    ProtectionError,
    lsn,
    reconcile_orders,
    recovery_segments,
    require,
    require_sync,
    verify_archive,
)

PSQL = ("psql", "-U", "postgres", "-XqAt", "-v", "ON_ERROR_STOP=1")
ROWS = "SELECT row_to_json(o) FROM orders o ORDER BY id"


class Cluster:
    def __init__(self, lab):
        self.lab = lab
        self.root = lab.data
        self.db = self.root + "/db"
        for name in ("source", "standby", "resync", "archive", "client"):
            lab.start(name, PG)

    def pg(self, node, *cmd, **kwargs):
        return self.lab.execute(node, *cmd, user="postgres", **kwargs)

    def query(self, node, sql, *, client=False, socket=None):
        return self.pg(
            "client" if client else node,
            *PSQL,
            "-h",
            self.lab.host(node) if client else socket or self.root,
            stdin=sql.encode(),
        )

    def rows(self, node, **kwargs):
        return [json.loads(row) for row in self.query(node, ROWS, **kwargs).splitlines()]

    def configure(self, node, settings, data=None):
        data = data or self.db
        self.pg(
            node, "sh", "-ec", f"cat >> {data}/postgresql.conf", stdin=("\n" + settings + "\n").encode()
        )

    def start(self, node, data=None):
        data = data or self.db
        if data == self.db:
            self.configure(node, f"listen_addresses = '{self.lab.bind(node)}'")
        self.pg(node, "pg_ctl", "-D", data, "-w", "-t", "30", "-l", data + ".log", "start")

    def bootstrap(self):
        self.pg(
            "source",
            "sh",
            "-ec",
            f'echo "$PGPASSWORD" | initdb -D {self.db} --pwfile=/dev/stdin -U postgres '
            "--auth-host=scram-sha-256 --auth-local=trust --data-checksums",
        )
        self.pg(
            "source",
            "sh",
            "-ec",
            f"cat >> {self.db}/pg_hba.conf",
            stdin="".join(
                f"host {db} postgres {address} scram-sha-256\n"
                for db in ("replication", "all")
                for address in self.lab.pg_clients
            ).encode(),
        )
        self.configure(
            "source",
            f"""
port = {self.lab.pg_port}
unix_socket_directories = '{self.root}'
wal_level = replica
wal_keep_size = '128MB'
fsync = on
full_page_writes = on
synchronous_commit = on
synchronous_standby_names = 'FIRST 1 (standby)'
""",
        )
        self.start("source")
        self.system_id = self.query("source", "SELECT system_identifier FROM pg_control_system()")
        self.follow("source", "standby")
        self.query(
            "source",
            """
            CREATE TABLE orders (
                id integer PRIMARY KEY, format integer NOT NULL, state text NOT NULL DEFAULT 'ready',
                xid text NOT NULL DEFAULT pg_current_xact_id()::text
            );
            CREATE ROLE orders_writer;
            GRANT INSERT, SELECT ON orders TO orders_writer;
        """,
        )

    def follow(self, writer, standby):
        self.pg(
            standby,
            "pg_basebackup",
            "-h",
            self.lab.host(writer),
            "-U",
            "postgres",
            "-D",
            self.db,
            "--checkpoint=fast",
            "-X",
            "stream",
        )
        self.configure(
            standby,
            f"""
primary_conninfo = 'host={self.lab.host(writer)} port={self.lab.pg_port} user=postgres application_name={standby}'
synchronous_standby_names = 'FIRST 1 (resync)'
""",
        )
        self.pg(standby, "touch", self.db + "/standby.signal")
        self.start(standby)
        wait(
            lambda: self.query(
                writer,
                f"""
                SELECT 1 FROM pg_stat_replication WHERE application_name='{standby}'
                AND state='streaming' AND sync_state='sync'
            """,
            ),
            "named synchronous standby",
        )

    def orders(self, writer, first, last):
        # Each INSERT is a standalone transaction. Its SELECT is issued only after a successful COMMIT.
        statements = [
            f"SET application_name = 'order{first}';",
            "SET ROLE orders_writer;",
            "SHOW synchronous_commit;",
        ]
        for i in range(first, last + 1):
            statements.append(f"""
                INSERT INTO orders(id,format) VALUES ({i},1);
                SELECT row_to_json(r) FROM (
                    SELECT o.*, pg_current_wal_flush_lsn() AS lsn FROM orders o WHERE id={i}
                ) r;
            """)
        mode, *lines = self.query(writer, "\n".join(statements), client=True).splitlines()
        require(mode == "on", "Client did not use synchronous commits")
        rows = [json.loads(line) for line in lines]
        require([row["id"] for row in rows] == list(range(first, last + 1)), "Missing reply")
        return self.lab.journal("confirmed.jsonl", rows)

    def fence(self, writer, standby, timeline, through):
        wait(
            lambda: lsn(self.query(standby, "SELECT pg_last_wal_replay_lsn()")) >= lsn(through),
            "receiver replay",
        )

        def ready():
            raw = self.query(
                writer,
                f"""
                SELECT row_to_json(r) FROM (
                    SELECT application_name AS receiver, state, sync_state, flush_lsn,
                        current_setting('fsync') AS fsync, current_setting('synchronous_commit') AS synchronous_commit,
                        current_setting('synchronous_standby_names') AS standby_names,
                        (pg_control_system()).system_identifier::text AS system_id,
                        (pg_control_checkpoint()).timeline_id AS timeline
                    FROM pg_stat_replication WHERE application_name='{standby}' AND flush_lsn >= '{through}'
                ) r
            """,
            )
            return raw and json.loads(raw)

        evidence = wait(ready, "writer flush evidence")
        evidence.update(
            json.loads(
                self.query(
                    standby,
                    """
            SELECT row_to_json(r) FROM (
                SELECT current_setting('fsync') AS receiver_fsync, pg_is_in_recovery() AS receiver_in_recovery,
                    (pg_control_system()).system_identifier::text AS receiver_system_id,
                    pg_last_wal_receive_lsn() AS received_lsn, pg_last_wal_replay_lsn() AS replay_lsn, received_tli
                FROM pg_stat_wal_receiver
            ) r
        """,
                )
            )
        )
        require_sync(
            evidence, receiver=standby, system_id=self.system_id, timeline=timeline, through=through
        )
        return evidence | {"through": through}

    def backup(self):
        self.pg("archive", "mkdir", self.root + "/wal")
        self.pg(
            "archive",
            "sh",
            "-ec",
            f"PGAPPNAME=backup exec pg_receivewal -h {self.lab.host('source')} -U postgres -D {self.root}/wal "
            f"--synchronous > {self.root}/wal.log 2>&1",
            background=True,
        )
        wait(
            lambda: self.query(
                "source",
                """
            SELECT 1 FROM pg_stat_replication WHERE application_name='backup' AND state='streaming'
        """,
            ),
            "continuous WAL receiver",
        )
        self.pg(
            "archive",
            "pg_basebackup",
            "-h",
            self.lab.host("source"),
            "-U",
            "postgres",
            "-D",
            self.root + "/base",
            "-X",
            "none",
            "--checkpoint=fast",
            "--manifest-checksums=SHA256",
        )
        self.mark(100)

    def mark(self, number):
        target = self.query("source", f"SELECT pg_create_restore_point('orders_{number}')")
        self.query("source", "SELECT pg_switch_wal()")
        return target

    def restore(self, number):
        data = f"{self.root}/restore{number}"
        self.pg("archive", "cp", "-a", self.root + "/base", data)
        self.pg("archive", "mkdir", data + "-sock")
        self.configure(
            "archive",
            f"""
listen_addresses = ''
unix_socket_directories = '{data}-sock'
restore_command = 'cp {self.root}/wal/%f %p'
recovery_target_timeline = '1'
recovery_target_name = 'orders_{number}'
recovery_target_action = 'pause'
""",
            data,
        )
        self.pg("archive", "touch", data + "/recovery.signal")
        self.start("archive", data)
        wait(
            lambda: self.query(
                "archive",
                """
            SELECT 1 WHERE pg_is_in_recovery() AND pg_get_wal_replay_pause_state()='paused'
        """,
                socket=data + "-sock",
            ),
            "read-only point in time recovery",
        )
        rows = self.rows("archive", socket=data + "-sock")
        self.pg("archive", "pg_ctl", "-D", data, "-m", "fast", "-w", "stop")
        return rows

    def verify_backup(self, receipts):
        target = self.mark(103)
        manifest = json.loads(self.pg("archive", "cat", self.root + "/base/backup_manifest"))
        size = int(self.query("source", "SELECT pg_size_bytes(current_setting('wal_segment_size'))"))
        args = dict(system_id=self.system_id, timeline=1, target=target, segment_bytes=size)
        required = recovery_segments(manifest, **args)
        wait(
            lambda: required[-1] in self.pg("archive", "ls", self.root + "/wal").splitlines(),
            "WAL archive",
        )

        def hashes():
            lines = self.pg(
                "archive", "sh", "-ec", f"cd {self.root}/wal && sha256sum " + " ".join(required)
            )
            return {name: digest for digest, name in (row.split() for row in lines.splitlines())}

        stored = hashes()
        index = {"segments": stored, "required": required, "ranges": manifest["WAL-Ranges"], **args}
        write(self.lab.output / "archive.json", index)
        verified = self.pg(
            "archive", "pg_verifybackup", f"--wal-directory={self.root}/wal", self.root + "/base"
        )
        segment = self.root + "/wal/" + required[-1]
        self.pg("archive", "mv", segment, self.root + "/withheld")
        present = self.pg("archive", "ls", self.root + "/wal").splitlines()
        self.pg("archive", "mv", self.root + "/withheld", segment)
        incomplete = {name: value for name, value in stored.items() if name in present}
        verify_archive(required, stored, hashes())
        rejected = []
        for reason, verify in (
            ("missing_segment", lambda: verify_archive(required, stored, incomplete)),
            ("wrong_timeline", lambda: recovery_segments(manifest, **(args | {"timeline": 2}))),
        ):
            try:
                verify()
            except ProtectionError:
                rejected.append(reason)
        require(len(rejected) == 2, "Unsafe recovery accepted")
        recovered = {}
        for count in (100, 103):
            rows = self.restore(count)
            write(self.lab.output / f"restored-{count}.json", rows)
            recovered[str(count)] = reconcile_orders(
                receipts[:count], rows, confirmed=range(1, count + 1)
            )
        return {
            "pg_verifybackup": verified,
            "segments": len(required),
            "rejected": rejected,
            "pitr": recovered,
        }

    def cut_sync(self):
        self.pg("standby", "pg_ctl", "-D", self.db, "-w", "-m", "fast", "stop")
        self.pg(
            "client",
            "sh",
            "-ec",
            f"""PGAPPNAME=order104 psql -XqAt -U postgres -h {self.lab.host("source")} -v ON_ERROR_STOP=1 \
              -c "SET ROLE orders_writer; INSERT INTO orders(id,format) VALUES (104,1)" \
              -c "SELECT 104" > {self.root}/ack 2>{self.root}/client.log""",
            background=True,
        )
        elapsed = self.blocked("source", 104)
        require(not self.pg("client", "cat", self.root + "/ack"), "Unexpected acknowledgement")
        self.lab.journal(
            "uncertain.jsonl", [{"id": 104, "result": "observer_deadline", "wait_s": elapsed}]
        )
        return {"wait_event": "SyncRep", "observer_deadline_ms": 500, "observed_wait_s": elapsed}

    def blocked(self, writer, order):
        waiting = f"""
            SELECT 1 FROM pg_stat_activity WHERE application_name='order{order}' AND wait_event='SyncRep'
              AND NOT EXISTS (SELECT 1 FROM pg_stat_replication WHERE sync_state IN ('sync','quorum'))
        """
        wait(lambda: self.query(writer, waiting), "COMMIT blocked on SyncRep")
        start = time.monotonic()
        time.sleep(0.5)
        require(self.query(writer, waiting) == "1", "Sync commit escaped during outage")
        return time.monotonic() - start


def postgres(lab, result):
    cluster = Cluster(lab)
    cluster.bootstrap()
    cluster.orders("source", 1, 100)
    cluster.backup()
    receipts = cluster.orders("source", 101, 103)
    backup = cluster.verify_backup(receipts)
    proof = cluster.fence("source", "standby", 1, receipts[-1]["lsn"])
    result["P01"] = {
        "postgres": cluster.query("source", "SHOW server_version"),
        "backup": backup,
        "sync": proof,
        "no_sync": None if lab.host_loss else cluster.cut_sync(),
    }
    write(lab.output / "p01.json", result["P01"])
    unknown = [] if lab.host_loss else [104]
    stopped = lab.crash("source")
    if not lab.host_loss:
        require(not cluster.pg("client", "cat", cluster.root + "/ack"), "Unexpected 104 acknowledgement")
        cluster.start("standby")
    standby = json.loads(
        cluster.query(
            "standby",
            """
        SELECT json_build_object('in_recovery', pg_is_in_recovery(), 'replay_lsn', pg_last_wal_replay_lsn(),
            'system_id', (pg_control_system()).system_identifier::text,
            'timeline', (pg_control_checkpoint()).timeline_id)
    """,
        )
    )
    require(
        standby["in_recovery"]
        and standby["system_id"] == proof["system_id"]
        and standby["timeline"] == 1
        and lsn(standby["replay_lsn"]) >= lsn(receipts[-1]["lsn"]),
        "Standby behind or not the expected cluster before promotion",
    )
    prior = cluster.rows("standby", client=True)
    write(lab.output / "before-promotion.json", prior)
    reconcile_orders(receipts, prior, confirmed=range(1, 104), unknown=unknown)
    cluster.pg("standby", "pg_ctl", "-D", cluster.db, "-w", "promote")
    cluster.query("standby", "CHECKPOINT")
    rows = cluster.rows("standby", client=True)
    write(lab.output / "recovered.json", rows)
    comparison = reconcile_orders(receipts, rows, confirmed=range(1, 104), unknown=unknown)
    # Start a real application transaction before its new synchronous peer exists.
    with ThreadPoolExecutor(max_workers=1) as client:
        pending = client.submit(cluster.orders, "standby", 105, 105)
        elapsed = cluster.blocked("standby", 105)
        require(not pending.done(), "Promoted writer returned before reprotection")
        cluster.follow("standby", "resync")
        receipts = pending.result(timeout=30)
    first = cluster.fence("standby", "resync", 2, receipts[-1]["lsn"])
    # A fresh standby can have replayed the flush fence while its hot-standby
    # snapshot still lists the in-flight xid. Preserve that first read verbatim.
    visibility = []
    started = time.monotonic()

    def visible():
        peer = cluster.rows("resync")
        if not visibility:
            write(lab.output / "resync-first-read.json", peer)
        found = any(row["id"] == 105 for row in peer)
        visibility.append({"after_fence_s": time.monotonic() - started, "visible": found})
        write(lab.output / "visibility.json", visibility)
        if not found:
            time.sleep(0.4)
        return peer if found else None

    peer = wait(visible, "first committed row visible on new replica", timeout=45)
    write(lab.output / "resync.json", peer)
    after = reconcile_orders(receipts, peer, confirmed=[*range(1, 104), 105], unknown=unknown)
    result["P02"] = {
        "old_writer": stopped,
        "before_promotion": standby,
        "takeover": comparison,
        "before_resync": {"order": 105, "wait_event": "SyncRep", "observed_wait_s": elapsed},
        "first_new_commit": first,
        "reader_visibility": {
            "first_read": visibility[0]["visible"],
            "observed_after_s": visibility[-1]["after_fence_s"],
        },
        "resync": after,
        "old_checkpoint": "PostgreSQL PITR at 100, no VM Point",
    }
