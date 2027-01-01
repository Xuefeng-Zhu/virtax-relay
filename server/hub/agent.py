"""One approved, compare-and-set workspace edit per attempt with durable reconciliation."""

from difflib import unified_diff

from psycopg.types.json import Jsonb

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
        source = "a/" + path if path in before else "/dev/null"
        target = "b/" + path if path in after else "/dev/null"
        if not left and not right:
            lines.extend([f"--- {source}\n", f"+++ {target}\n"])
        for line in unified_diff(left, right, source, target):
            lines.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(lines)


def authority(database, grant_reader, op):
    grant = grant_reader(op)
    bound = authorize_source(grant["source"], grant, repair=True)
    with database.connect() as db, db.transaction():
        check(db, op)
        row = record(db, op["project_id"], "tasks", op["intent"]["task_id"])
        svc = service(db, op["project_id"], op["service_id"])
        source = svc["source"]
        require(
            op["kind"] == "agent"
            and row["run_id"] == op["id"]
            and row["status"] == "running"
            and row["service_id"] == op["service_id"]
            and row["environment_id"] == op["environment_id"]
            and row["branch_id"] == op["intent"]["branch_id"]
            and row["budget"] > 0
            and row["budget"] == op["intent"]["budget"]
            and row["before_point"] == op["intent"]["before_point"]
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
        return authority(self.database, self.grant_reader, op)

    def feedback(self, op, task):
        """A retry receives only the failing candidate's verified check flags."""
        failed = op["intent"].get("failed")
        if not failed:
            return None
        with self.database.connect() as db, db.transaction():
            item = development.candidate(db, task)
            report = item["report"]
            require(
                item["id"] == failed
                and item["status"] == "failed"
                and item["project_id"] == op["project_id"]
                and report["passed"] is False
                and item["digest"] == digest(item["manifest"]) == report["digest"]
                and task["before_point"] == item["source_point"] == report["source_point"],
                409,
                "retry",
                "QA feedback changed",
            )
        flags = {k: report.get(k) is True for k in development.QA_CHECKS}
        return dict(flags, failed_tests=[k for k, v in flags.items() if not v])

    def _base(self, op, before):
        if hasattr(self.session, "base_files"):
            return self.session.base_files(op)
        # Older sessions expose trees by digest. The first edit on this branch
        # is the review baseline, even after subsequent QA retries.
        with self.database.connect() as db:
            first = db.execute(
                """SELECT w.before_digest FROM hub_agent_write w JOIN hub_operation o ON o.id=w.operation_id
                WHERE o.project_id=%s AND o.environment_id=%s AND o.service_id=%s AND w.step_id='edit'
                AND o.intent->>'task_id'=%s AND o.intent->>'branch_id'=%s AND o.intent->>'before_point'=%s
                ORDER BY o.created_at,o.id LIMIT 1""",
                (
                    op["project_id"],
                    op["environment_id"],
                    op["service_id"],
                    op["intent"]["task_id"],
                    op["intent"]["branch_id"],
                    op["intent"]["before_point"],
                ),
            ).fetchone()
        if not first or workspace.tree_digest(before) == first["before_digest"]:
            return before
        files = self.session.read_tree(op, first["before_digest"])
        require(workspace.tree_digest(files) == first["before_digest"])
        return files

    def apply(self, op, guard):
        guard()
        row, bound = self.authority(op)
        require(self.session.repo == bound["repo"], 409, "source", "Workspace repository changed")
        before = self.session.read(op)
        old = workspace.tree_digest(before)
        baseline = self._base(op, before)
        feedback = self.feedback(op, row)
        if bound["directory"] != ".":
            require(
                all(
                    path.startswith(bound["directory"] + "/") for path in before.keys() | baseline.keys()
                ),
                409,
                "scope",
                "Checkout contains files outside the selected directory",
            )
        with self.database.connect() as db, db.transaction():
            check(db, op)
            instructions = development.step(db, op, "edit", can_apply=self.model.in_scope)
        guard()
        if feedback and hasattr(self.model, "propose_retry"):
            changes = self.model.propose_retry(row["plan"], dict(before), instructions, feedback)
        else:
            changes = self.model.propose(row["plan"], dict(before), instructions)
        try:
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
        except workspace.Unchanged:
            after = before
        new = workspace.tree_digest(after)
        delta = plan_diff(baseline, after)
        _, current = self.authority(op)
        require(bound == current, 409, "changed", "Source authorization changed")
        guard()
        with self.database.connect() as db, db.transaction():
            check(db, op)
            if (
                old == new
                or not delta
                or db.execute(
                    """SELECT 1 FROM hub_candidate WHERE project_id=%s AND task_id=%s AND source_point=%s
                AND manifest->>'tree_sha256'=%s AND manifest->>'base_sha'=%s AND manifest->>'repo'=%s""",
                    (
                        op["project_id"],
                        row["id"],
                        row["before_point"],
                        new,
                        self.session.base_sha,
                        bound["repo"],
                    ),
                ).fetchone()
            ):
                return dict(
                    operation_id=op["id"],
                    generation=op["generation"],
                    digest=op["digest"],
                    external_id="unchanged/" + op["id"],
                    stopped="repeated_patch",
                )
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
        # Reserve the build once. A failed worker must inspect that exact build
        # before attempting to publish a candidate, never issue a second build.
        scope = (op["project_id"], "agent-build/" + op["id"])
        binding = digest(
            [op["digest"], bound, self.session.base_sha, workspace.tree_digest(observed), delta]
        )
        with self.database.connect() as db, db.transaction():
            check(db, op)
            reserved = db.execute(
                """INSERT INTO hub_external_state(project_id,scope,state)
                VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING version""",
                (*scope, Jsonb({"binding": binding})),
            ).fetchone()
            state = db.execute(
                "SELECT state FROM hub_external_state WHERE project_id=%s AND scope=%s", scope
            ).fetchone()["state"]
            require(state["binding"] == binding, 409, "changed", "Build inputs changed")
        guard()
        if reserved:
            built = self.build(op, dict(observed))
        elif "built" in state:
            built = state["built"]
        elif hasattr(self.build, "lookup"):
            built = self.build.lookup(op)
        else:
            return None
        if built is None:
            return None
        require(built["tree_sha256"] == workspace.tree_digest(observed))
        manifest = {k: built[k] for k in ("image", "tests", "services", "migrations", "tree_sha256")}
        guard()
        _, current = self.authority(op)
        require(
            current == bound and workspace.tree_digest(self.session.read(op)) == manifest["tree_sha256"]
        )
        with self.database.connect() as db, db.transaction():
            check(db, op)
            require(
                db.execute(
                    """UPDATE hub_external_state SET state=%s,version=version+1
                WHERE project_id=%s AND scope=%s AND state->>'binding'=%s
                AND (NOT state ? 'built' OR state->'built'=%s) RETURNING version""",
                    (Jsonb(dict(binding=binding, built=manifest)), *scope, binding, Jsonb(manifest)),
                ).fetchone(),
                409,
                "changed",
                "Build receipt changed",
            )
            require(
                db.execute(
                    """UPDATE hub_agent_write SET status='confirmed'
                WHERE operation_id=%s AND step_id='edit' AND after_digest=%s RETURNING operation_id""",
                    (op["id"], manifest["tree_sha256"]),
                ).fetchone()
            )
        manifest.update(
            source=bound,
            files=workspace.tree(observed),
            repo=bound["repo"],
            branch=bound["branch"],
            base_sha=self.session.base_sha,
            diff=delta,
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
        require(self.session.repo == bound["repo"])
        return self.confirm(
            op, actual, plan_diff(self._base(op, before), actual), bound, lambda: self.authority(op)
        )
