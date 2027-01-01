"""In-process Hub API for a single private Northwind trial. No network listener."""

import os
import stat
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from server.db import DB
from server.hub.api import BASE, create_app
from server.hub.identity import issue
from server.local import postgres


class Hub:
    def __init__(self, database, client):
        self.database, self.client = database, client
        with database.connect() as db, db.transaction():
            self.owner, self.workspace, self.token = issue(db, "owner")
            self.user, _, self.dev = issue(db, "developer", "developer", self.workspace)
        self.pid = self.post("/projects", {"name": "Northwind", "workspace_id": self.workspace})["id"]
        self.path = "/projects/" + self.pid
        self.member("developer")
        # Project metadata only. No GitHub installation or source grant is created.
        self.sid = self.post(
            self.path + "/services",
            {
                "name": "api",
                "kind": "app",
                "source": {"type": "github", "repo": "Xuefeng-Zhu/relay-lab-northwind-api"},
            },
        )["id"]
        self.eid = self.get(self.path + "/environments")["items"][0]["id"]

    def member(self, role):
        return self.post(self.path + "/members", {"actor_id": self.user, "role": role})

    def _request(self, method, path, token, status, *, key=None, body=None):
        headers = {"Authorization": "Bearer " + (self.token if token is None else token)}
        if method == "POST":
            headers["Idempotency-Key"] = key or str(uuid4())
        response = self.client.request(method, BASE + path, headers=headers, json=body)
        if response.status_code != status:
            raise RuntimeError(f"Hub {method} expected HTTP {status}, received {response.status_code}")
        try:
            return response.json()
        except ValueError:
            raise RuntimeError("Expected a JSON response from the Hub") from None

    def get(self, path, token=None, status=200):
        return self._request("GET", path, token, status)

    def post(self, path, body, token=None, *, key=None, status=200):
        return self._request("POST", path, token, status, key=key, body=body)


@contextmanager
def controller(directory: Path, *, preview=None):
    """Keep the stopped ledger for this trial. Never adopt an existing database."""
    if not directory.is_absolute():
        raise ValueError("Expected an absolute trial directory")
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("Expected a private trial directory")
    ledger = directory / "ledger"
    ledger.mkdir(mode=0o700)
    with postgres(ledger) as url:
        database = DB(url)
        # create_app performs the dedicated Hub migration once.
        client = TestClient(
            create_app(database, preview=preview),
            base_url=preview.control_origin if preview else "http://testserver",
            raise_server_exceptions=False,
            follow_redirects=False,
        )
        with closing(client), client:
            yield Hub(database, client)
