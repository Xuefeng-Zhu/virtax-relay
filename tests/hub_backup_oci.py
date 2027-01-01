"""Explicit local Docker drill. Uses only the already installed PG17 image and private tmpfs."""

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_telemetry import ingest, read
from test_hub_workflow import release

from scripts.hub_host_docker import local_endpoint
from server.hub import telemetry
from server.hub.backup_evidence import BackupError, BackupEvidence
from server.hub_build import PG
from server.hub_protection import recovery_segments

EXPORT = r"""
set -eu
cd /tmp
mkdir base wal
initdb -D data --auth-local=trust --auth-host=reject --wal-segsize=1 >/dev/null
cat >>data/postgresql.conf <<'PG'
listen_addresses = ''
unix_socket_directories = '/tmp'
archive_mode = on
archive_command = 'cp %p /tmp/wal/%f'
PG
pg_ctl -D data -l pg.log -w start >/dev/null
export PGHOST=/tmp
sql() { psql -X -v ON_ERROR_STOP=1 -d postgres -Atqc "$1"; }
sql 'CREATE TABLE orders(id int primary key); INSERT INTO orders VALUES(1105)'
pg_basebackup -D base -X none --checkpoint=fast --manifest-checksums=SHA256
sql 'INSERT INTO orders VALUES(1106)'
target=$(sql "SELECT pg_create_restore_point('demo')")
sql 'SELECT pg_switch_wal()' >/dev/null
last=$(sql "SELECT pg_walfile_name('$target')")
i=0
until test -f "data/pg_wal/archive_status/$last.done"; do
    i=$((i+1))
    test "$i" -lt 100
    sleep 0.1
done
sql "SELECT json_build_object('system_id',(pg_control_system()).system_identifier::text,'timeline',(pg_control_checkpoint()).timeline_id,'segment_bytes',pg_size_bytes(current_setting('wal_segment_size')),'target','$target','observed_at',floor(extract(epoch from clock_timestamp()))::bigint)" > provider.json
pg_ctl -D data -m fast -w stop >/dev/null
sha256sum base/backup_manifest wal/???????????????????????? > checksums
tar cf - base wal checksums provider.json
"""


def backup(root, scope):
    docker = [
        shutil.which("docker"),
        "--host",
        local_endpoint(),
        "run",
        "--pull=never",
        "--rm",
        "--network",
        "none",
        "--read-only",
    ]
    with tempfile.TemporaryFile() as archive:
        subprocess.run(
            [
                *docker,
                "-i",
                "--user",
                "postgres",
                "--tmpfs",
                "/tmp:rw,size=192m",
                "--entrypoint",
                "sh",
                PG,
                "-s",
            ],
            input=EXPORT.encode(),
            stdout=archive,
            check=True,
            timeout=45,
        )
        archive.seek(0)
        with tarfile.open(fileobj=archive) as data:
            data.extractall(root, filter="data")

    # The exporter computed these hashes before the archive crossed the boundary.
    raw = json.loads((root / "provider.json").read_bytes())
    checks = {
        path: checksum
        for line in (root / "checksums").read_text().splitlines()
        for checksum, path in [line.split()]
    }
    cluster = {k: raw[k] for k in ("system_id", "timeline", "segment_bytes")}
    manifest = json.loads((root / "base/backup_manifest").read_bytes())
    names = recovery_segments(manifest, **cluster, target=raw["target"])
    assert len(names) >= 2
    row = dict(
        scope,
        **raw,
        backup_sha256=checks["base/backup_manifest"],
        expected={name: checks["wal/" + name] for name in names},
    )
    (root / "evidence.json").write_text(json.dumps(row))

    # macOS has only embedded server binaries. Run the matching utilities with
    # the very same export mounted at the same path, read-only, without network.
    tools = root / "bin"
    tools.mkdir()
    for program in ("pg_verifybackup", "pg_waldump"):
        wrapper = tools / program
        argv = [
            *docker,
            "--mount",
            f"type=bind,source={root},target={root},readonly",
            "--entrypoint",
            program,
            PG,
        ]
        wrapper.write_text("#!/bin/sh\nexec " + shlex.join(argv) + ' "$@"\n')
        wrapper.chmod(0o700)
    return BackupEvidence(root=root, pg_bin=tools, **scope, **cluster), names


def test_archive(tmp_path):
    scope = dict(
        project_id="project", service_id="pg", revision_id="rev", generation=1, environment_id="env"
    )
    with tempfile.TemporaryDirectory(dir=tmp_path) as scratch:
        root = Path(scratch).resolve()
        provider, names = backup(root, scope)
        (event,) = provider.evidence("project")
        assert event["observed"] == event["expected"]
        detail = telemetry._project(
            "recovery", {k: v for k, v in event.items() if k not in telemetry.FIELDS}, "postgres"
        )
        assert detail["segments"] == len(names)
        print(json.dumps(dict(detail, observed_at=event["observed_at"], image=PG)))

        # A base file with changed bytes but intact manifest must fail real
        # PostgreSQL verification. Restore the exact bytes before testing WAL.
        config = root / "base/pg_hba.conf"
        data = config.read_bytes()
        config.write_bytes(b"!" + data[1:])
        with pytest.raises(BackupError, match="PostgreSQL"):
            provider.evidence("project")
        config.write_bytes(data)
        last = root / "wal" / names[-1]
        data = last.read_bytes()
        last.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        with pytest.raises(BackupError):
            provider.evidence("project")
        # Even a new digest of damaged post-backup WAL cannot establish a
        # readable recovery target. pg_verifybackup alone checks a shorter range.
        invalid = data[:100] + bytes([data[100] ^ 1]) + data[101:]
        last.write_bytes(invalid)
        export = root / "evidence.json"
        damaged = json.loads(export.read_bytes())
        damaged["expected"][last.name] = hashlib.sha256(invalid).hexdigest()
        export.write_text(json.dumps(damaged))
        with pytest.raises(BackupError, match="PostgreSQL"):
            provider.evidence("project")
        last.unlink()
        with pytest.raises(BackupError):
            provider.evidence("project")


def test_ledger(hub, tmp_path):
    h = hub
    pg = h.post(h.path + "/services", {"name": "pg", "kind": "postgres", "source": {"type": "managed"}})[
        "id"
    ]
    with h.database.connect() as db, db.transaction():
        rid = release(db, h, 42)
        db.execute("UPDATE hub_environment SET revision_id=%s,status='ready' WHERE id=%s", (rid, h.eid))
    scope = dict(project_id=h.pid, service_id=pg, revision_id=rid, generation=1, environment_id=h.eid)
    with tempfile.TemporaryDirectory(dir=tmp_path) as scratch:
        provider, names = backup(Path(scratch).resolve(), scope)
        cli = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "server.hub.collect",
                "--once",
                "--project",
                h.pid,
                "--actor",
                h.owner,
                "--environment",
                h.eid,
                "--generation",
                "1",
                "backup",
                "--revision",
                rid,
                "--service",
                pg,
                "--root",
                provider.root,
                "--pg-bin",
                provider.pg_bin,
                "--system-id",
                provider.system_id,
                "--timeline",
                str(provider.timeline),
                "--segment-bytes",
                str(provider.segment_bytes),
            ],
            env={**os.environ, "RELAY_DATABASE_URL": h.database.url},
            capture_output=True,
            text=True,
            timeout=45,
            check=True,
        )
        assert json.loads(cli.stdout) == dict(feed="backup", state="observed", batch_size=1)
        assert read(h, sid=pg)["recovery_indexes"] == 1
        stamp = json.loads((provider.root / "evidence.json").read_bytes())["observed_at"]
        ingest(h, provider.evidence(h.pid))
        result = read(h, sid=pg)
        assert result["recovery_indexes"] == 1
        assert result["recovery_at"] == stamp
        assert result["samples"][0]["detail"]["segments"] == len(names)
        assert all(
            field not in json.dumps(result) for field in ("system_id", "backup_sha256", "archive_sha256")
        )
