"""Private synthetic CI and exception receiver. One independent SQLite commit per run."""

import argparse
import fcntl
import hashlib
import http.client
import json
import os
import re
import select
import signal
import socket
import socketserver
import sqlite3
import stat
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from uuid import uuid4

BASE = hashlib.sha256(b"relay-ci-base-v1").hexdigest()
HEX = r"[0-9a-f]{64}"
RUN = r"run_[0-9a-f]{32}"
FIELDS = {
    "effect_id": HEX,
    "run_id": RUN,
    "operation_id": r"op_[0-9a-f]{32}",
    "branch_id": r"br_[0-9a-f]{32}",
    "approval_id": r"op_[0-9a-f]{32}",
    "base_revision": HEX,
    "artifact_sha256": HEX,
    "simulate": r"normal|lost_ack|unknown",
}
COUNTERS = {"generation", "policy_version"}


def _private(folder):
    info = folder.lstat()
    if not (
        stat.S_ISDIR(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o700
        and info.st_uid == os.geteuid()
    ):
        raise RuntimeError("CI requires a private 0700 directory")


def _file(path, socket_file=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    expected = stat.S_ISSOCK if socket_file else stat.S_ISREG
    if (
        not expected(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
    ):
        raise RuntimeError("Unsafe CI file")
    return info.st_dev, info.st_ino


@contextmanager
def _address(folder):
    # Darwin limits sockaddr_un.sun_path to 104 bytes, shorter than many
    # temporary test paths. Use a private, short-lived alias only when needed.
    path = folder / "ci.sock"
    if len(os.fsencode(path)) < 104:
        yield str(path)
        return
    root = Path(tempfile.mkdtemp(prefix="relay-ci-", dir="/tmp"))
    link = root / "d"
    try:
        link.symlink_to(folder.absolute())
        yield str(link / "ci.sock")
    finally:
        link.unlink(missing_ok=True)
        root.rmdir()


class _Connection(http.client.HTTPConnection):
    def __init__(self, folder):
        super().__init__("localhost", timeout=3)
        self.folder = folder

    def connect(self):
        _private(self.folder)
        _file(self.folder / "ci.sock", True)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        with _address(self.folder) as address:
            self.sock.connect(address)


def request(folder, method, path, body=None):
    with closing(_Connection(Path(folder))) as conn:
        data = None if body is None else json.dumps(body, allow_nan=False).encode()
        conn.request(method, path, data, {"Content-Type": "application/json", "Connection": "close"})
        with conn.getresponse() as response:
            return response.status, json.loads(response.read(16384))


def audit(folder):
    """Read the independent ledger offline, including unacknowledged accepts."""
    folder = Path(folder)
    _private(folder)
    path = folder / "ci.sqlite"
    _file(path)
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        return [json.loads(row[0]) for row in db.execute("SELECT receipt FROM effects ORDER BY rowid")]


def _valid(payload):
    return (
        isinstance(payload, dict)
        and (
            payload.keys() == FIELDS.keys() | COUNTERS
            or (
                payload.keys() == FIELDS.keys() | COUNTERS | {"effect_key"}
                and payload["effect_key"] == "po/exception"
            )
        )
        and all(
            isinstance(payload[k], str) and re.fullmatch(pattern, payload[k])
            for k, pattern in FIELDS.items()
        )
        and all(type(payload[k]) is int and 0 < payload[k] < 2**31 for k in COUNTERS)
        and payload["effect_id"]
        == hashlib.sha256(
            (payload.get("effect_key", "ci/publish") + "/" + payload["run_id"]).encode()
        ).hexdigest()
    )


def _effect(db, effect_id):
    found = db.execute("SELECT receipt FROM effects WHERE effect_id=?", (effect_id,)).fetchone()
    return json.loads(found[0]) if found else None


def _head(db, run_id):
    row = db.execute(
        "SELECT revision FROM revisions WHERE run_id=? ORDER BY seq DESC LIMIT 1", (run_id,)
    ).fetchone()
    return row[0] if row else BASE


def _advance(db, run_id, payload):
    """Compare and append under the caller's SQLite transaction."""
    db.execute("BEGIN IMMEDIATE")
    base, artifact = payload["base_revision"], payload["artifact_sha256"]
    if payload.get("effect_key") == "po/exception":
        from .po import accept

        if not accept(db, payload):
            return None
        return hashlib.sha256((base + payload["effect_id"] + artifact).encode()).hexdigest()
    if _head(db, run_id) != base:
        return None
    revision = hashlib.sha256((base + payload.get("effect_id", "") + artifact).encode()).hexdigest()
    db.execute(
        "INSERT INTO revisions(run_id,parent,artifact_sha256,revision) VALUES (?,?,?,?)",
        (run_id, base, artifact, revision),
    )
    return revision


def _write(db, run_id, payload):
    # Simulate an independent repository writer. No Relay effect or authority.
    if (
        not isinstance(payload, dict)
        or set(payload) != {"base_revision", "artifact_sha256"}
        or not all(isinstance(v, str) and re.fullmatch(HEX, v) for v in payload.values())
    ):
        return 400, {}
    with db:
        revision = _advance(db, run_id, payload)
    return (201, {"revision": revision}) if revision else (409, {})


def _publish(db, payload):
    if not _valid(payload):
        return 400, {}
    previous = _effect(db, payload["effect_id"])
    if previous:
        return (200, previous) if payload == previous["payload"] else (409, {})
    if "effect_key" not in payload and payload["base_revision"] != _head(db, payload["run_id"]):
        return 409, {}

    # Only a first acceptance requires a live controller. The gate keeps the
    # run lock until the inner SQLite transaction has durably committed.
    from .actions import Denied
    from .publish import commit_gate

    committed = False
    try:
        with commit_gate(payload):
            with db:
                # Recheck after acquiring the gate. A failed receipt insert
                # must roll back the target revision in the same transaction.
                revision = _advance(db, payload["run_id"], payload)
                if revision is None:
                    return 409, {}
                receipt = dict(
                    payload=payload,
                    receipt_id=("po_" if "effect_key" in payload else "ci_") + uuid4().hex,
                    accepted_at=datetime.now(UTC).isoformat(),
                    revision=revision,
                )
                db.execute(
                    "INSERT INTO effects VALUES (?,?,?)",
                    (payload["effect_id"], payload["run_id"], json.dumps(receipt)),
                )
            committed = True
    except Denied:
        # A failure releasing the gate after commit cannot mean 'not accepted'.
        return None if committed else (403, {})
    return (201, receipt) if payload["simulate"] == "normal" else None


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate field")
    return result


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self._reply(code, {})

    def _reply(self, status, data):
        raw = json.dumps(data).encode()
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        db = self.server.db
        if match := re.fullmatch("/effects/(" + HEX + ")", self.path):
            receipt = _effect(db, match[1])
            if not receipt:
                return self._reply(404, {})
            if receipt["payload"]["simulate"] == "unknown":
                return self._reply(501, {})
            return self._reply(200, receipt)
        if match := re.fullmatch("/documents/(" + RUN + ")", self.path):
            from . import invoice, po

            doc = po.stored(db, match[1])
            return self._reply(200, dict(document=doc, revision=invoice.revision(doc)))
        if match := re.fullmatch("/head/(" + RUN + ")", self.path):
            return self._reply(200, dict(revision=_head(db, match[1])))
        self._reply(404, {})

    def do_POST(self):
        self.close_connection = True
        head = re.fullmatch("/head/(" + RUN + ")", self.path)
        document = re.fullmatch("/documents/(" + RUN + ")", self.path)
        if self.path != "/publish" and not head and not document:
            return self._reply(404, {})
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if (
                "Transfer-Encoding" in self.headers
                or len(lengths) != 1
                or not lengths[0].isdigit()
                or not 0 < int(lengths[0]) <= 4096
            ):
                return self._reply(400, {})
            raw = self.rfile.read(int(lengths[0]))
            if len(raw) != int(lengths[0]):
                return
            payload = json.loads(raw, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            return self._reply(400, {})
        if document:
            from .po import change

            return self._reply(*change(self.server.db, document[1], payload))
        if head:
            return self._reply(*_write(self.server.db, head[1], payload))
        result = _publish(self.server.db, payload)
        if result is not None:
            self._reply(*result)
        # Returning without even a status line deliberately loses the ACK.


class _Server(socketserver.UnixStreamServer):
    # Serialize the lookup and first write, including the gate. One process
    # owns this directory and no application connection can bypass the gate.
    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(3)
        return sock, address

    def handle_error(self, *args):
        # An unexpected failure is ambiguous. Close without exposing any
        # payloads, database connection information or invented denial.
        pass


@contextmanager
def _listening(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(folder)
    lock = folder / "ci.lock"
    _file(lock)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = folder / "ci.sock"
        if _file(path, True):
            path.unlink()
        for suffix in ("", "-journal", "-wal", "-shm"):
            _file(folder / ("ci.sqlite" + suffix))
        dbpath = folder / "ci.sqlite"
        dbpath.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(dbpath, timeout=2)) as db:
            db.executescript("""
                PRAGMA journal_mode=DELETE;
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS effects(
                  effect_id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE, receipt TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS immutable_update BEFORE UPDATE ON effects
                BEGIN SELECT RAISE(ABORT,'Immutable receipt'); END;
                CREATE TRIGGER IF NOT EXISTS immutable_delete BEFORE DELETE ON effects
                BEGIN SELECT RAISE(ABORT,'Immutable receipt'); END;
                CREATE TRIGGER IF NOT EXISTS immutable_replace BEFORE INSERT ON effects
                WHEN EXISTS(SELECT 1 FROM effects WHERE run_id=NEW.run_id OR effect_id=NEW.effect_id)
                BEGIN SELECT RAISE(ABORT,'Immutable receipt'); END;
                CREATE TABLE IF NOT EXISTS po_changes(run_id TEXT PRIMARY KEY, document TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS po_document_update BEFORE UPDATE ON po_changes
                BEGIN SELECT RAISE(ABORT,'Immutable PO revision'); END;
                CREATE TRIGGER IF NOT EXISTS po_document_delete BEFORE DELETE ON po_changes
                BEGIN SELECT RAISE(ABORT,'Immutable PO revision'); END;
                CREATE TRIGGER IF NOT EXISTS po_document_replace BEFORE INSERT ON po_changes
                WHEN EXISTS(SELECT 1 FROM po_changes WHERE run_id=NEW.run_id)
                BEGIN SELECT RAISE(ABORT,'Immutable PO revision'); END;
                CREATE TABLE IF NOT EXISTS po_exceptions(
                  run_id TEXT PRIMARY KEY, effect_id TEXT NOT NULL UNIQUE, record TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS po_lock_update BEFORE UPDATE ON po_exceptions
                BEGIN SELECT RAISE(ABORT,'Immutable exception'); END;
                CREATE TRIGGER IF NOT EXISTS po_lock_delete BEFORE DELETE ON po_exceptions
                BEGIN SELECT RAISE(ABORT,'Immutable exception'); END;
                CREATE TRIGGER IF NOT EXISTS po_lock_replace BEFORE INSERT ON po_exceptions
                WHEN EXISTS(SELECT 1 FROM po_exceptions WHERE run_id=NEW.run_id OR effect_id=NEW.effect_id)
                BEGIN SELECT RAISE(ABORT,'Immutable exception'); END;
                CREATE TABLE IF NOT EXISTS revisions(
                  seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL, parent TEXT NOT NULL,
                  artifact_sha256 TEXT NOT NULL, revision TEXT NOT NULL, UNIQUE(run_id,parent)
                );
                CREATE INDEX IF NOT EXISTS latest_revision ON revisions(run_id,seq DESC);
                CREATE TRIGGER IF NOT EXISTS revision_update BEFORE UPDATE ON revisions
                BEGIN SELECT RAISE(ABORT,'Immutable revision'); END;
                CREATE TRIGGER IF NOT EXISTS revision_delete BEFORE DELETE ON revisions
                BEGIN SELECT RAISE(ABORT,'Immutable revision'); END;
                CREATE TRIGGER IF NOT EXISTS revision_replace BEFORE INSERT ON revisions
                WHEN EXISTS(SELECT 1 FROM revisions WHERE seq=NEW.seq OR
                            (run_id=NEW.run_id AND parent=NEW.parent))
                BEGIN SELECT RAISE(ABORT,'Immutable revision'); END;
                -- The original receiver kept HEAD only in its acceptance record.
                -- Never rewind a repository that already has independent history.
                INSERT INTO revisions(run_id,parent,artifact_sha256,revision)
                SELECT run_id, json_extract(receipt,'$.payload.base_revision'),
                       json_extract(receipt,'$.payload.artifact_sha256'), json_extract(receipt,'$.revision')
                FROM effects e WHERE json_extract(receipt,'$.payload.effect_key') IS NULL AND NOT EXISTS(SELECT 1 FROM revisions r WHERE r.run_id=e.run_id);
            """)
            with _address(folder) as address:
                server = _Server(address, _Handler)
            with server:
                path.chmod(0o600)
                identity = _file(path, True)
                server.db = db
                try:
                    yield server
                finally:
                    if _file(path, True) == identity:
                        path.unlink()
    finally:
        os.close(fd)


@contextmanager
def running(folder: Path, url: str):
    folder = Path(folder).absolute()
    process = subprocess.Popen(
        [sys.executable, "-B", "-m", "server.receiver", str(folder)],
        cwd=Path(__file__).resolve().parents[1],
        env={"PATH": os.environ["PATH"], "RELAY_DATABASE_URL": url},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    path = folder / "ci.sock"
    identity = None
    try:
        if not select.select([process.stdout], [], [], 5)[0] or process.stdout.readline() != b"ready\n":
            raise RuntimeError("CI receiver did not start")
        identity = _file(path, True)
        if not identity or process.poll() is not None:
            raise RuntimeError("CI receiver exited during startup")
        yield process
    finally:
        process.stdout.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if identity and _file(path, True) == identity:
            path.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    stop = False

    def terminate(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, terminate)
    with _listening(args.folder) as server:
        server.timeout = 0.1
        print("ready", flush=True)
        while not stop:
            server.handle_request()


if __name__ == "__main__":
    main()
