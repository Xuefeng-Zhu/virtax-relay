"""Collect a single trusted diagnostics feed for an existing project.

Run gateway and backup in separate processes. The collector never dispatches
a job, starts a VM or changes a deployment.
"""

import argparse
import json
import os
import signal
import sys
from pathlib import Path
from threading import Event

from ..db import DB
from .catalog import environment, service
from .identity import grant, require
from .telemetry import collect_once


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--project", required=True)
    cli.add_argument("--actor", required=True)
    cli.add_argument("--environment", required=True)
    cli.add_argument("--generation", type=int, required=True)
    cli.add_argument("--once", action="store_true")
    feeds = cli.add_subparsers(dest="feed", required=True)
    gateway = feeds.add_parser("gateway", help="Private Docker gateway on this worker")
    gateway.add_argument("--name", required=True)
    backup = feeds.add_parser("backup", help="Operator-verified PostgreSQL archive on this host")
    backup.add_argument("--root", type=Path, required=True)
    backup.add_argument("--pg-bin", type=Path, required=True)
    backup.add_argument("--revision", required=True)
    backup.add_argument("--service", required=True)
    backup.add_argument("--system-id", required=True)
    backup.add_argument("--timeline", type=int, required=True)
    backup.add_argument("--segment-bytes", type=int, required=True)
    return cli


def provider(database, args):
    with database.connect() as db, db.transaction():
        grant(db, args.actor, args.project, "owner")
        env = environment(db, args.project)
        require(
            env["id"] == args.environment
            and env["generation"] == args.generation
            and env["revision_id"],
            409,
            "writer",
            "Writer changed",
        )
        if args.feed == "backup":
            require(
                env["revision_id"] == args.revision
                and service(db, args.project, args.service)["kind"] == "postgres"
            )
    if args.feed == "gateway":
        from scripts.hub_host_docker import GatewayReader

        from .gateway_evidence import GatewayEvidence

        target = GatewayReader((args.project, args.environment, args.generation), args.name)
        return GatewayEvidence(database, target)

    from .backup_evidence import BackupEvidence

    require(args.root.is_absolute() and args.pg_bin.is_absolute())
    return BackupEvidence(
        root=args.root,
        pg_bin=args.pg_bin,
        project_id=args.project,
        environment_id=args.environment,
        generation=args.generation,
        revision_id=args.revision,
        service_id=args.service,
        system_id=args.system_id,
        timeline=args.timeline,
        segment_bytes=args.segment_bytes,
    )


def run(database, args, stop):
    source = provider(database, args)
    # Never run a second verification against the same archive while one is in progress.
    delay = 1 if args.feed == "gateway" else 15
    previous = None
    while not stop.is_set():
        try:
            count = collect_once(database, args.actor, args.project, source.evidence)
            state = "observed" if count else "idle"
        except Exception:
            state, count = "unavailable", 0
        # Provider messages may contain paths or authentication material. Only
        # log state transitions. A duplicate batch does not mean new events.
        if state != previous:
            print(json.dumps(dict(feed=args.feed, state=state, batch_size=count)), flush=True)
            previous = state
        if args.once:
            return int(state == "unavailable")
        stop.wait(delay)
    return 0


def main():
    cli = parser()
    args = cli.parse_args()
    url = os.getenv("RELAY_DATABASE_URL", "").strip()
    if not url:
        cli.error("Set RELAY_DATABASE_URL for the existing Hub ledger")
    stop = Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    try:
        return run(DB(url), args, stop)
    except Exception:
        print("Could not start the scoped diagnostics collector", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
