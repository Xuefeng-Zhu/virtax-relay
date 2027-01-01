import argparse
import os
from contextlib import nullcontext
from pathlib import Path

import uvicorn

from .app import application
from .local import ROOT, postgres


def main():
    parser = argparse.ArgumentParser(prog="./demo")
    parser.add_argument("--port", type=int, default=8741)
    parser.add_argument("--hub", action="store_true", help="Run the dedicated Software Hub control plane")
    parser.add_argument("--attach-cloud-ledger", action="store_true",
                        help="Add Hub tables to an explicitly selected existing Cloud database")
    parser.add_argument(
        "--native", action="store_true", help="Use an explicitly configured Virtax cluster"
    )
    parser.add_argument("--empty", action="store_true", help="Skip the initial emulator example")
    parser.add_argument("--ci", action="store_true", help="Run a separate synthetic HTTP CI receiver")
    parser.add_argument(
        "--fleet", action="store_true", help="Queue bounded local tasks with synthetic CI"
    )
    parser.add_argument(
        "--cloud",
        action="store_true",
        help="Local two-workspace BYOC simulator with explicit compute consent",
    )
    parser.add_argument(
        "--task-controller",
        action="store_true",
        help="Use --cloud with a dedicated shared ledger and separate task workers",
    )
    args = parser.parse_args()
    if args.attach_cloud_ledger and (not args.hub or not os.environ.get("RELAY_DATABASE_URL")):
        parser.error("--attach-cloud-ledger requires --hub and RELAY_DATABASE_URL")
    if args.hub:
        if any((args.cloud, args.fleet, args.native, args.empty, args.ci, args.task_controller)):
            parser.error("--hub is a separate mode")
        from .hub.manage import connect

        with connect() as url:
            app = application(url, "hub", hub_attached=args.attach_cloud_ledger)
            uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)
        return
    shared = os.environ.pop("RELAY_CONTROLLER_DSN", "").strip()
    if args.task_controller and (
        not args.cloud or not shared or os.environ.get("RELAY_OPERATORS_FILE") is not None
    ):
        parser.error("--task-controller requires --cloud, RELAY_CONTROLLER_DSN and sample profiles")
    if args.cloud:
        if args.fleet:
            parser.error("--cloud includes Fleet and uses its own ledger")
        args.fleet = True
    if args.fleet and (args.ci or args.native or args.empty):
        parser.error("--fleet is a standalone local emulator mode")
    if args.fleet:
        args.ci = True
    provider = "virtax" if args.native else "emulator"
    adapter = None
    if args.native:
        from .runner import NativeRunner

        try:
            adapter = NativeRunner()
        except ValueError as error:
            parser.error(str(error))
    external = os.environ.get("RELAY_DATABASE_URL")
    if args.ci and (external or args.native):
        parser.error("--ci uses a dedicated local emulator ledger only")
    managed = os.environ.get("RELAY_CI_TEST_DIR")
    if managed and (not external or args.native or args.ci):
        parser.error("Invalid test receiver configuration")
    home = ROOT / ".local" / ("fleet" if args.fleet else "ci" if args.ci else provider)
    if args.fleet and os.environ.get("RELAY_OPERATORS_FILE") is not None:
        home = ROOT / ".local" / "fleet-scoped"
    if args.cloud:
        home = (
            ROOT
            / ".local"
            / ("cloud-scoped" if os.environ.get("RELAY_OPERATORS_FILE") is not None else "cloud")
        )
    if args.task_controller:
        from durable.worker import worker_dsn

        # Keep the opt-in task cluster separate from the local demo and
        # native provider modes. The HTTP listener remains loopback only.
        home = ROOT / ".local" / "task-controller"
        external = worker_dsn(shared)
    cluster = nullcontext(external) if external else postgres(home)
    with cluster as url:
        folder = Path(managed) if managed else None
        service = nullcontext()
        if args.task_controller:
            # No synthetic CI deliveries are dispatched by a task controller.
            # A local receiver would hold a machine-specific lock across restarts.
            folder = home / "tasks"
        elif args.ci:
            from .receiver import running

            folder = home / "receiver"
            service = running(folder, url)
        with service:
            app = application(
                url,
                provider,
                preload=not (args.empty or args.fleet),
                fleet=args.fleet,
                cloud=args.cloud,
                adapter=adapter,
                ci_folder=folder,
                background=not args.task_controller,
            )
            uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
