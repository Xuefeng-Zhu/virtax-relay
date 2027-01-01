"""Two-host, one-Activity failure drill on an authorized empty Virtax pair.

Only A has a Virtax client. B holds the first lease, requests preparation from
A, commits the shared receipt and heartbeats until abrupt host loss. The
external supervisor reads report.json. It cannot command a retry or restore.
"""

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from durable import Conflict, Engine, Lease, PointActivity
from durable.engine import Activity

TENANT = "atlas"
QUEUE = "relay.point-trial.v1"
NAME = "duration.virtax.v1"
STEP = "compute"
CAPTURE = STEP + "/@virtax-point"
RESTORE = STEP + "/@virtax-restore"
LEASE_SECONDS = 15
SOURCE_DSN = "host=/tmp/relaypg port=5432 dbname=postgres user=relay connect_timeout=5"


def wait_for(predicate, seconds, interval=0.25):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError("Trial stage timed out")


def unexpected(*args):
    raise RuntimeError("Unexpected delivery or placement")


def notify(ctx, key, value):
    lease = ctx.lease
    with ctx.engine._tx() as db:
        ctx.engine.fence(db, lease)
        ctx.engine.signal(lease.tenant, lease.run_id, key, key, value, db=db)


def source(url=SOURCE_DSN, seconds=LEASE_SECONDS):
    engine = Engine(url, queue=QUEUE, lease_seconds=seconds)

    def request(ctx):
        def received():
            with engine._tx() as db:
                row = db.execute(
                    "SELECT payload FROM dw_inbox WHERE run_id=%s AND request_key='prepared'",
                    (ctx.lease.run_id,),
                ).fetchone()
                return row and row["payload"]

        return wait_for(received, 160)

    def park(ctx, inputs, point, guest):
        if ctx.attempt != 1 or guest != point or guest["worker_id"] != "worker-1":
            unexpected()
        notify(ctx, "parked", point["point_id"])
        time.sleep(180)
        raise TimeoutError("No failure injected")

    if not engine.tick("worker-1", {NAME: PointActivity(request, unexpected, park)}):
        unexpected()
    raise RuntimeError("The source unexpectedly finished")


def run_trial(database, native, publish, seconds=LEASE_SECONDS):
    """The controller brokers capture under B's lease, then polls as standby."""
    from server.pair_pool import SOURCE, TARGET, require

    engine = Engine(database, queue=QUEUE, lease_seconds=seconds)
    engine.migrate()
    step = dict(kind="activity", name=NAME, backoff=0, checkpoint="virtax-point")
    rid = engine.start(TENANT, "one-trial", {"steps": {STEP: step}})
    report = dict(workflow_id=rid, lease_seconds=seconds)
    publish("ready", report)

    def requested():
        # The isolated controller may authorize native commands under the
        # primary's existing lease, but never renews or completes that lease.
        with database.connect() as db:
            row = db.execute(
                """SELECT s.run_id, s.path, s.name, s.input, s.worker, s.attempt, s.token
                   FROM dw_steps s JOIN dw_steps c ON s.run_id=c.run_id
                   WHERE s.run_id=%s AND s.path=%s AND s.status='running'
                   AND s.worker=%s AND s.attempt=1 AND c.path=%s AND c.status='waiting'
                   AND c.worker=s.worker AND c.attempt=s.attempt""",
                (rid, STEP, SOURCE, CAPTURE),
            ).fetchone()
        return row and Lease(tenant=TENANT, **row)

    original = wait_for(requested, 90)
    broker = Activity(engine, original)
    point = native.prepare(broker)
    notify(broker, "prepared", point)

    def committed():
        with database.connect() as db, db.transaction():
            engine.fence(db, original)
            row = db.execute(
                """SELECT s.output, i.payload FROM dw_steps s JOIN dw_inbox i ON s.run_id=i.run_id
                   WHERE s.run_id=%s AND s.path=%s AND s.status='succeeded' AND s.worker=%s
                   AND i.request_key='parked'""",
                (rid, CAPTURE, SOURCE),
            ).fetchone()
            return row and row["output"] == point and row["payload"] == point["point_id"]

    wait_for(committed, 40)
    healthy = {SOURCE: "alive", TARGET: "alive"}
    lost = {SOURCE: "dead", TARGET: "alive"}
    health = native.adapter.health
    require(health() == healthy, "Source changed before interruption")
    report.update(
        run_id=point["run_id"],
        source=point,
        selected_point=dict(point, of=point["machine_id"]),
        nodes=healthy,
        worker=SOURCE,
    )

    standby = {NAME: native.handler()}
    require(not engine.tick(TARGET, standby), "Primary lease ended too early")
    publish("armed", report)
    wait_for(lambda: engine.tick(TARGET, standby), 180)
    run = engine.describe(TENANT, rid)
    history = engine.history(TENANT, rid)
    report.update(status=run["status"], history=history)
    claims = [(e["detail"]["worker"], e["detail"]["attempt"]) for e in history if e["kind"] == "claimed"]
    require(claims == [(SOURCE, 1), (TARGET, 2)], "Unexpected claims")
    require(run["status"] == "succeeded", "Recovery did not complete")
    require([e["path"] for e in history if e["kind"] == "reused"] == [CAPTURE], "Point not reused")
    require(
        [e["path"] for e in history if e["kind"] == "checkpoint"] == [CAPTURE, RESTORE],
        "Unexpected checkpoint sequence",
    )
    for stale_write in (lambda: engine.heartbeat(original), lambda: engine.complete(original, {})):
        try:
            stale_write()
        except Conflict:
            continue
        unexpected()
    with database.connect() as db:
        ops = db.execute(
            "SELECT kind,status,created_at,finished_at FROM operations WHERE run_id=%s ORDER BY seq",
            (point["run_id"],),
        ).fetchall()
    require(
        [op["kind"] for op in ops] == ["start", "policy", "mutate", "checkpoint", "restore", "mutate"]
        and all(op["status"] == "succeeded" for op in ops),
        "Unexpected native operations",
    )
    require(health() == lost, "Source returned before completion")
    report.update(
        operations=ops,
        stale_writes_rejected=2,
        nodes=lost,
        worker=TARGET,
        restored=run["steps"][RESTORE]["output"],
        final=run["steps"][STEP]["output"],
    )
    publish("complete", report)
    wait_for(lambda: health() == healthy, 210, 1)
    report.update(inventory=native.cleanup(point), nodes=healthy)
    publish("released", report)


def control(installation):
    from psycopg.conninfo import conninfo_to_dict

    from scripts.compute_check import host
    from server.activity_point import ActivityPoint
    from server.db import DB
    from server.local import postgres
    from server.pair_pool import PairAdapter

    if (
        not installation
        or installation != os.environ.get("RELAY_CLUSTER_ID")
        or any(
            os.environ.get(k)
            for k in ("RELAY_ONE_SERVER_ID", "RELAY_DATABASE_URL", "RELAY_OPERATORS_FILE")
        )
        or not all(c["ok"] is True for c in host())
    ):
        raise RuntimeError("Requires an authorized dedicated cluster")
    folder = Path(".local/point-failover")
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)

    def publish(stage, data):
        payload = dict(data, stage=stage, at=datetime.now(timezone.utc).isoformat())
        temp = folder / "report.next"
        temp.write_text(json.dumps(payload, default=str, indent=2))
        temp.replace(folder / "report.json")

    with postgres(folder) as url:
        database = DB(url)
        adapter = PairAdapter()
        sock = folder / "db.sock"
        try:
            sock.symlink_to(Path(conninfo_to_dict(url)["host"]) / ".s.PGSQL.5432")
            run_trial(database, ActivityPoint(database, adapter), publish)
        except Exception as exc:
            publish("blocked", {"reason": type(exc).__name__})
            raise
        finally:
            sock.unlink(missing_ok=True)
            adapter.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--confirm-installation")
    mode.add_argument("--source", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if args.source:
        source()
    else:
        control(args.confirm_installation)
