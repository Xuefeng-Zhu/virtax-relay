"""Offline identity administration. Never print a bearer token or include it in arguments."""

import argparse
import os
import secrets
from contextlib import nullcontext
from pathlib import Path

from ..db import DB
from ..local import ROOT, postgres
from .identity import issue, require, token_hash
from .store import migrate


def connect():
    url = os.getenv("RELAY_DATABASE_URL", "").strip()
    return nullcontext(url) if url else postgres(ROOT / ".local" / "hub")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--attach-cloud-ledger", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("issue")
    add.add_argument("--name", required=True)
    add.add_argument("--workspace-id")
    add.add_argument("--workspace-name", default="Relay")
    add.add_argument("--role", choices=["owner", "developer", "viewer"], default="owner")
    add.add_argument("--out", type=Path, required=True)
    for name in ("rotate", "disable"):
        action = sub.add_parser(name)
        action.add_argument("actor_id")
        if name == "rotate":
            action.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.attach_cloud_ledger and not os.getenv("RELAY_DATABASE_URL", "").strip():
        parser.error("Choose an explicit RELAY_DATABASE_URL to attach")
    with connect() as url:
        database = DB(url)
        migrate(database, attached=args.attach_cloud_ledger)
        with database.connect() as db, db.transaction():
            if args.command == "issue":
                actor, workspace, token = issue(
                    db, args.name, args.role, args.workspace_id, workspace_name=args.workspace_name
                )
            else:
                actor = args.actor_id
                token = secrets.token_urlsafe(32) if args.command == "rotate" else None
                workspace = require(
                    db.execute(
                        """UPDATE hub_actor SET version=version+1,token_digest=%s
                    WHERE id=%s RETURNING workspace_id""",
                        (token_hash(token) if token else None, actor),
                    ).fetchone()
                )["workspace_id"]
            if token:
                with os.fdopen(
                    os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
                ) as stream:
                    stream.write(token + "\n")
        print(f"Workspace {workspace} · Actor {actor} · {args.command}")


if __name__ == "__main__":
    main()
