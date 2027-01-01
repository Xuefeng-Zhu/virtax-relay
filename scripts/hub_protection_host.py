"""Transient helper sent via stdin by hub_protection_azure. No global install or service manager."""

import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

HOME = Path("/home/relaylab")
ROOT = HOME / "relay-pg-trial"
OWNER = ROOT / ".owner"
BIN = ROOT / "usr/lib/postgresql/18/bin"
TOOLS = ROOT / "usr/bin"
PG_PACKAGES = (
    "postgresql-18",
    "postgresql-client-18",
    "libpq5",
    "liburing2",
)
REDIS_PACKAGES = (
    "redis-tools",
    "redis-server",
    "liblzf1",
)


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def launch(argv, *, data=None, detached=False):
    if detached:
        check(data is None, "Detached input unsupported")
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return ""
    result = subprocess.run(argv, capture_output=True, input=(data or "").encode(), timeout=75)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-600:])
    return result.stdout.decode().strip()


def prepare(index, trial, *, pg_only):
    ROOT.mkdir(mode=0o700)
    OWNER.write_text(trial)
    os.chdir(ROOT)
    packages = PG_PACKAGES if pg_only else (*PG_PACKAGES, *REDIS_PACKAGES)
    launch(["apt-get", "-qq", "download", *packages])
    digests = {}
    for package in ROOT.glob("*.deb"):
        with package.open("rb") as handle:
            digests[package.name] = hashlib.file_digest(handle, "sha256").hexdigest()
        launch(["dpkg-deb", "-x", str(package), "."])
    check(len(digests) == len(packages), "Incomplete package set")
    tools = [BIN / "postgres", BIN / "psql", BIN / "pg_ctl"]
    if not pg_only:
        tools.extend([TOOLS / "redis-cli", TOOLS / "redis-server"])
    for tool in tools:
        check(tool.resolve(strict=True).is_relative_to(ROOT), "Unexpected external binary")
    return {
        "machine": f"relay{index}",
        "packages": digests,
        "postgres": launch(["postgres", "--version"]),
        "redis": None if pg_only else launch(["redis-server", "--version"]),
    }


def processes():
    # Only inspect executables extracted under this run's 0700 directory.
    result = {}
    for link in Path("/proc").glob("[0-9]*/exe"):
        try:
            target = link.readlink()
            if target.is_relative_to(ROOT) and link.parent.owner() == "relaylab":
                result[int(link.parent.name)] = target
        except OSError:
            continue
    return result


def send(pid, expected, signum):
    # A pidfd avoids signalling an unrelated process that reuses the same number.
    fd = os.pidfd_open(pid)
    try:
        check((Path("/proc") / str(pid) / "exe").readlink() == expected, "Trial process mismatch")
        signal.pidfd_send_signal(fd, signum)
    finally:
        os.close(fd)


def stop(name, address, port):
    pg = name == "source"
    if pg:
        pidfile = ROOT / "db/postmaster.pid"
        exe = BIN / "postgres"
    else:
        check(name in ("master", "replica", "cache"), "Not a trial database")
        pidfile = ROOT / f"{name}-data/redis.pid"
        exe = TOOLS / "redis-server"
    pid = int(pidfile.read_text().splitlines()[0])
    target = exe.resolve(strict=True)
    check(target.is_relative_to(ROOT) and processes().get(pid) == target, "Foreign process")
    send(pid, target, signal.SIGKILL)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        active = processes()
        if pid not in active and (not pg or target not in active.values()):
            with socket.socket() as sock:
                sock.settimeout(1)
                check(sock.connect_ex((address, port)) != 0, "Private listener still active")
            return {"name": name, "state": "SIGKILL", "process_absent": True, "listener_closed": True}
        time.sleep(0.1)
    raise RuntimeError("Old writer still running")


def cleanup(trial):
    if not ROOT.exists():
        return {"removed": True}
    check(not ROOT.is_symlink() and OWNER.read_text() == trial, "Trial owner mismatch")
    # No host services are registered. Limit every signal to executables in this trial.
    for signum in (signal.SIGINT, signal.SIGKILL):
        for pid, target in processes().items():
            try:
                send(pid, target, signum)
            except (ProcessLookupError, FileNotFoundError):
                pass
        for _ in range(40):
            if not processes():
                break
            time.sleep(0.1)
        if not processes():
            break
    check(not processes(), "Trial process still running")
    shutil.rmtree(ROOT)
    return {"removed": not ROOT.exists(), "remaining": len(processes())}


def handle(job):
    index = job["machine"]
    allowed = (0, 2, 3) if job["host_loss"] else (0, 1, 2)
    check(index in allowed and socket.gethostname().split(".")[0] == f"relay{index}", "Wrong host")
    check(Path.home() == HOME and os.getuid() != 0, "Wrong execution identity")
    check(not ROOT.is_symlink(), "Unexpected symlink")
    os.umask(0o077)
    trial = job["trial"]
    op = job["op"]
    if op == "cleanup":
        return cleanup(trial)
    os.environ.clear()
    os.environ.update(
        HOME=str(ROOT),
        PATH=f"{BIN}:{TOOLS}:/usr/bin:/bin",
        LC_ALL="C",
        LD_LIBRARY_PATH=str(ROOT / "usr/lib/x86_64-linux-gnu"),
        PGPORT=str(job["pg_port"]),
        PGCONNECT_TIMEOUT="5",
    )
    if op == "prepare":
        return prepare(index, trial, pg_only=job["host_loss"])
    check(OWNER.read_text() == trial, "Trial owner mismatch")
    os.chdir(ROOT)
    if op == "crash":
        return stop(job["alias"], job["address"], job["port"])
    check(op == "exec", "Unsupported operation")
    key = "PGPASSWORD" if job["db"] == "pg" else "REDISCLI_AUTH"
    os.environ[key] = job["password"]
    return launch(job["argv"], data=job["input"], detached=job["background"])


def respond(job):
    try:
        answer = {"value": handle(job)}
    except Exception as exc:
        answer = {"error": str(exc)}
    print(json.dumps(answer))
