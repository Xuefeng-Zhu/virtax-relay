"""Ephemeral one-run launcher for the local shop server.

Requires an explicit opt-in flag, a tty on stdin/stdout, and a clean
environment. Prints a single startup banner and a one-time approval
permit, then serves the application on 127.0.0.1.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

import uvicorn

from . import agents, app, local, receiver, shop_auto
from .order_broker import _verify_allowance
from .shop_gate import OneShot

_BANNER_URL = "http://127.0.0.1:{port}/?profile=atlas-owner#/projects"

_REJECTED_ENV = (
    "RELAY_DATABASE_URL",
    "RELAY_OPERATORS_FILE",
    "RELAY_PUBLIC_AGENT",
    "RELAY_PUBLIC_IMPORT",
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shop_launcher")
    parser.add_argument("--allow-one-shop-run", action="store_true", required=True)
    parser.add_argument("--port", type=int, default=18972)
    parser.add_argument("--confirm-vibe-pro", action="store_true")
    agents.add_arguments(parser)
    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if not 1024 <= args.port <= 65535:
        parser.error("--port must be between 1024 and 65535")

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("refusing to run without a tty on stdin and stdout")

    for name in _REJECTED_ENV:
        if name in os.environ:
            parser.error("refusing to run with %s set in the environment" % name)

    if not shop_auto.environment()["ready"]:
        parser.error("shop_auto environment is not ready")

    pair = agents.from_args(parser, args)
    if not pair.check():
        parser.error("agent pair check failed")

    if args.confirm_vibe_pro:
        _verify_allowance()

    permit = secrets.token_urlsafe(32)

    directory = Path(__file__).resolve().parents[1] / ".local" / "shop-auto"
    with local.postgres(directory) as url, receiver.running(directory / "receiver", url):
        application = app.application(
            url,
            fleet=True,
            ci_folder=directory / "receiver",
            cloud=True,
            fleet_slots=2,
            fleet_tenant_slots=1,
        )
        service = application.state.workstreams
        service.app_gate = OneShot(service, pair, permit)

        print(_BANNER_URL.format(port=args.port))
        print("One-time approval: %s" % permit)
        del permit

        uvicorn.run(
            application,
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            proxy_headers=False,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
