"""One owner-authorized Intermission arm on a disposable, local one-server host."""

import argparse
import fcntl
import json
import os
import signal
import socket
import stat
import threading
import time
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, HTTPException, Request

from scripts import intermission_native as trial
from scripts.priority_web import HOST, KEY, ROOT, validate
from scripts.resident_native import deadline, require

METRICS = (
    "urgent_result_ms",
    "urgent_placement_ms",
    "release_confirmed_ms",
    "resume_ms",
    "total_ms",
    "replayed_mib",
    "low_sha256",
    "urgent_sha256",
)
ARM = "hibernate_wake"


def snapshot(host):
    info = host.snapshot("preflight")
    return dict(
        id=info["worker_id"],
        cpu=info["cpus"],
        memory_mib=info["node"]["memory_total"] // (1 << 20),
        pool_bytes=info["pool_available_bytes"],
    )


def save_once(path, value):
    """Even a partial file means hold for review. Never truncate an earlier intent."""
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


class Session:
    """One durable admission per private directory, including after a service restart."""

    def __init__(self, folder: Path, installation: str):
        self.lock = threading.RLock()
        self.pending = threading.Event()
        self.started = None
        self.key = None
        self.folder = folder
        self.installation = installation
        self.state = dict(
            stage="ready",
            run_id=None,
            version=trial.SDK,
            worker=None,
            events=[],
            progress_mib=0,
            total_mib=trial.TOTAL,
            cut_mib=trial.CUT,
            continuity_verified=False,
            cleanup_verified=False,
            metrics=None,
            error=None,
        )
        self._authorize()
        self.intent = folder / "intent.json"
        self.result = folder / "result.json"
        if self.intent.exists() or self.result.exists():
            self._recover()
            return
        try:
            host = trial.TestHost(lambda event: None)
            try:
                self.state["worker"] = snapshot(host)
            finally:
                host.close()
        except Exception as exc:
            self._block("Preflight failed", exc)

    def _authorize(self):
        require(
            self.installation and self.installation == os.environ.get("RELAY_ONE_SERVER_ID"),
            "wrong_installation",
        )
        trial.check_host()

    def _recover(self):
        try:
            record = json.loads(self.intent.read_text())
            require(record["installation"] == self.installation, "wrong_installation")
            require(KEY.fullmatch(record["key"]), "invalid_intent")
            self.key = record["key"]
            self.state.update(run_id=record["run_id"], worker=record["worker"])
            saved = json.loads(self.result.read_text())
            require(
                saved.keys() == self.state.keys()
                and saved["run_id"] == record["run_id"]
                and saved["stage"] in ("complete", "blocked")
                and (saved["stage"] != "complete" or saved["cleanup_verified"] is True),
                "invalid_terminal_record",
            )
            self.state = saved
        except Exception:
            self._block("Previous submission unresolved. Check owned resources before proceeding.")

    def _event(self, kind, detail):
        elapsed = (time.monotonic_ns() - self.started) / 1e6 if self.started else 0
        self.state["events"].append(dict(kind=kind, detail=detail, ms=round(elapsed, 3)))

    def _block(self, message, exc=None):
        error = message if exc is None else f"{message} ({trial.reason(exc)})"
        self.state.update(stage="blocked", error=error)
        self._event("blocked", error)

    def read(self):
        with self.lock:
            return deepcopy(self.state)

    def submit(self, key):
        with self.lock:
            if self.key == key:
                return self.read()
            if self.state["stage"] != "ready":
                raise HTTPException(409, "Check the existing Intermission task")
            run_id = "run_" + uuid4().hex
            try:
                save_once(
                    self.intent,
                    dict(
                        key=key,
                        installation=self.installation,
                        run_id=run_id,
                        worker=self.state["worker"],
                    ),
                )
            except OSError:
                self._block("Admission could not be confirmed. Check the local ledger.")
                raise HTTPException(409, self.state["error"]) from None
            self.key = key
            self.started = time.monotonic_ns()
            self.state.update(stage="queued", run_id=run_id)
            self._event("queued", "One background job and one automatic urgent check authorized.")
            self.pending.set()
            return self.read()

    def observe(self, entry):
        """Only publish checked facts. SDK details and guest challenge data stay private."""
        kind = entry["kind"]
        with self.lock:
            if kind == "running" and entry["role"] == ARM + "-low":
                self._event("batch", "Background compressor running on one policy slot.")
            elif kind == "urgent_request":
                self._event("urgent_request", "Urgent check requested at the batch barrier.")
            elif kind == "power_intent" and entry["action"] == "hibernate":
                self._event("hibernating", "Background hibernation requested.")
            elif kind == "sample" and entry["stage"] == "slot_released":
                if entry["node"]["memory_given"] == 0:
                    self._event("hibernated", "Hibernation confirmed. Worker assignment released.")
            elif kind == "running" and entry["role"] == ARM + "-urgent":
                self._event("urgent", "Urgent check running.")
            elif kind == "power_intent" and entry["action"] == "wake":
                self._event("waking", "Background wake requested.")
            elif kind == "reply":
                report = entry["report"]
                if report["role"] == "urgent":
                    self._event("urgent_result", "Urgent output verified against the fixed digest.")
                else:
                    self.state["progress_mib"] = progress = report["processed_mib"]
                    if report["seq"] == 1 and progress == trial.CUT:
                        self._event("marker", f"Background work verified at {progress} MiB.")
                    elif report["seq"] == 2 and progress == trial.CUT:
                        self.state["continuity_verified"] = True
                        self._event("resumed", "Process, memory and progress verified after wake.")
                    elif report["seq"] == 3 and progress == trial.TOTAL:
                        self._event("finished", f"Background stream finished at {progress} MiB.")
            elif kind == "cleanup" and entry["verified"]:
                self.state["cleanup_verified"] = True
                self._event("cleanup", "Owned resource inventory verified empty.")

    def dispatch(self):
        # SDK deadlines use SIGALRM. Only the main thread executes this path.
        with self.lock:
            if not self.pending.is_set() or self.state["stage"] != "queued":
                return
            self.pending.clear()
            self.state["stage"] = "running"
            self._event("running", "Rechecking the worker before allocation.")
        try:
            self._authorize()
            host = trial.TestHost(self.observe)
            try:
                with deadline(300):
                    worker = snapshot(host)
                    require(worker == self.state["worker"], "worker_inventory_changed")
                    # Persist the exact SDK label for manual review *before* any allocation.
                    save_once(self.folder / "owner.json", {"relay-run": host.trial})
                    metrics = trial.arm(host, host.disk("seed"), ARM)
            finally:
                host.close()
            with self.lock:
                require(
                    self.state["continuity_verified"]
                    and self.state["cleanup_verified"]
                    and self.state["progress_mib"] == trial.TOTAL
                    and metrics["replayed_mib"] == 0,
                    "completion_unconfirmed",
                )
                self.state.update(stage="complete", metrics={k: metrics[k] for k in METRICS})
                self._event("complete", "Urgent check and resumed batch completed.")
                save_once(self.result, self.state)
        except Exception as exc:
            with self.lock:
                self._block("Intermission needs operator review", exc)
                if not self.result.exists():
                    save_once(self.result, self.state)


def application(session):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @app.get("/api/state")
    @app.post("/api/run", status_code=202)
    async def api(request: Request):
        if (
            request.headers.getlist("host") != [HOST]
            or "cookie" in request.headers
            or request.scope.get("raw_path") != request.url.path.encode()
        ):
            raise HTTPException(403, "Private owner link required")
        key = await validate(request, request.url.path)
        return session.submit(key) if key else session.read()

    return app


def serve(folder, session):
    address = folder / "fleet.sock"
    if address.exists():
        require(address.is_socket() and address.lstat().st_uid == os.getuid(), "bad_socket")
        address.unlink()  # The exclusive runner lock is held across restarts.
    server = uvicorn.Server(
        uvicorn.Config(
            application(session), access_log=False, proxy_headers=False, ws="none", log_level="warning"
        )
    )
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.bind(str(address))
        os.chmod(address, 0o600)
        sock.listen(8)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            while thread.is_alive():
                if session.pending.wait(0.25):
                    session.dispatch()
        finally:
            server.should_exit = True
            thread.join(5)
            address.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--confirm-installation", required=True)
    args = parser.parse_args()
    if not args.confirm_installation or args.confirm_installation != os.getenv("RELAY_ONE_SERVER_ID"):
        parser.error("Confirm the dedicated local installation")
    trial.check_host()
    os.umask(0o077)
    folder = ROOT / ".local/priority"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    require(
        folder.resolve() == folder
        and stat.S_ISDIR(info.st_mode)
        and not info.st_mode & 0o077
        and info.st_uid == os.getuid(),
        "private_directory_required",
    )
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with Path(trial.__file__).open() as lock:
        # Same advisory lock as the original native benchmark CLI.
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        serve(folder, Session(folder, args.confirm_installation))


if __name__ == "__main__":
    main()
