"""Verify a local, read-only PostgreSQL physical backup independently of its exporter.

The trusted backup service atomically publishes evidence.json alongside base/
and wal/. It supplies the writer binding, cluster identity, observed_at, target,
SHA256 of base/backup_manifest and SHA256 of each required complete WAL segment.
Never derive the expected hashes or the observation time from the checked copy.
Use plain pg_basebackup output with SHA256 file checksums, no tablespaces, and
matching 64-bit PostgreSQL utilities. Only the recovery index goes to Hub.
"""

import hashlib
import json
import os
import re
import signal
import stat
import struct
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from ..hub_protection import recovery_segments
from . import telemetry
from .identity import Problem, digest


class BackupError(Exception):
    """Verification failed. Nothing in this observation is ready for ingestion."""


def _check(ok):
    if not ok:
        raise BackupError("Invalid physical backup evidence")


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs))
    return result


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise BackupError("Backup verification timed out")
    return left


def _tool(deadline, command, *args):
    # pg_verifybackup can start pg_waldump. Bound the entire verifier group.
    _remaining(deadline)
    with subprocess.Popen(
        [command, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={"PATH": os.defpath, "LC_ALL": "C"},
        start_new_session=True,
    ) as process:
        try:
            code = process.wait(timeout=_remaining(deadline))
        except (subprocess.TimeoutExpired, BackupError):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise BackupError("Backup verification timed out") from None
        if code:
            raise BackupError("PostgreSQL backup verification failed")


def _version(path, *, directory=False):
    info = path.lstat()
    _check(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


def _read_json(path, limit):
    version = _version(path)
    _check(0 < version[-1] <= limit)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _check(len(raw) == version[-1] and _version(path) == version)
    return json.loads(raw, object_pairs_hook=_unique), hashlib.sha256(raw).hexdigest()


def _files(root, deadline):
    """Reject links and special files. Detect replacement during verification."""
    files = {root: _version(root, directory=True)}
    for path in root.rglob("*"):
        _remaining(deadline)
        files[path] = _version(path, directory=path.is_dir())
    return files


def _segment(path, *, system_id, timeline, segment_bytes, deadline):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        # The long page header carries the cluster ID and segment geometry.
        header = stream.read(40)
        _, flags, tli, address, cluster, size, _ = struct.unpack("=HHIQ8xQII", header)
        offset = int(path.name[8:16], 16) * 2**32 + int(path.name[16:], 16) * segment_bytes
        _check(
            flags & 2
            and tli == timeline
            and address == offset
            and str(cluster) == system_id
            and size == segment_bytes
        )
        sha.update(header)
        while chunk := stream.read(1024 * 1024):
            _remaining(deadline)
            sha.update(chunk)
        _check(stream.tell() == segment_bytes)
    return sha.hexdigest()


@dataclass(frozen=True)
class BackupEvidence:
    root: Path
    pg_bin: Path
    project_id: str
    environment_id: str
    generation: int
    revision_id: str
    service_id: str
    system_id: str
    timeline: int
    segment_bytes: int
    timeout: float = 30

    def __post_init__(self):
        _check(self.root.is_absolute() and self.pg_bin.is_absolute())
        _check(type(self.timeout) in (int, float) and 0 < self.timeout <= telemetry.MAX_AGE)
        for value in (self.project_id, self.environment_id, self.revision_id, self.service_id):
            _check(isinstance(value, str) and value)
        _check(type(self.generation) is int and self.generation > 0)
        _check(type(self.timeline) is int and 0 < self.timeline < 2**32)
        _check(isinstance(self.system_id, str) and re.fullmatch("[1-9][0-9]{0,19}", self.system_id))
        _check(int(self.system_id) < 2**64)
        _check(
            type(self.segment_bytes) is int
            and 2**20 <= self.segment_bytes <= 2**30
            and self.segment_bytes & (self.segment_bytes - 1) == 0
        )

    def evidence(self, project_id):
        if project_id != self.project_id:
            return []
        try:
            return self._read(time.monotonic() + self.timeout)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            struct.error,
            RecursionError,
            Problem,
        ):
            raise BackupError("Physical backup evidence unavailable") from None

    def _read(self, deadline):
        _version(self.root, directory=True)
        export = self.root / "evidence.json"
        try:
            row, receipt = _read_json(export, 65536)
        except FileNotFoundError:
            return []
        scope = {
            key: getattr(self, key)
            for key in (
                "project_id",
                "environment_id",
                "generation",
                "revision_id",
                "service_id",
                "system_id",
                "timeline",
                "segment_bytes",
            )
        }
        _check(
            type(row) is dict
            and row.keys() == scope.keys() | {"target", "observed_at", "backup_sha256", "expected"}
        )
        _check(all(type(row[k]) is type(v) and row[k] == v for k, v in scope.items()))
        stamp = row["observed_at"]
        _check(type(stamp) is int and 0 <= stamp <= int(time.time()))
        if int(time.time()) - stamp > telemetry.MAX_AGE:
            return []

        base, wal = self.root / "base", self.root / "wal"
        files = _files(base, deadline)
        _version(wal, directory=True)
        manifest, checksum = _read_json(base / "backup_manifest", 16 * 1024 * 1024)
        _check(checksum == row["backup_sha256"] and type(manifest) is dict)
        _check(manifest["PostgreSQL-Backup-Manifest-Version"] == 2 and manifest["Files"])
        _check(
            all(
                f["Checksum-Algorithm"] == "SHA256" and re.fullmatch("[0-9a-f]{64}", f["Checksum"])
                for f in manifest["Files"]
            )
        )
        identity = {k: manifest[k] for k in ("System-Identifier", "WAL-Ranges")}
        cluster = dict(
            system_id=self.system_id, timeline=self.timeline, segment_bytes=self.segment_bytes
        )
        required = recovery_segments(identity, **cluster, target=row["target"])
        expected = row["expected"]
        _check(type(expected) is dict and 0 < len(expected) <= 256 and set(required) == expected.keys())
        versions = {name: _version(wal / name) for name in required}
        _check(all(version[-1] == self.segment_bytes for version in versions.values()))
        observed = {name: _segment(wal / name, **cluster, deadline=deadline) for name in required}
        event = dict(row, kind="recovery", manifest=identity, observed=observed)
        telemetry._recovery({k: v for k, v in event.items() if k not in telemetry.FIELDS})
        _tool(deadline, self.pg_bin / "pg_verifybackup", "--quiet", f"--wal-directory={wal}", base)
        # pg_verifybackup only parses WAL up to the end of the base backup.
        _tool(
            deadline,
            self.pg_bin / "pg_waldump",
            "--quiet",
            f"--path={wal}",
            f"--timeline={self.timeline}",
            f"--start={identity['WAL-Ranges'][0]['Start-LSN']}",
            f"--end={row['target']}",
        )
        _check(_files(base, deadline) == files and _read_json(export, 65536)[1] == receipt)
        _check(all(_version(wal / name) == versions[name] for name in required))
        _remaining(deadline)
        if not 0 <= int(time.time()) - stamp <= telemetry.MAX_AGE:
            return []
        return [dict(event, id=digest(event)[:32])]
