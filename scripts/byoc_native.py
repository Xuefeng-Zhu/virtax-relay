"""Two local controller invocations for an explicitly provisioned disposable server."""

import argparse
import json
import os
import time
import uuid
from pathlib import Path

from scripts.compute_check import host
from scripts.resident_native import deadline
from server import compute
from server.access import Access
from server.controller import Conflict, Worker
from server.db import DB, snapshot
from server.fleet import Fleet
from server.jobs import Action
from server.local import postgres
from server.native import NativeProvider
from server.native_pool import NativePool
from server.workload import same_state

OWNER = Access("atlas", "owner", True)
OPERATOR = Access("atlas", "operator", True)
JOB = compute.CloudManifest(
    title="Timer repair",
    task="duration",
    model="fixture",
    budget=1,
    deadline_seconds=600,
    pool_id="linux",
    pool_generation=1,
)


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def inventory(client):
    return dict(
        machines=len(client.machine.list()),
        points=len(client.point.list()),
        writable=len(client.disk.list(frozen=False)),
        frozen=len(client.disk.list(frozen=True)),
    )


class Trial:
    def __init__(self, database, link):
        self.db, self.link = database, link
        database.migrate()
        database.bind_native(link.adapter.endpoint)
        self.fleet = Fleet(Worker(database, "virtax", link), 1, 1, cloud=True, native_pool=link)
        self.fleet.migrate()
        self.rid = link.run_id
        self.pid = os.getpid()
        self.process = uuid.uuid4().hex

    def read(self):
        with self.db.connect() as db:
            run = db.execute("SELECT * FROM runs WHERE id=%s", (self.rid,)).fetchone()
            return snapshot(db, run)

    def history(self):
        with self.db.connect() as db:
            return db.execute(
                "SELECT * FROM fleet_events WHERE run_id=%s ORDER BY seq", (self.rid,)
            ).fetchall()

    def state(self):
        with self.db.connect() as db:
            return self.fleet.listing(db, OPERATOR, self.rid)

    def pool(self):
        with self.db.connect() as db:
            (row,) = compute.pool_rows(db, OWNER.tenant)
            return row

    def change(self, action, generation):
        return self.link.configure(self.db, OWNER, f"native-{generation}-{action}", action, generation)

    def action(self, action, **kw):
        self.fleet.post(OPERATOR, "trial-" + action, Action(action=action, **kw), self.rid)

    def until(self, test):
        for _ in range(300):
            if test():
                return
            if self.state()["status"] in ("blocked", "expired"):
                raise RuntimeError("blocked")
            if not self.fleet.tick():
                time.sleep(0.25)
        raise RuntimeError("dispatch_timeout")

    def evidence(self):
        return dict(
            process=self.process,
            pid=self.pid,
            run=self.read(),
            pool=self.pool(),
            catalog=self.link.observed,
            events=self.history(),
            inventory=inventory(self.link.adapter.client),
            monotonic_ns=time.monotonic_ns(),
        )

    def start(self):
        require(not self.rid and not any(inventory(self.link.adapter.client).values()), "not_empty")
        linked = self.change("link", 0)
        require(linked["status"] == "ready" and linked["nodes"][0]["id"] == self.link.node, "link")
        self.rid = self.fleet.post(OPERATOR, "timer-job", JOB)["id"]
        self.until(lambda: bool(self.read()["branches"]))
        self.link.refresh(self.db)
        result = self.evidence()
        require(result["inventory"]["machines"] == 1 and not result["run"]["checkpoints"], "first_turn")
        return result

    def finish(self):
        require(self.rid and len(self.read()["branches"]) == 1, "expected_original")
        pool = self.pool()
        # No fabricated last_seen or time travel. Wait out the real 45 second deadline.
        with self.db.connect() as db:
            gap = db.execute(
                "SELECT extract(epoch FROM clock_timestamp()-%s)::float AS gap", (pool["last_seen"],)
            ).fetchone()["gap"]
        require(pool["status"] == "stale" and gap >= 45, "not_stale")

        def turns():
            return sum(r["kind"] == "dispatch" for r in self.history())

        loss = dict(operations_before=turns(), gap_s=gap, stale=True)
        require(not self.fleet.tick() and self.pool()["status"] == "stale", "revived")
        self.change("disconnect", 1)
        require(not self.fleet.tick() and self.pool()["status"] == "disconnected", "still_connected")
        try:
            self.action("pause")
        except Conflict:
            pass
        else:
            raise RuntimeError("offline_admitted")
        loss.update(disconnected=True, denied=True, operations_after=turns())
        require(loss["operations_before"] == loss["operations_after"], "offline_dispatch")
        (main,) = self.read()["branches"]
        (resource,) = self.read()["resources"]
        require(resource["id"] == main["machine_id"] and resource["disk_id"], "missing_machine")
        # A fresh client must see the recorded machine and its original ownership
        # before re-enabling dispatch. Identity alone cannot resume a stale grant.
        args = dict(
            run_id=self.rid,
            machine_id=resource["id"],
            disk_id=resource["disk_id"],
            owner_op_id=resource["operation_id"],
        )
        self.link.adapter._machine(args)
        reconnect = self.change("reconnect", 2)
        require(self.fleet.post(OPERATOR, "timer-job", JOB)["id"] == self.rid, "retry")
        witness = self.link.adapter.apply("inspect", "read-" + self.process, args, recover=False)
        witness["machine_id"] = main["machine_id"]
        require(
            witness["worker_id"] == self.link.node and same_state(witness["state"], main["state"]),
            "lost_guest",
        )
        self.action("pause")
        self.until(lambda: self.state()["status"] == "paused")
        paused = self.read()
        require(not self.fleet.tick() and paused["branches"][0]["phase"] == "hibernated", "not_paused")
        self.action("resume")
        self.until(lambda: self.state()["status"] == "review")
        reviewed = self.read()
        (best,) = (b for b in reviewed["branches"] if b["name"] == "candidate-b")
        self.action(
            "select",
            branch_id=best["id"],
            generation=best["generation"],
            artifact_sha256=best["state"]["sha256"],
        )
        self.until(lambda: self.state()["status"] == "review" and self.read()["selected"] is not None)
        selected = self.read()
        self.action("cancel")
        self.until(lambda: self.state()["status"] == "cancelled")
        self.change("disconnect", 3)
        self.change("unlink", 4)
        for _ in range(40):
            if not any(inventory(self.link.adapter.client).values()):
                break
            time.sleep(0.5)
        result = self.evidence()
        require(not any(result["inventory"].values()), "unreleased")
        result.update(
            loss=loss,
            witness=witness,
            reconnect=reconnect,
            paused=paused,
            reviewed=reviewed,
            selected=selected,
        )
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["start", "finish"])
    parser.add_argument("--confirm-installation", required=True)
    parser.add_argument("--worker", required=True, choices=["worker-0"])
    a = parser.parse_args()
    if (
        not a.confirm_installation
        or a.confirm_installation != os.environ.get("RELAY_ONE_SERVER_ID")
        or os.getenv("RELAY_DATABASE_URL")
        or not all(c["ok"] for c in host())
    ):
        parser.error("Requires confirmed dedicated one-server installation and local ledger")
    os.umask(0o077)
    folder = Path(".local/byoc-trial")
    if (folder / "pg").exists() != (a.stage == "finish"):
        parser.error("Use a fresh trial for start or its own existing ledger for finish")
    trial = None
    try:
        with deadline(300), postgres(folder) as url:
            link = NativePool(NativeProvider(), a.worker, a.confirm_installation)
            try:
                trial = Trial(DB(url), link)
                report = trial.start() if a.stage == "start" else trial.finish()
            finally:
                link.close()
        print(json.dumps(report, default=str))
    except Exception as exc:
        import traceback

        frames = traceback.extract_tb(exc.__traceback__)
        print(
            json.dumps(
                dict(
                    status="blocked",
                    error=type(exc).__name__,
                    trace=[(Path(f.filename).name, f.name, f.lineno) for f in frames[-6:]],
                )
            )
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
