"""Freeze the legacy entry points against disposable loopback ledgers.

npm --prefix web run build
.venv-sqlite/bin/python -m scripts.hub_ui_baseline [--compare output/hub-w1-u00-...]
"""

import argparse
import hashlib
import json
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "scripts/browser-hub-baseline.cjs"


@contextmanager
def loopback(make_app, *, certificate=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(
            make_app(port),
            proxy_headers=False,
            access_log=False,
            log_level="warning",
            ssl_certfile=certificate[0] if certificate else None,
            ssl_keyfile=certificate[1] if certificate else None,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Loopback controller did not start")
                time.sleep(0.02)
            yield f"{'https' if certificate else 'http'}://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=15)
            if thread.is_alive():
                raise RuntimeError("Loopback controller did not stop")


def read_only(application, *, native=False):
    # Never forward a connector request to an operator's Unix socket. Only
    # the actual entry HTML and static files pass through for the native UI.
    async def guarded(scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            if scope["method"] != "GET" or (
                native
                and path not in ("/connect/single/", "/symbol.svg")
                and not path.startswith("/assets/")
            ):
                return await Response(status_code=403)(scope, receive, send)
        return await application(scope, receive, send)

    return guarded


def run(folder, out, compare):
    import psycopg
    from psycopg.conninfo import make_conninfo

    from scripts import fleet_links
    from server import app, live_factory, local, receiver

    def no_generation(*args, **kwargs):
        raise RuntimeError("Generation is disabled for this baseline")

    with ExitStack() as stack:
        urls = {}
        # Separate databases, one disposable server. This also keeps SysV shared memory use bounded.
        private = stack.enter_context(local.postgres(folder / "postgres"))
        for name in ("cloud", "fleet"):
            with psycopg.connect(private, autocommit=True) as connection:
                connection.execute(
                    psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name))
                )
            db = make_conninfo(private, dbname=name)
            ci = folder / name / "receiver"
            stack.enter_context(receiver.running(ci, db))
            controller = app.application(db, fleet=True, cloud=name == "cloud", ci_folder=ci)
            urls[name] = stack.enter_context(loopback(lambda port: controller))
        lane = live_factory.Lane(folder / "live", generate=no_generation)
        stack.callback(lane.journal.close)
        token = secrets.token_urlsafe(24)
        urls["live"] = stack.enter_context(
            loopback(lambda port: read_only(live_factory.create(lane, token)))
        )

        def static():
            web = StaticFiles(directory=ROOT / "web/dist", html=True)
            return Starlette(routes=[Mount("/", web)])

        def native(port):
            gateway = fleet_links.application(static(), port, ["single"])
            return read_only(gateway, native=True)

        urls["native"] = stack.enter_context(loopback(native))
        urls["console"] = stack.enter_context(loopback(lambda port: read_only(static())))
        result = subprocess.run(
            ["node", DRIVER],
            input=json.dumps(dict(urls=urls, token=token, out=str(out), compare=compare)),
            text=True,
            cwd=ROOT,
            timeout=180,
        )
        if lane.data["stage"] != "review" or lane.data["candidates"]:
            raise AssertionError("LiveFactory session changed")
        return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", type=Path, help="Earlier evidence directory")
    args = parser.parse_args()
    compare = None
    if args.compare:
        compare = json.loads((args.compare / "baseline.json").read_text())["states"]
    dist = ROOT / "web/dist"
    if not (dist / "index.html").is_file():
        parser.error("Build web/dist first with npm --prefix web run build")
    for key in list(os.environ):
        if key not in {"PATH", "HOME", "TMPDIR", "USER", "LANG", "LC_ALL"}:
            del os.environ[key]
    (ROOT / "output").mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="hub-w1-u00-", dir=ROOT / "output"))
    print(out, flush=True)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    files = [Path(__file__).resolve(), DRIVER, dist / "index.html"]
    files.extend(sorted((dist / "assets").glob("*.js")))
    files.extend(sorted((dist / "assets").glob("*.css")))
    metadata = {
        "started": datetime.now(UTC).isoformat(),
        "head": git("rev-parse", "HEAD"),
        "changes": git("status", "--short").splitlines(),
        "sha256": {str(f.relative_to(ROOT)): hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
        "compare": str(args.compare) if args.compare else None,
        "exit": None,
    }
    try:
        with tempfile.TemporaryDirectory(prefix="relay-u00-", dir="/tmp") as work:
            metadata["exit"] = run(Path(work), out, compare)
    finally:
        metadata["finished"] = datetime.now(UTC).isoformat()
        (out / "run.json").write_text(json.dumps(metadata, indent=2) + "\n")
    return metadata["exit"]


if __name__ == "__main__":
    raise SystemExit(main())
