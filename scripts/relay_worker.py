"""Run one trusted, headless Relay task worker against a shared PostgreSQL ledger.

Set RELAY_WORKER_DSN on each host. Start with python -m scripts.relay_worker.
Peers may share a slot. Only the controller initializes the ledger and sets
capacity. This worker runs approved local assessments and has no HTTP listener.
"""

import argparse
import logging
import os
import signal
import threading

import psycopg

from durable import Conflict
from durable.worker import TRANSIENT_ERRORS, worker_dsn
from server.db import DB
from server.fleet import Fleet
from server.workstreams import Service


def scheduler(dsn, slot=1):
    # Bound abandoned transactions, including a worker cut off mid-claim.
    database = DB(worker_dsn(dsn))
    service = Service(database)
    with database.connect() as db:
        limits = service.workflow.limits(db)
    if not 1 <= slot <= limits["slots"]:
        raise ValueError("Slot outside controller capacity")
    return Fleet(None, **limits, cloud=True, replay=service)


def serve(dsn, slot, stop):
    fleet = None
    while not stop.is_set():
        try:
            if fleet is None:
                fleet = scheduler(dsn, slot)
                logging.info("Ready %s.%s", fleet.workstreams.workflow.worker, slot)
            if fleet.tick(slot):
                continue
        except Conflict:
            # A peer owns the lease. Leave its placement and result alone.
            pass
        except TRANSIENT_ERRORS as exc:
            # Only PostgreSQL deadlines authorize redelivery on reconnect.
            logging.warning("PostgreSQL interrupted (%s), retrying", type(exc).__name__)
            stop.wait(1)
            continue
        stop.wait(0.2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slot", type=int, choices=range(1, 9), default=1)
    args = parser.parse_args()
    dsn = os.environ.pop("RELAY_WORKER_DSN", "").strip()
    if not dsn:
        parser.error("Set RELAY_WORKER_DSN for a migrated Relay ledger")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        serve(dsn, args.slot, stop)
    except (psycopg.Error, ValueError, RuntimeError) as exc:
        # Connection error strings can include private routing or DSN details.
        logging.error("Worker stopped (%s). Check the ledger, DSN and slot.", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
