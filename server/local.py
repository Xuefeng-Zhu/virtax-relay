"""Private Unix socket and persistent PostgreSQL for one local controller."""

import fcntl
import os
import platform
import stat
import subprocess
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path

import psycopg
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parent.parent
PORT = 5432  # Part of the private socket filename. PostgreSQL never listens on TCP.


@contextmanager
def _controller_lock(directory: Path):
    lock = directory / "controller.lock"
    # Do not truncate an old lock or follow links into unrelated files.
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise RuntimeError("Invalid Relay controller lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("This Relay data directory already has a controller") from None
        yield
    finally:
        os.close(fd)


@contextmanager
def _without_service():
    # libpq looks up PGSERVICE on every connection, even with an explicit host.
    # An empty service name is still a lookup. Scope this to the private launcher
    # before it starts the worker and restore it after all connections close.
    service = os.environ.pop("PGSERVICE", None)
    try:
        yield
    finally:
        if service is not None:
            os.environ["PGSERVICE"] = service


@contextmanager
def postgres(directory: Path):
    platform_id = platform.system().lower()
    arch = {"aarch64": "arm64", "x86_64": "x64"}.get(platform.machine(), platform.machine())
    binaries = ROOT / f"web/node_modules/@embedded-postgres/{platform_id}-{arch}/native/bin"
    if not (binaries / "initdb").exists():
        raise RuntimeError("Missing bundled PostgreSQL. Run npm ci in web/ for this platform.")
    directory.mkdir(exist_ok=True, parents=True, mode=0o700)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise RuntimeError("Refusing an untrusted Relay directory")
    data = directory.resolve() / "pg"
    env = {"PATH": os.environ["PATH"], "LC_ALL": "C"}

    def pg(program, *args, check=True):
        return subprocess.run(
            [binaries / program, "-D", data, *args], check=check, env=env, stdout=subprocess.DEVNULL
        )

    with _controller_lock(directory), _without_service():
        if any(
            path.is_symlink()
            for path in (data, data / "PG_VERSION", data / "postmaster.pid", directory / "postgres.log")
        ):
            raise RuntimeError("Refusing a linked PostgreSQL path")
        if not (data / "PG_VERSION").exists():
            pg(
                "initdb",
                "--username=relay",
                "--auth-local=trust",
                "--auth-host=reject",
                "--encoding=UTF8",
            )

        # pg_ctl daemonizes. If the controller died, reattach to its still-running
        # database after verifying the socket, owning account and data directory.
        status = pg("pg_ctl", "status", check=False)
        if status.returncode not in (0, 3):  # running, stopped
            status.check_returncode()
        running = status.returncode == 0
        if running:
            pid = (data / "postmaster.pid").read_text().splitlines()
            if len(pid) < 5 or pid[3] != str(PORT):
                raise RuntimeError("Unexpected PostgreSQL port or incomplete PID file")
            sock = Path(pid[4])
            if (
                sock.parent != Path("/tmp")
                or not sock.name.startswith("relay-")
                or sock.is_symlink()
                or not sock.is_dir()
                or sock.stat().st_uid != os.getuid()
                or sock.stat().st_mode & 0o077
                or not stat.S_ISSOCK((sock / f".s.PGSQL.{PORT}").lstat().st_mode)
            ):
                raise RuntimeError("Refusing to adopt an unverified Postgres socket")
        else:
            sock = Path(tempfile.mkdtemp(dir="/tmp", prefix="relay-"))
            try:
                pg(
                    "pg_ctl",
                    "-l",
                    directory / "postgres.log",
                    "-o",
                    f"-k {sock} -p {PORT} -h ''",
                    "-w",
                    "start",
                )
            except BaseException:
                with suppress(OSError):
                    sock.rmdir()  # Only remove an empty socket directory we created.
                raise
        # Always stop a process started here, even on failed verification. Never
        # touch a pre-existing process unless the connected database checks out.
        owned = not running
        try:
            url = make_conninfo(
                host=str(sock),
                hostaddr="",
                port=PORT,
                user="relay",
                dbname="postgres",
                options="",
                connect_timeout=5,
            )
            with psycopg.connect(url) as db:
                if Path(db.execute("SHOW data_directory").fetchone()[0]).resolve() != data:
                    raise RuntimeError("Postgres reports a different data directory")
                if db.execute("SHOW listen_addresses").fetchone()[0]:
                    raise RuntimeError("Private PostgreSQL must have no TCP listener")
            owned = True
            yield url
        finally:
            if owned:
                pg("pg_ctl", "-m", "fast", "-w", "stop")
                sock.rmdir()
