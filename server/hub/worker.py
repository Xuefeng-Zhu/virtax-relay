"""Dispatch registered, operator-configured capabilities only. No shell or browser-supplied driver."""

from durable.engine import UnknownOutcome

from .jobs import Runner


class Worker:
    def __init__(self, database, worker_id, drivers):
        self.runner = Runner(database)
        self.worker_id = worker_id
        self.drivers = dict(drivers)

    def tick(self, oid=None):
        if not self.drivers:
            return None
        lease = self.runner.claim(self.worker_id, self.drivers, oid)
        if not lease:
            return None
        op = self.runner.guard(lease)
        try:
            receipt = self.runner.execute(lease, self.drivers[op["kind"]])
            if op["kind"] == "capture" and "skipped" in receipt:
                return {"id": op["id"], "status": "skipped", "reason": receipt["skipped"]}
            if op["kind"] in ("base", "base_init") and receipt.get("unbuilt"):
                return {"id": op["id"], "status": "failed", "reason": "Base compilation failed"}
            return {"id": op["id"], "status": "completed", "receipt": receipt}
        except UnknownOutcome:
            return {"id": op["id"], "status": "held"}

    def reconcile(self, pid, oid):
        with self.runner.database.connect() as db:
            result = db.execute(
                "SELECT kind,status FROM hub_operation WHERE id=%s AND project_id=%s", (oid, pid)
            ).fetchone()
        if not result or result["kind"] not in self.drivers:
            return None
        if result["status"] == "running":
            self.runner.recover_expired(pid, oid)
        driver = self.drivers[result["kind"]]
        if not hasattr(driver, "lookup"):
            return None
        return self.runner.reconcile(pid, oid, driver)
