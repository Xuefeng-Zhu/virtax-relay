"""Operate one dedicated three-host Point installation. No cloud or power commands."""

import argparse
import json
import os
import signal
import threading
from pathlib import Path
from uuid import uuid4

from durable import Engine
from server import native
from server.activity_point import ActivityPoint
from server.control_ha import (
    CAPTURE,
    QUEUE,
    RESTORE,
    STEP,
    Placement,
    QuorumAdapter,
    Replica,
    submit,
)
from server.db import DB
from server.ha_writer import LocalWriter, writer
from server.pair_pool import require

TENANT = "atlas"
CONFIG = Path.home() / ".relay-ha"


def observe(database, adapter, workflow_id):
    """Read the ledger through any surviving router. Never advance the workflow."""
    engine = Engine(database, queue=QUEUE)
    run = engine.describe(TENANT, workflow_id)
    require(run["queue"] == QUEUE, "Wrong queue")
    parent = run["steps"][STEP]
    data = dict(
        workflow_id=workflow_id,
        status=run["status"],
        worker=parent["worker"],
        attempt=parent["attempt"],
        error=run["error"],
        deadline=parent["due_at"],
        history=engine.history(TENANT, workflow_id),
    )
    with database.connect() as db:
        data["primary"] = adapter.layout.controls.index(writer(db))
        data["control"] = adapter._verify_topology("inspect", {})
        data["workers"] = adapter.health()
        data["inventory"] = adapter.empty()
        point = run["steps"].get(CAPTURE, {}).get("output")
        if not point:
            return data
        data.update(source=point, run_id=point["run_id"])
        data["armed"] = bool(
            db.execute(
                """SELECT 1 FROM dw_inbox WHERE run_id=%s AND request_key='armed'
               AND payload=to_jsonb(%s::text)""",
                (workflow_id, point["point_id"]),
            ).fetchone()
        )
        data["operations"] = db.execute(
            "SELECT kind, status, created_at, finished_at FROM operations WHERE run_id=%s ORDER BY seq",
            (point["run_id"],),
        ).fetchall()
    if run["status"] == "succeeded":
        data.update(final=run["output"], restored=run["steps"].get(RESTORE, {}).get("output"))
    return data


def verify(adapter, data):
    """Read live placement, Point lineage and guest state from the control API."""
    from server.pair_pool import summary

    point = data["source"]
    guest = data.get("final", point)
    client = adapter.client
    vm = native._running(native._owned(client.machine.get(guest["machine_id"]), point["run_id"]))
    pt = native._ready(native._owned(client.point.get(point["point_id"]), point["run_id"]))
    require(
        pt.id == point["point_id"]
        and pt.of == point["machine_id"]
        and vm.id == guest["machine_id"]
        and vm.on == guest["worker_id"]
        and native._boot(vm) == guest["disk_id"]
        and (not data.get("restored") or vm.labels["relay-point"] == pt.id)
        and summary(adapter._guest(vm)) == guest["state"],
        "Unexpected live machine or Point",
    )
    return dict(
        verified=True, machine_id=vm.id, worker_id=vm.on, point_id=pt.id, disk_id=native._boot(vm)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-installation", required=True)
    sub = parser.add_subparsers(dest="operation", required=True)
    for mode in ("inspect", "init", "serve"):
        sub.add_parser(mode)
    start = sub.add_parser("start")
    start.add_argument("key")
    start.add_argument("--drill", action="store_true")
    for mode in ("status", "verify", "release"):
        sub.add_parser(mode).add_argument("workflow_id")
    args = parser.parse_args()
    config = json.loads((CONFIG / "layout.json").read_text())
    require(
        args.confirm_installation == config["installation"]
        and not any(
            os.getenv(k) for k in ("RELAY_ONE_SERVER_ID", "RELAY_DATABASE_URL", "RELAY_OPERATORS_FILE")
        ),
        "Expected a dedicated installation",
    )
    layout = Placement(tuple(config["controls"]), tuple(config["workers"]), config["origin"])
    index = config["local"]
    require(type(index) is int and index in range(3), "Invalid host")
    local = layout.controls[index]
    os.environ.update(
        RELAY_CLUSTER_ID=config["installation"],
        VIRTAX_API=local,
        VIRTAX_API_KEY=(CONFIG / "proof").read_text().strip(),
    )
    adapter = QuorumAdapter(layout)
    try:
        if args.operation == "inspect":
            info = adapter.inspect_pool()
            return dict(
                control=adapter._verify_topology("inspect", {}),
                local=index,
                health=adapter.health(),
                free=info["pool_bytes"],
                version=info["version"],
            )
        url = (CONFIG / "dsn").read_text().strip()
        if args.operation == "serve":
            stop = threading.Event()
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, lambda *_: stop.set())
            replica = Replica(LocalWriter(url, local), adapter, f"relay-{index}.{uuid4().hex}")
            replica.serve(stop)
            return dict(stopped=True)
        database = DB(url)
        engine = Engine(database, queue=QUEUE)
        if args.operation == "init":
            require(adapter._verify_topology("inspect", {}) == f"ctl-{layout.origin}", "Control changed")
            with database.connect() as db:
                require(writer(db) == layout.controls[layout.origin], "Initial writer changed")
            adapter.inspect_pool()
            ActivityPoint(database, adapter)
            engine.migrate()
            return dict(initialized=True)
        if args.operation == "start":
            return dict(workflow_id=submit(engine, TENANT, args.key, drill=args.drill))
        data = observe(database, adapter, args.workflow_id)
        if args.operation == "release":
            require(data["status"] == "succeeded", "Review unresolved outcomes before release")
            return dict(inventory=ActivityPoint(database, adapter).cleanup(data["source"]))
        if args.operation == "verify":
            data["live"] = verify(adapter, data)
        return data
    finally:
        adapter.close()


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(main(), default=str))
