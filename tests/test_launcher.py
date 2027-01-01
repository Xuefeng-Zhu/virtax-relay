"""Exercise the private launcher using disposable, socket-only databases."""

import errno
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from server.db import DB
from server.local import postgres


def test_private_socket_ignores_connection_overrides(tmp_path, monkeypatch):
    overrides = {
        "PGHOST": str(tmp_path / "unused"),
        "PGHOSTADDR": "not-an-ip",
        "PGPORT": "53121",
        "PGSERVICE": "nonexistent-relay-service",
        "PGSERVICEFILE": str(tmp_path / "absent"),
        "PGOPTIONS": "-c default_transaction_read_only=on",
    }
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    with postgres(tmp_path) as url:
        with psycopg.connect(url) as db:
            assert db.execute("SELECT inet_server_addr(), current_user").fetchone() == (None, "relay")
            assert db.execute("SHOW listen_addresses").fetchone() == ("",)
            assert db.execute("SHOW transaction_read_only").fetchone() == ("off",)
        with pytest.raises(RuntimeError, match="already has a controller"), postgres(tmp_path):
            pytest.fail("A second controller obtained the same data directory")
    assert {key: os.environ.get(key) for key in overrides} == overrides


def test_new_server_stops_if_verification_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("PGSERVICE", "restore-after-error")
    with patch.object(psycopg, "connect", side_effect=psycopg.OperationalError("probe")) as probe:
        with pytest.raises(psycopg.OperationalError, match="probe"), postgres(tmp_path):
            pytest.fail("Unverified cluster was used")
    assert not (tmp_path / "pg/postmaster.pid").exists()
    assert not Path(conninfo_to_dict(probe.call_args.args[0])["host"]).exists()
    assert os.environ["PGSERVICE"] == "restore-after-error"


def test_abandoned_private_postgres(tmp_path):
    script = """
import os, sys
from pathlib import Path
import psycopg
from server.local import postgres
with postgres(Path(sys.argv[1])) as url:
    with psycopg.connect(url) as db:
        db.execute("CREATE TABLE trial AS SELECT 42 AS value")
    os._exit(0)
"""
    subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path)], check=True)
    with patch.object(psycopg, "connect", side_effect=psycopg.OperationalError("probe")):
        with pytest.raises(psycopg.OperationalError, match="probe"), postgres(tmp_path):
            pytest.fail("Unverified cluster was adopted")
    assert (tmp_path / "pg/postmaster.pid").exists()
    with postgres(tmp_path) as url:
        with psycopg.connect(url) as db:
            assert db.execute("SELECT value FROM trial").fetchone() == (42,)
    assert not (tmp_path / "pg/postmaster.pid").exists()


def test_lock_symlink_never_truncates_an_existing_file(tmp_path):
    target = tmp_path / "existing"
    target.write_text("preserve")
    (tmp_path / "controller.lock").symlink_to(target)
    with pytest.raises(OSError) as raised, postgres(tmp_path):
        pytest.fail("Symlink was followed")
    assert raised.value.errno == errno.ELOOP
    assert target.read_text() == "preserve" and not (tmp_path / "pg").exists()


def test_private_root_symlink_never_initializes_elsewhere(tmp_path):
    destination = tmp_path / "destination"
    destination.mkdir()
    link = tmp_path / "shortcut"
    link.symlink_to(destination)
    with pytest.raises(RuntimeError, match="untrusted Relay"), postgres(link):
        pytest.fail("Cluster initialized outside its directory")
    assert not list(destination.iterdir())


@pytest.mark.parametrize("name", ["pg", "postgres.log"])
def test_refuse_linked_cluster_paths(tmp_path, name):
    (tmp_path / name).symlink_to(tmp_path / "elsewhere")
    with pytest.raises(RuntimeError, match="linked PostgreSQL"), postgres(tmp_path):
        pytest.fail("Unexpected cluster redirection")
    assert not (tmp_path / "elsewhere").exists()


def test_relaunch_migrates_older_branches_and_preserves_existing_lock(tmp_path):
    lock = tmp_path / "controller.lock"
    lock.write_text("old unlocked file")
    with postgres(tmp_path) as url:
        DB(url).migrate()
        with psycopg.connect(url) as db:
            # Reconstruct the pre-hibernation shape of a populated private ledger.
            db.execute("""
                ALTER TABLE branches DROP COLUMN phase, ALTER COLUMN worker_id SET NOT NULL;
                ALTER TABLE operations DROP COLUMN allocation;
                INSERT INTO runs(id, provider) VALUES ('run', 'emulator');
                INSERT INTO operations(id, run_id, request_key, kind, params, status)
                    VALUES ('op', 'run', 'old-start', 'start', '{}', 'succeeded');
                INSERT INTO resources(id, run_id, operation_id, kind)
                    VALUES ('vm', 'run', 'op', 'machine');
                INSERT INTO branches(id, run_id, name, machine_id, worker_id, state)
                    VALUES ('main', 'run', 'main', 'vm', 'worker', '{}');
            """)
    with postgres(tmp_path) as url:
        database = DB(url)
        database.migrate()
        database.migrate()
        with psycopg.connect(url) as db:
            assert db.execute("SELECT worker_id, phase FROM branches").fetchone() == (
                "worker",
                "running",
            )
            assert db.execute("SELECT allocation FROM operations").fetchone() == (None,)
            db.execute("UPDATE branches SET phase='hibernated', worker_id=NULL")
    assert lock.read_text() == "old unlocked file"


def test_native_config_checked_before_database(monkeypatch, capsys):
    from server import __main__ as cli

    monkeypatch.delenv("RELAY_DATABASE_URL", raising=False)
    monkeypatch.delenv("VIRTAX_API_KEY", raising=False)
    monkeypatch.delenv("VIRTAX_API", raising=False)
    monkeypatch.setattr(sys, "argv", ["demo", "--native"])
    with patch.object(cli, "postgres") as db, pytest.raises(SystemExit) as exit:
        cli.main()
    assert exit.value.code == 2
    db.assert_not_called()
    assert "Native mode requires HTTPS VIRTAX_API" in capsys.readouterr().err
