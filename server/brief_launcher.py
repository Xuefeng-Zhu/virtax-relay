from . import virtax_lane
import argparse
import os
import re
import secrets
import sys
from pathlib import Path

import uvicorn

from . import agents, app, brief_gate, flow_api, local, receiver

LEDGER_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def _reject_relay_injection() -> None:
    for name in (
        "RELAY_OPERATORS_FILE",
        "RELAY_DATABASE_URL",
        "RELAY_GITHUB_ACCOUNT",
        "RELAY_PUBLIC_IMPORT",
        "RELAY_PUBLIC_AGENT",
    ):
        if name in os.environ:
            raise SystemExit(f"refusing to start: {name} is set")
    for name in os.environ:
        upper = name.upper()
        if (
            "CREDENTIAL" in upper
            or "TOKEN" in upper
            or "SECRET" in upper
            or "PASSWORD" in upper
            or "API_KEY" in upper
        ):
            raise SystemExit(f"refusing to start: credential-like env var {name} is set")
    if os.environ.get("DATABASE_URL") or os.environ.get("RELAY_DB") or os.environ.get("DB_URL"):
        raise SystemExit("refusing to start: relay-injected database env var is set")


def _ledger_directory(slug: str) -> Path:
    if not LEDGER_RE.fullmatch(slug):
        raise SystemExit("invalid --ledger slug: must match [a-z][a-z0-9_-]{0,31}")
    base = Path(__file__).resolve().parents[1] / ".local" / "brief"
    directory = base / slug
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise SystemExit(f"refusing to start: {directory} is a symlink or not a directory")
    if base.is_symlink():
        raise SystemExit(f"refusing to start: {base} is a symlink")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink():
        raise SystemExit(f"refusing to start: {directory} is a symlink")
    return directory


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="brief_launcher",
        description="Loopback private interactive terminal main for a brief service.",
    )
    parser.add_argument(
        "--port", type=int, default=18976, help="loopback port (1024..65535, default 18976)"
    )
    parser.add_argument(
        "--allow-one-run",
        action="store_true",
        required=True,
        help="acknowledge the one unattended run cap",
    )
    parser.add_argument("--confirm-vibe-pro", action="store_true", help="confirm a Vibe Pro entitlement")
    parser.add_argument(
        "--ledger",
        required=True,
        help="lowercase slug [a-z][a-z0-9_-]{0,31} for the local private directory",
    )
    parser.add_argument("--local-development", action="store_true", default=False, help="opt in to local development mode")
    agents.add_arguments(parser)
    return parser


def main(*, task_lane=None, github_app=None) -> None:
    parser = build_parser()
    args = parser.parse_args()


    if task_lane is not None and args.local_development:
        raise SystemExit("task_lane cannot be combined with local development mode")
    if github_app is not None and task_lane is None:
        raise SystemExit(
            "a real GitHub App requires a native task lane; "
            "refusing to run simulated or local"
        )

    if not (1024 <= args.port <= 65535):
        parser.error("--port must be within 1024..65535")
    if not (args.confirm_vibe_pro or getattr(args, "agent_config", None)):
        parser.error("one of --confirm-vibe-pro or --agent-config is required")

    pair = agents.from_args(parser, args)
    if not pair.check():
        raise SystemExit("agent pair check failed")

    directory = _ledger_directory(args.ledger)

    _reject_relay_injection()
    operators = directory / "operators"
    if operators.exists():
        raise SystemExit(f"refusing to start: operators file present at {operators}")

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("refusing to start: stdin and stdout must be a tty")

    if args.local_development and not flow_api.environment().get("ready"):
        raise SystemExit("refusing to start: flow_api environment is not ready")
    if args.confirm_vibe_pro:
        from .order_broker import _verify_allowance

        _verify_allowance()

    with local.postgres(directory) as url, receiver.running(directory / "receiver", url):
        application = app.application(
            url,
            fleet=True,
            cloud=True,
            ci_folder=directory / "receiver",
            fleet_slots=2,
            fleet_tenant_slots=1,
        )
        service = application.state.workstreams
        service.local_development = args.local_development

        if task_lane is not None:
            virtax_lane.configure(service, task_lane)

        if github_app is not None:
            from .factory_routes import configure_app

            configure_app(service, "atlas", github_app)

        permit = secrets.token_urlsafe(32)
        service.app_gate = brief_gate.Gate(service, pair, permit)
        print(f"Serving on http://127.0.0.1:{args.port} (loopback only, private ledger {args.ledger!r})")
        print(
            "WARNING: only independently reviewed public MIT code may be used; "
            "no auto-execution; one plan plus one unattended run cap applies."
        )
        print("One-time approval: " + permit, flush=True)
        del permit
        uvicorn.run(
            application,
            host="127.0.0.1",
            port=args.port,
            proxy_headers=False,
            access_log=False,
        )


if __name__ == "__main__":
    main()
