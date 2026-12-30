"""Two-worker BYOC trial. Operator-managed private Unix socket on surviving A."""

import argparse
import os
import re
import socket
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from scripts.compute_check import host
from server.controller import Conflict
from server.db import DB
from server.local import postgres
from server.pair_pool import NODES, PairAdapter, Trial


def application(trial):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @app.middleware("http")
    async def gate(request: Request, next_handler):
        h = request.headers
        if (
            h.getlist("host") != ["127.0.0.1"]
            or h.getlist("x-relay-profile") != ["atlas-owner"]
            or "cookie" in h
            or "authorization" in h
            or request.url.query
        ):
            return JSONResponse({"detail": "Outside trial"}, 403)
        return await next_handler(request)

    @app.get("/api/state")
    def status():
        return trial.read()

    @app.post("/api/{name}", status_code=202)
    def action(name: str, body: dict, request: Request):
        commands = {"link": {"nodes": NODES}, "run": {"task": "duration"}, "release": {}}
        if name not in commands or body != commands[name]:
            raise HTTPException(422, "Unsupported command")
        keys = request.headers.getlist("idempotency-key")
        if len(keys) != 1 or not re.fullmatch("[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", keys[0]):
            raise HTTPException(400, "Intent key required")
        try:
            return trial.command(name, keys[0])
        except Conflict:
            raise HTTPException(409, "Check current enrollment and job state") from None

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-installation", required=True)
    args = parser.parse_args()
    if (
        not args.confirm_installation
        or args.confirm_installation != os.environ.get("RELAY_CLUSTER_ID")
        or any(
            os.environ.get(k)
            for k in ("RELAY_ONE_SERVER_ID", "RELAY_DATABASE_URL", "RELAY_OPERATORS_FILE")
        )
        or not all(c["ok"] is True for c in host())
    ):
        parser.error("Requires an authorized dedicated cluster")
    os.umask(0o077)
    folder = Path(".local/pair")
    folder.mkdir(parents=True, mode=0o700, exist_ok=False)
    address = folder / "fleet.sock"
    with postgres(folder) as url, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        adapter = PairAdapter()
        try:
            trial = Trial(DB(url), adapter, folder)
            sock.bind(str(address))
            os.chmod(address, 0o600)
            sock.listen(16)
            uvicorn.Server(
                uvicorn.Config(
                    application(trial),
                    access_log=False,
                    proxy_headers=False,
                    ws="none",
                    log_level="warning",
                )
            ).run(sockets=[sock])
        finally:
            adapter.close()
            address.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
