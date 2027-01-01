"""Trusted local operator commands for one Hub service's GitHub App binding."""

import argparse
import json
import os
import re
import stat
import sys
from datetime import datetime
from pathlib import Path

from ..db import DB
from .identity import grant
from .manage import connect
from .store import migrate


class _Usage(ValueError):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse can echo invalid arguments, including a pasted credential.
        raise _Usage("Invalid command. See --help.")


def _positive(value):
    number = int(value)
    if not 0 < number < 2**63:
        raise ValueError
    return number


def _parse(argv):
    parser = _Parser(prog="python -m server.hub.source_operator", allow_abbrev=False)
    for name in ("project", "actor", "service"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--attach-cloud-ledger", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify", allow_abbrev=False)
    verify.add_argument("--installation", required=True, type=_positive)
    verify.add_argument("--repository", required=True, type=_positive)
    verify.add_argument("--jwt-file", required=True, type=Path)
    commands.add_parser("status")
    revoke = commands.add_parser("revoke", allow_abbrev=False)
    revoke.add_argument("--version", required=True, type=_positive)
    return parser.parse_args(argv)


def _jwt(path):
    # Pin each ancestor by descriptor. Never follow links or block on a FIFO.
    path = path.absolute()
    try:
        if ".." in path.parts:
            raise ValueError
        fd = os.open("/", os.O_DIRECTORY | os.O_RDONLY)
        try:
            for part in path.parts[1:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            token_fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)
        try:
            info = os.fstat(token_fd)
            if not (
                stat.S_ISREG(info.st_mode)
                and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_uid == os.geteuid()
                and info.st_nlink == 1
                and 0 < info.st_size <= 16384
            ):
                raise ValueError
            raw = os.read(token_fd, 16385)
        finally:
            os.close(token_fd)
        if len(raw) != info.st_size or not re.fullmatch(rb"[A-Za-z0-9_.-]+\r?\n?", raw):
            raise ValueError
        return raw.rstrip().decode("ascii")
    except (OSError, ValueError):
        raise _Usage("Expected a private 0600 file containing one App JWT.") from None


def _execute(database, args):
    from .sources import public_status, revoke, verify

    with database.connect() as db, db.transaction():
        access = grant(db, args.actor, args.project, "owner")
        if args.command == "status":
            return public_status(db, access, args.service)
        if args.command == "revoke":
            return revoke(db, access, args.service, args.version)
    # No database locks during provider I/O. The verifier rechecks the grant.
    token = _jwt(args.jwt_file)
    return verify(
        database,
        access,
        args.service,
        installation_id=args.installation,
        repo_id=args.repository,
        app_jwt=lambda: token,
    )


def _public(row):
    result = {
        key: row[key] for key in ("state", "version", "checked_at", "expires_at", "tip") if key in row
    }
    if not (
        re.fullmatch("[a-z][a-z_]{0,47}", result["state"])
        and type(result["version"]) is int
        and result["version"] >= 0
        and (result.get("tip") is None or re.fullmatch("[a-f0-9]{40}", result["tip"]))
    ):
        raise ValueError
    for key in ("checked_at", "expires_at"):
        if result.get(key) is not None:
            value = result[key]
            result[key] = (
                value if isinstance(value, datetime) else datetime.fromisoformat(value)
            ).isoformat()
    return result


def main(argv=None):
    try:
        args = _parse(argv)
        if args.attach_cloud_ledger and not os.getenv("RELAY_DATABASE_URL", "").strip():
            raise _Usage("Attached mode requires an explicit RELAY_DATABASE_URL.")
        with connect() as url:
            database = DB(url)
            migrate(database, attached=args.attach_cloud_ledger)
            result = _public(_execute(database, args))
        print(json.dumps(result, sort_keys=True))
        return 0
    except _Usage as exc:
        print(f"error: {exc}", file=sys.stderr)
    except Exception:
        print("error: source operation failed", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
