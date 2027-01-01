"""One approved, compare-and-set workspace edit per attempt with durable reconciliation."""

from difflib import unified_diff

from ..hub_build import authorize_source
from . import development, workspace
from .catalog import record, service
from .identity import digest, require
from .jobs import check


def plan_diff(before, after):
    lines = []
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) == after.get(path):
            continue
        left = before.get(path, b"").decode().splitlines(keepends=True)
        right = after.get(path, b"").decode().splitlines(keepends=True)
        lines.extend(
            unified_diff(
                left,
                right,
                "a/" + path if path in before else "/dev/null",
                "b/" + path if path in after else "/dev/null",
            )
        )
    return "".join(lines)


class Editor:
    """The workspace adapter must enforce generation and expected-tree comparison atomically."""

    project = staticmethod(development.project)

    def __init__(self, database, session, model, build, grant_reader):
        self.database = database
        self.session = session
        self.model = model
        self.build = build
        self.grant_reader = grant_reader

    def authority(self, op):
        grant = self.grant_reader(op)
        bound = authorize_source(grant["source"], grant, repair=True)
        with self.database.connect() as db, db.transaction():
            check(db, op)
            row = record(db, op["project_id"], "tasks", op["intent"]["task_id"])
            svc = service(db, op["project_id"], op["service_id"])
            source = svc["source"]
            require(
                row["run_id"] == op["id"]
                and row["status"] == "running"
                and row["service_id"] == op["service_id"]
                and row["environment_id"] == op["environment_id"]
                and row["branch_id"] == op["intent"]["branch_id"]
                and row["budget"] > 0
                and digest(row["plan"]) == op["intent"]["plan_digest"]
                and bound["project_id"] == row["project_id"]
                and bound["service"] == svc["name"]
                and bound["repo"] == source["repo"]
                and bound["directory"] == source["path"]
                and bound["branch"] == source["branch"],
                409,
                "changed",
                "Workspace or reviewed plan changed",
            )
        return row, bound

    def apply(self, op, guard):
        guard()
        row, bound = self.authority(op)
        before = self.session.read(op)
        old = workspace.tree_digest(before)
        with self.database.connect() as db, db.transaction():
            check(db, op)
            instructions = development.step(db, op, "edit", can_apply=self.model.in_scope)
        guard()
        changes = self.model.propose(row["plan"], dict(before), instructions)
        after = workspace.propose(
            before,
            changes,
            repo=self.session.repo,
            authorized_repo=bound["repo"],
            root=bound["directory"],
            plan_approved=True,
            remaining=row["budget"],
            expected=old,
        )
        new = workspace.tree_digest(after)
        delta = plan_diff(before, after)
        require(delta, 409, "empty", "No reviewable change")
        _, current = self.authority(op)
        require(bound == current, 409, "changed", "Source authorization changed")
        with self.database.connect() as db, db.transaction():
            check(db, op)
            require(
                db.execute(
                    """INSERT INTO hub_agent_write VALUES (%s,'edit',%s,%s,'pending')
                 ON CONFLICT DO NOTHING RETURNING operation_id""",
                    (op["id"], old, new),
                ).fetchone(),
                409,
                "uncertain",
                "Resolve prior write",
            )
        guard()
        try:
            self.session.compare_and_set(op, old, after)
        except (ConnectionError, TimeoutError):
            pass
        guard()
        observed = self.session.read(op)
        require(
            workspace.write_status(observed, old, new, dispatched=True) == "confirmed",
            409,
            "uncertain",
            "Inspect workspace",
        )
        return self.confirm(op, observed, delta, bound, guard)

    def confirm(self, op, observed, delta, bound, guard):
        guard()
        _, current = self.authority(op)
        require(bound == current)
        built = self.build(op, dict(observed))
        require(built["tree_sha256"] == workspace.tree_digest(observed))
        manifest = {k: built[k] for k in ("image", "tests", "services", "migrations", "tree_sha256")}
        manifest.update(
            source=bound,
            files=workspace.tree(observed),
            repo=bound["repo"],
            branch=bound["branch"],
            base_sha=self.session.base_sha,
            diff=delta,
        )
        with self.database.connect() as db, db.transaction():
            check(db, op)
            require(
                db.execute(
                    """UPDATE hub_agent_write SET status='confirmed'
                WHERE operation_id=%s AND step_id='edit' AND after_digest=%s RETURNING operation_id""",
                    (op["id"], manifest["tree_sha256"]),
                ).fetchone()
            )
        return {
            "operation_id": op["id"],
            "digest": op["digest"],
            "generation": op["generation"],
            "external_id": manifest["tree_sha256"],
            "manifest": manifest,
        }

    def lookup(self, op):
        _, bound = self.authority(op)
        with self.database.connect() as db:
            intent = db.execute(
                "SELECT * FROM hub_agent_write WHERE operation_id=%s AND step_id='edit'", (op["id"],)
            ).fetchone()
        if not intent:
            return None
        actual = self.session.read(op)
        old = intent["before_digest"]
        if workspace.write_status(actual, old, intent["after_digest"], dispatched=True) != "confirmed":
            return None
        before = self.session.read_tree(op, old)
        require(workspace.tree_digest(before) == old)
        return self.confirm(op, actual, plan_diff(before, actual), bound, lambda: self.authority(op))
