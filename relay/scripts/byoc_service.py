"""Dedicated disposable host only. Listen on a private Unix socket, never TCP."""

import argparse
import os
import socket
from pathlib import Path

import uvicorn

from scripts.compute_check import host
from server.db import DB
from server.local import postgres
from server.native import NativeProvider
from server.web_pool import BrowserPool, WebTrial, application


def serve(link, folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    address = folder / "fleet.sock"
    with postgres(folder) as url, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        try:
            trial = WebTrial(DB(url), link, folder)
            sock.bind(str(address))
            os.chmod(address, 0o600)
            sock.listen(16)
            server = uvicorn.Server(
                uvicorn.Config(
                    application(trial),
                    proxy_headers=False,
                    access_log=False,
                    log_level="warning",
                    ws="none",
                )
            )
            server.run(sockets=[sock])
        finally:
            link.close()
            address.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-installation", required=True)
    parser.add_argument("--worker", choices=["worker-0"], required=True)
    args = parser.parse_args()
    if (
        not args.confirm_installation
        or args.confirm_installation != os.getenv("RELAY_ONE_SERVER_ID")
        or any(os.getenv(v) for v in ("RELAY_DATABASE_URL", "RELAY_CLUSTER_ID", "RELAY_OPERATORS_FILE"))
        or not all(c["ok"] is True for c in host())
    ):
        parser.error("Requires an explicitly confirmed local test installation")
    os.umask(0o077)
    serve(
        BrowserPool(NativeProvider(), args.worker, args.confirm_installation), Path(".local/web-trial")
    )


if __name__ == "__main__":
    main()
