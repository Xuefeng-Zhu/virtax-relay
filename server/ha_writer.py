"""Run one durable queue on the host currently serving the writable database."""

import psycopg

from durable import Conflict, Engine
from durable.engine import TRANSIENT_ERRORS

from .db import DB


class Standby(psycopg.OperationalError):
    """No local writer. A new polling iteration will check again."""


def writer(db):
    row = db.execute(
        """SELECT host(inet_server_addr()) AS address, NOT pg_is_in_recovery()
           AND current_setting('transaction_read_only')='off' AS writable"""
    ).fetchone()
    if not row["writable"] or not row["address"]:
        raise Standby("No writable primary")
    return row["address"]


class LocalWriter(DB):
    """Fence new controller work behind both the Patroni proxy and local placement."""

    def __init__(self, url, local):
        super().__init__(url)
        self.local = local

    def connect(self):
        db = super().connect()
        try:
            if writer(db) != self.local:
                raise Standby("Writer is on another member")
            return db
        except BaseException:
            db.close()
            raise


class WriterReplica:
    """Elect via the local primary proxy. Database leases still fence every delivery."""

    def __init__(self, database, worker, queue, eligible, register, *, lease_seconds=15):
        self.database, self.worker = database, worker
        self.engine = Engine(database, queue=queue, lease_seconds=lease_seconds)
        self.eligible, self.register = eligible, register
        self.registry = None

    def tick(self):
        # Confirm local leadership before contacting the control API. The
        # database rechecks it for the claim and all subsequent transactions.
        with self.database.connect():
            pass
        if not self.eligible():
            return False
        if self.registry is None:
            self.registry = self.register()
        return self.engine.tick(self.worker, self.registry, skip_locked=True)

    def serve(self, stop):
        while not stop.is_set():
            try:
                if self.tick():
                    continue
            except (Conflict, *TRANSIENT_ERRORS):
                self.registry = None
            stop.wait(0.4)
