"""Single-owner Live operation store. The session grant never enters the ledger."""

from __future__ import annotations

import fcntl
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator

from .execution import operation_intent


def _dump(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, allow_nan=False)


class Journal:
    def __init__(self, folder: Path, *, existing: bool = False) -> None:
        self.folder = Path(folder)
        if self.folder.is_symlink() or not self.folder.is_dir():
            raise NotADirectoryError(f"bad folder: {self.folder}")
        self._lock_path = self.folder / "owner.lock"
        self._db_path = self.folder / "ledger.sqlite3"
        if self._lock_path.is_symlink() or self._db_path.is_symlink():
            raise ValueError("symlinked owner.lock or ledger.sqlite3 not allowed")
        if existing:
            for p in (self._db_path, self._lock_path):
                if not p.is_file():
                    raise FileNotFoundError(str(p))
        elif self._db_path.exists():
            raise FileExistsError(f"refusing to reuse {self._db_path}")
        self._lock = self._lock_path.open("r+b" if existing else "xb")
        try:
            fcntl.flock(self._lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not existing:
                self._ensure_schema()
        except BaseException:
            self._lock.close()
            raise

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self._lock.closed:
            raise RuntimeError("journal is closed")
        with closing(sqlite3.connect(self._db_path)) as conn:
            conn.execute("PRAGMA synchronous=FULL")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS run (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS operations (
                    request_key TEXT PRIMARY KEY, kind TEXT NOT NULL, params TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'review'))
                );
                """
            )

    def close(self) -> None:
        if self._lock.closed:
            return
        try:
            fcntl.flock(self._lock.fileno(), fcntl.LOCK_UN)
        finally:
            self._lock.close()

    def __enter__(self) -> "Journal":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def append(
        self,
        data: dict,
        event: dict,
        *,
        intent: tuple[str, str, dict] | None = None,
        finish: tuple[str, str] | None = None,
    ) -> None:
        """Commit the stage, event and optional effect reservation together, before any I/O."""
        run_id, digest = data["run_id"], data["digest"]
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT data FROM run WHERE id = 1").fetchone()
            if row is None:
                if event.get("kind") != "created":
                    raise ValueError("first event kind must be 'created'")
            else:
                previous = json.loads(row[0])
                if previous["run_id"] != run_id or previous["digest"] != digest:
                    raise ValueError("run_id and digest are immutable")
            count = conn.execute("SELECT count(*) FROM events").fetchone()[0]
            if len(data["events"]) != count:
                raise ValueError("event count mismatch")
            conn.execute("INSERT INTO events (data) VALUES (?)", (_dump(event),))
            stored = {k: v for k, v in data.items() if k != "events"}
            conn.execute(
                "INSERT INTO run (id, data) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET data = excluded.data",
                (_dump(stored),),
            )
            if intent is not None:
                kind, key, params = intent
                op = operation_intent(run_id, kind, key, params)
                cur = conn.execute(
                    "INSERT INTO operations (request_key, kind, params, status) "
                    "VALUES (?, ?, ?, 'running') ON CONFLICT(request_key) DO NOTHING",
                    (op["request_key"], op["kind"], _dump(op["params"])),
                )
                if cur.rowcount != 1:
                    raise ValueError(f"request_key {key!r} already reserved")
            if finish is not None:
                key, status = finish
                if status not in ("succeeded", "review"):
                    raise ValueError("Invalid terminal operation status")
                cur = conn.execute(
                    "UPDATE operations SET status = ? WHERE request_key = ? AND status = 'running'",
                    (status, key),
                )
                if cur.rowcount != 1:
                    raise ValueError(f"no running operation for {key!r}")
            if data.get("stage") == "held":
                conn.execute("UPDATE operations SET status = 'review' WHERE status = 'running'")

    def load(self) -> dict:
        with self._connect() as conn:
            row = conn.execute("SELECT data FROM run WHERE id = 1").fetchone()
            if row is None:
                raise ValueError("no run recorded")
            run = json.loads(row[0])
            run["events"] = [
                json.loads(r[0]) for r in conn.execute("SELECT data FROM events ORDER BY rowid")
            ]
        return run

    def operations(self) -> list[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT data FROM run WHERE id = 1").fetchone()
            if row is None:
                raise ValueError("no run recorded")
            run_id = json.loads(row[0])["run_id"]
            rows = conn.execute(
                "SELECT request_key, kind, params, status FROM operations ORDER BY rowid"
            ).fetchall()
        return [
            dict(run_id=run_id, kind=k, request_key=key, params=json.loads(p), status=s)
            for key, k, p, s in rows
        ]
