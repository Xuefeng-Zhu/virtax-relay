"""Route agent and accepted delivery operations to the same private Task checkout."""

import os
from pathlib import Path

from psycopg.types.json import Jsonb

from ..hub_build import authorize_source
from . import agent, workspace
from .checkout import Checkout
from .github import approved
from .identity import digest, require
from .jobs import check, operation
from .lifecycle import point as load_point


class Editors:
    """One driver per worker. Only the first approved edit reads the immutable source Point."""

    project = staticmethod(agent.Editor.project)

    def __init__(
        self, database, root, *, source_reader, model_reader, build, grant_reader, sync_reader=None
    ):
        self.database = database
        self.root = Path(root).absolute()
        info = self.root.lstat()
        require(
            self.root.is_dir()
            and self.root.resolve() == self.root
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            409,
            "checkout",
            "A private workspace directory is required",
        )
        self.source_reader = source_reader
        self.sync_reader = sync_reader
        self.model_reader = model_reader
        self.build = build
        self.grant_reader = grant_reader

    def _authorize(self, op):
        with self.database.connect() as db, db.transaction():
            current = operation(db, op["project_id"], op["id"])
            require(
                current == op and current["status"] in ("running", "held"),
                409,
                "operation",
                "Workspace operation changed",
            )
            check(db, current)

    def _open(self, op, source, point, *, initialize=False, guard=None):
        pid, intent = op["project_id"], op["intent"]
        scope = (
            pid,
            op["environment_id"],
            op["generation"],
            op["service_id"],
            intent["task_id"],
            intent["branch_id"],
        )
        key = digest([*scope[:2], *scope[3:], point])
        params = (pid, "checkout/" + key)
        self._authorize(op)
        with self.database.connect() as db:
            pinned = db.execute(
                "SELECT state FROM hub_external_state WHERE project_id=%s AND scope=%s", params
            ).fetchone()
        if pinned:
            state = pinned["state"]
            require(state["source"] == source, 409, "source", "Task source changed")
        else:
            require(
                initialize and guard and not intent.get("failed"),
                409,
                "checkout",
                "Missing task checkout",
            )
            guard()
            sha, files = self.source_reader(op, dict(source))
            with self.database.connect() as db:
                snapshot = load_point(db, pid, point)
            initial = files
            if "base_point" in snapshot["manifest"]:
                require(self.sync_reader is not None, 409, "sync", "Missing synchronized workspace")
                guard()
                initial = self.sync_reader(op, point)
                require(
                    workspace.tree_digest(initial) == snapshot["manifest"]["tree"],
                    409,
                    "sync",
                    "Synchronized workspace changed",
                )
            require(
                source["directory"] == "."
                or all(
                    path.startswith(source["directory"] + "/") for path in files.keys() | initial.keys()
                ),
                409,
                "scope",
                "Source outside service path",
            )
            state = {"source": source, "base_sha": sha, "tree": workspace.tree_digest(files)}

        def authorize(current):
            grant = self.grant_reader(current)
            require(
                authorize_source(grant["source"], grant, repair=True) == source,
                409,
                "source",
                "Repository grant changed during checkout",
            )
            self._authorize(current)

        session = Checkout(
            self.root / key,
            repo=source["repo"],
            base_sha=state["base_sha"],
            scope=scope,
            authorize=authorize,
        )
        if not pinned:
            guard()
            authorize(op)
            require(session.initialize(files, initial=initial) == state["tree"])
            guard()
            with self.database.connect() as db, db.transaction():
                check(db, op)
                require(
                    db.execute(
                        """INSERT INTO hub_external_state(project_id,scope,state)
                    VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING version""",
                        (*params, Jsonb(state)),
                    ).fetchone(),
                    409,
                    "checkout",
                    "Concurrent initialization",
                )
        session.resume(op, state["tree"])
        return session

    def _editor(self, op, guard=None):
        row, source = agent.authority(self.database, self.grant_reader, op)
        session = self._open(op, source, row["before_point"], initialize=guard is not None, guard=guard)
        model = self.model_reader(op) if guard else None

        def pinned_grant(current):
            grant = self.grant_reader(current)
            require(grant["source"] == source, 409, "source", "Task source changed")
            return grant

        return agent.Editor(self.database, session, model, self.build, pinned_grant)

    def apply(self, op, guard):
        return self._editor(op, guard).apply(op, guard)

    def lookup(self, op):
        return self._editor(op).lookup(op)

    def candidate_files(self, op, candidate):
        """GitHubDelivery files_reader. Never reconstruct missing bytes from a moving branch."""
        provider = self.grant_reader(op)
        with self.database.connect() as db, db.transaction():
            item, _, decision = approved(db, op, provider)
            require(candidate == item)
        session = self._open(op, decision["source"], item["source_point"])
        files = session.candidate_files(op, item)
        require(agent.plan_diff(session.base_files(op), files) == item["manifest"]["diff"])
        return files
