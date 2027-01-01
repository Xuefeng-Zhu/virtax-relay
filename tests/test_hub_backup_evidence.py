"""Bounded provider and file verification. Real utilities run in hub_backup_oci.py."""

import hashlib
import json
import struct
import time
from dataclasses import replace

import pytest

from server.hub import backup_evidence as backups
from server.hub import telemetry

NAME = "000000010000000000000001"
SIZE = 1 << 20


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def archive(tmp_path):
    root = tmp_path
    scope = dict(
        project_id="project",
        environment_id="environment",
        generation=1,
        revision_id="revision",
        service_id="pg",
        system_id="123456",
        timeline=1,
        segment_bytes=SIZE,
    )
    (root / "base").mkdir()
    (root / "wal").mkdir()
    (root / "bin").mkdir()
    for command in ("pg_verifybackup", "pg_waldump"):
        tool = root / "bin" / command
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o700)
    manifest = {
        "PostgreSQL-Backup-Manifest-Version": 2,
        "System-Identifier": 123456,
        "Files": [{"Path": "private-path", "Checksum-Algorithm": "SHA256", "Checksum": sha(b"abc")}],
        "WAL-Ranges": [{"Start-LSN": "0/100028", "End-LSN": "0/100120", "Timeline": 1}],
    }
    raw = json.dumps(manifest).encode()
    (root / "base/backup_manifest").write_bytes(raw)
    wal = struct.pack("=HHIQ8xQII", 0xD116, 2, 1, SIZE, 123456, SIZE, 8192).ljust(SIZE, b"\0")
    (root / "wal" / NAME).write_bytes(wal)
    row = dict(
        scope,
        observed_at=int(time.time()) - 5,
        target="0/100300",
        backup_sha256=sha(raw),
        expected={NAME: sha(wal)},
    )
    export = root / "evidence.json"
    export.write_text(json.dumps(row))
    return backups.BackupEvidence(root, root / "bin", **scope), export, row


def test_verified_copy_preserves_provider_time_and_identity(archive):
    provider, export, row = archive
    assert provider.evidence("different") == []
    (event,) = provider.evidence("project")
    assert event["observed_at"] == row["observed_at"]
    assert event["observed"] == event["expected"]
    assert len(event["id"]) == 32 and "private-path" not in json.dumps(event)
    detail = telemetry._project(
        "recovery", {k: v for k, v in event.items() if k not in telemetry.FIELDS}, "postgres"
    )
    assert detail["segments"] == 1
    assert [event] == provider.evidence("project")
    export.write_text(json.dumps(row | {"observed_at": int(time.time()) - 61}))
    assert provider.evidence("project") == []
    export.unlink()
    assert provider.evidence("project") == []


@pytest.mark.parametrize(
    "delta",
    [
        dict(project_id="elsewhere"),
        dict(environment_id="other"),
        dict(service_id="api"),
        dict(generation=True),
        dict(generation=2),
        dict(revision_id="later"),
        dict(system_id="123455"),
        dict(timeline=2),
        dict(segment_bytes=SIZE * 2),
        dict(expected={NAME: "0" * 64}),
        dict(expected={}),
        dict(target="0/200020"),
        dict(target="0/100029"),
        dict(backup_sha256="0" * 64),
        dict(token="private"),
        dict(observed_at=2**62),
    ],
)
def test_unauthorized_or_incomplete_export_is_rejected(archive, delta):
    provider, export, row = archive
    export.write_text(json.dumps(row | delta))
    with pytest.raises(backups.BackupError):
        provider.evidence("project")


@pytest.mark.parametrize("damage", ["link", "missing", "truncated", "foreign_cluster", "changed_bytes"])
def test_local_files_are_read_again_even_for_a_previous_receipt(archive, damage):
    provider, export, row = archive
    assert provider.evidence("project")
    wal = provider.root / "wal" / NAME
    if damage == "missing":
        wal.unlink()
    elif damage == "link":
        wal.symlink_to(wal.rename(provider.root / "other"))
    else:
        data = bytearray(wal.read_bytes())
        if damage == "truncated":
            del data[-1]
        elif damage == "foreign_cluster":
            data[24] ^= 1
        else:
            data[-1] ^= 1
        wal.write_bytes(data)
        if damage != "changed_bytes":
            export.write_text(json.dumps(row | {"expected": {NAME: sha(data)}}))
    with pytest.raises(backups.BackupError):
        provider.evidence("project")


@pytest.mark.parametrize("failure", ["timeout", "error", "rotation", "clock"])
def test_verification_is_bounded_and_requires_an_unchanged_current_export(archive, failure, monkeypatch):
    provider, export, row = archive
    if failure in ("timeout", "error"):
        program = "sleep 10" if failure == "timeout" else "echo private >&2; exit 1"
        (provider.pg_bin / "pg_verifybackup").write_text("#!/bin/sh\n" + program + "\n")
        started = time.monotonic()
        with pytest.raises(
            backups.BackupError, match="timed out" if failure == "timeout" else "PostgreSQL"
        ) as ex:
            replace(provider, timeout=0.5 if failure == "timeout" else 4).evidence("project")
        assert time.monotonic() - started < 5 and "private" not in str(ex.value)
        return

    def verify(*args):
        if failure == "rotation":
            export.write_text(json.dumps(row | {"target": "0/100310"}))
        else:
            monkeypatch.setattr(backups.time, "time", lambda: row["observed_at"] + 61)

    monkeypatch.setattr(backups, "_tool", verify)
    if failure == "rotation":
        with pytest.raises(backups.BackupError):
            provider.evidence("project")
    else:
        assert provider.evidence("project") == []
