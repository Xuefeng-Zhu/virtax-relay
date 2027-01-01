"""No database or GitHub requests. Exercise CLI dispatch and local file handling."""

import json
import os
import sys
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from server.hub import source_operator as cli

ARGS = ["--project", "p", "--actor", "owner", "--service", "s"]
VERIFY = ["verify", "--installation", "17", "--repository", "42", "--jwt-file"]
URL = "private-ledger-url"
JWT = "offline-jwt"
STATUS = dict(
    state="verified",
    version=3,
    checked_at=datetime(2026, 1, 2, tzinfo=UTC),
    expires_at="2026-01-03T00:00:00+00:00",
    tip="a" * 40,
)


@pytest.fixture
def service(monkeypatch):
    row = STATUS | dict(token=JWT, database_url=URL, repository_id=42)
    sources = SimpleNamespace(
        **{key: Mock(return_value=row) for key in ("verify", "public_status", "revoke")}
    )
    monkeypatch.setitem(sys.modules, "server.hub.sources", sources)
    db = SimpleNamespace(transaction=nullcontext)
    database = SimpleNamespace(connect=lambda: nullcontext(db))
    monkeypatch.delenv("RELAY_DATABASE_URL", raising=False)
    monkeypatch.setattr(cli, "connect", Mock(return_value=nullcontext(URL)))
    monkeypatch.setattr(cli, "DB", Mock(return_value=database))
    monkeypatch.setattr(cli, "migrate", Mock())
    monkeypatch.setattr(cli, "grant", Mock(return_value="access"))
    return sources, database, db


@pytest.fixture
def secret(tmp_path):
    path = tmp_path.resolve() / "short-lived.jwt"
    path.write_text(JWT + "\n")
    path.chmod(0o600)
    return path


def test_verify_as_owner_with_explicit_ledger(service, secret, monkeypatch, capsys):
    sources, database, db = service
    monkeypatch.setenv("RELAY_DATABASE_URL", URL)
    assert cli.main(ARGS + ["--attach-cloud-ledger"] + VERIFY + [str(secret)]) == 0
    cli.migrate.assert_called_once_with(database, attached=True)
    cli.grant.assert_called_once_with(db, "owner", "p", "owner")
    call = sources.verify.call_args
    assert call.args == (database, "access", "s")
    assert call.kwargs["installation_id"] == 17 and call.kwargs["repo_id"] == 42
    assert call.kwargs["app_jwt"]() == JWT
    out, err = capsys.readouterr()
    assert not err and json.loads(out) == dict(STATUS, checked_at=STATUS["checked_at"].isoformat())


@pytest.mark.parametrize("command", [["status"], ["revoke", "--version", "3"]])
def test_status_and_revoke_require_owner_but_no_jwt(service, command, capsys):
    sources, database, db = service
    assert cli.main(ARGS + command) == 0
    cli.grant.assert_called_once_with(db, "owner", "p", "owner")
    cli.migrate.assert_called_once_with(database, attached=False)
    if command[0] == "status":
        sources.public_status.assert_called_once_with(db, "access", "s")
    else:
        sources.revoke.assert_called_once_with(db, "access", "s", 3)
    sources.verify.assert_not_called()
    out, err = capsys.readouterr()
    assert not err and set(json.loads(out)) == set(STATUS) and URL not in out and JWT not in out


@pytest.mark.parametrize(
    "case", ["mode", "owner", "link", "ancestor", "hardlink", "fifo", "empty", "lines", "size"]
)
def test_unsafe_jwt_is_rejected_without_disclosing_path(service, secret, case, monkeypatch, capsys):
    path = secret.with_name("other.jwt")
    if case == "link":
        path.symlink_to(secret)
    elif case == "ancestor":
        path.symlink_to(secret.parent, target_is_directory=True)
        path = path / secret.name
    elif case == "hardlink":
        os.link(secret, path)
    elif case == "fifo":
        os.mkfifo(path, 0o600)
    else:
        path = secret
        if case == "mode":
            path.chmod(0o640)
        elif case == "owner":
            monkeypatch.setattr(os, "geteuid", lambda: -1)
        else:
            path.write_text({"lines": JWT + "\nextra", "empty": "", "size": "x" * 16385}[case])
    assert cli.main(ARGS + VERIFY + [str(path)]) == 1
    service[0].verify.assert_not_called()
    out, err = capsys.readouterr()
    assert not out and "0600" in err and str(path) not in err and JWT not in err


@pytest.mark.parametrize("where", ["grant", "provider", "database"])
def test_no_driver_details_in_errors(service, secret, where, capsys):
    target = {"grant": cli.grant, "provider": service[0].verify, "database": cli.migrate}[where]
    target.side_effect = ValueError(f"{URL} {JWT}")
    assert cli.main(ARGS + VERIFY + [str(secret)]) == 1
    if where != "provider":
        service[0].verify.assert_not_called()
    out, err = capsys.readouterr()
    assert not out and err and URL not in err and JWT not in err


def test_nested_credentials_cannot_leak_through_allowlisted_fields(service, capsys):
    service[0].public_status.return_value = STATUS | {"tip": {"token": JWT}}
    assert cli.main(ARGS + ["status"]) == 1
    out, err = capsys.readouterr()
    assert not out and err and JWT not in err


@pytest.mark.parametrize(
    "args", [["--attach-cloud-ledger", "status"], ["revoke", "--version", "0"], [JWT]]
)
def test_invalid_command_never_opens_database(service, args, capsys):
    assert cli.main(ARGS + args) == 1
    cli.connect.assert_not_called()
    out, err = capsys.readouterr()
    assert not out and err and JWT not in err
