"""Poll a shared PostgreSQL queue using a trusted local activity registry."""

import argparse
import logging
import os
import signal
import socket
import threading
from importlib import import_module
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from .engine import TRANSIENT_ERRORS, Engine

__all__ = ["TRANSIENT_ERRORS", "worker_dsn"]


def worker_dsn(dsn):
    """Bound abandoned transactions and avoid dispatch on read-only replicas."""
    params = conninfo_to_dict(dsn)
    params.setdefault("connect_timeout", "5")
    params["target_session_attrs"] = "read-write"
    params["options"] = (
        params.get("options", "") + " -c idle_in_transaction_session_timeout=5000 -c lock_timeout=3000"
    ).strip()
    return make_conninfo(**params)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", required=True)
    parser.add_argument("--handlers", required=True, help="Python module exporting ACTIVITIES")
    parser.add_argument("--lease-seconds", type=int, default=30)
    args = parser.parse_args()
    dsn = os.environ.pop("DURABLE_DATABASE_URL", "").strip()
    if not dsn:
        parser.error("set DURABLE_DATABASE_URL for an initialized database")
    if args.queue == "relay.workstreams.v1":
        parser.error("Relay tasks require the dedicated Relay worker")
    # Only the operator supplies a module name. Workflow inputs select from the
    # registry, and cannot import or evaluate Python.
    registry = getattr(import_module(args.handlers), "ACTIVITIES", None)
    if not isinstance(registry, dict) or not all(
        isinstance(k, str) and k and callable(v) for k, v in registry.items()
    ):
        parser.error("ACTIVITIES must map activity names to callables")
    worker = f"{socket.gethostname()[:64]}.{uuid4().hex}"
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        engine = Engine(worker_dsn(dsn), queue=args.queue, lease_seconds=args.lease_seconds)
        logging.info("Polling %s as %s", engine.queue, worker)
        engine.serve(worker, registry, stop)
    except (psycopg.Error, ValueError) as exc:
        logging.error("Worker stopped (%s). Check the database and queue.", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
