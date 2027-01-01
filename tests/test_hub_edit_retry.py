"""Real local checkout, process protocol and Hub ledger. Build and QA are controlled."""

import sys

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import action, advance, new, prepare

from durable.engine import UnknownOutcome
from server.hub.agent import Editor, plan_diff
from server.hub.checkout import Checkout
from server.hub.jobs import Runner, check
from server.hub.model import Model
from server.hub.workspace import tree_digest
from server.hub_build import source_for

BASE = {"api.py": b"old", "internal.bin": b"\xffprivate"}
FIRST = BASE | {"api.py": b"fixed", "db/02.sql": b"migration", "tests/refund.py": b"weak"}
SECOND = FIRST | {"tests/refund.py": b"regression"}
PROGRAM = """
import json, sys
request = json.load(sys.stdin)
assert request["plan"] == "Reproduce and update refund" and request["instructions"] == []
first = {"api.py": "fixed", "db/02.sql": "migration", "tests/refund.py": "weak"}
if "feedback" not in request:
    assert request["files"] == {"api.py": "old", "db/02.sql": None, "tests/refund.py": None}
    changes = first
else:
    assert request["files"] == first
    assert request["feedback"] == {
        "original_reproduced": True, "postgres": True, "redis": True, "worker": True,
        "page": True, "migration": True, "tests": False, "failed_tests": ["tests"],
    }
    changes = {"tests/refund.py": "regression"}
print(json.dumps({"changes": changes}))
"""


class Build:
    def __init__(self, loss):
        self.loss = loss
        self.calls, self.lookups, self.results = [], [], {}

    def __call__(self, op, files):
        key = op["id"]
        self.calls.append((key, files))
        assert key not in self.results
        self.results[key] = dict(
            tree_sha256=tree_digest(files),
            image="sha256:" + tree_digest(files),
            migrations=["db/02.sql"],
            tests=["tests/refund.py"],
            services=["api"],
        )
        if self.loss == "provider" and len(self.calls) == 1:
            raise TimeoutError("provider reply lost")
        return self.results[key]

    def lookup(self, op):
        self.lookups.append(op["id"])
        return self.results[op["id"]]


class LoseJournalReply(Editor):
    def apply(self, op, guard):
        super().apply(op, guard)
        raise TimeoutError("reply lost after build journal commit")


@pytest.mark.parametrize("loss", ["provider", "journal"])
def test_reconcile_build_then_retry_only_failed_checks(hub, tmp_path, loss):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    runner = Runner(h.database)
    first = runner.claim("edit", ["agent"], h.get(path)["run_id"])
    op = runner.guard(first)
    source = source_for("api", h.pid, 1, 1)
    grant = dict(
        source=source,
        project_id=h.pid,
        active=True,
        installation_id=1,
        generation=1,
        write_repo_id=source["repo_id"],
        repositories=[{k: source[k] for k in ("repo_id", "repo", "branch", "directory")}],
    )
    scope = (
        h.pid,
        op["environment_id"],
        op["generation"],
        h.sid,
        op["intent"]["task_id"],
        op["intent"]["branch_id"],
    )
    build = Build(loss)

    def authorize(current):
        with h.database.connect() as db, db.transaction():
            check(db, current)

    def editor(cls=Editor):
        checkout = Checkout(
            tmp_path.resolve() / "branch",
            repo=source["repo"],
            base_sha="a" * 40,
            scope=scope,
            authorize=authorize,
        )
        model = Model(
            (sys.executable, "-I", "-c", PROGRAM),
            allowed_paths={"api.py", "db/02.sql", "tests/refund.py"},
            in_scope=lambda _: False,
        )
        return cls(h.database, checkout, model, build, lambda _: grant)

    driver = editor(LoseJournalReply if loss == "journal" else Editor)
    driver.session.initialize(BASE)
    with pytest.raises(UnknownOutcome) as held:
        runner.execute(first, driver)
    assert isinstance(held.value.__cause__, TimeoutError)
    assert not h.get(path)["candidates"]
    assert build.calls == [(first.run_id, FIRST)] and not build.lookups

    # A new worker reopens the existing checkout and reconciles the same edit.
    runner = Runner(h.database)
    resumed = editor()
    receipt = runner.reconcile(h.pid, first.run_id, resumed)
    assert receipt["manifest"]["tree_sha256"] == tree_digest(FIRST)
    assert runner.reconcile(h.pid, first.run_id, resumed) == receipt
    assert build.lookups == ([first.run_id] if loss == "provider" else [])
    failed = advance(h, path, "qa", fail=True)
    assert failed["status"] == "running" and failed["candidates"][0]["status"] == "failed"
    second = runner.claim("retry", ["agent"], failed["run_id"])
    retry = runner.guard(second)
    assert retry["intent"]["failed"] == failed["candidates"][0]["id"]
    assert resumed.session.read(retry) == FIRST and resumed.session.base_files(retry) == BASE
    result = runner.execute(second, resumed)
    assert build.calls == [(first.run_id, FIRST), (second.run_id, SECOND)]
    assert build.lookups == ([first.run_id] if loss == "provider" else [])
    assert result["manifest"]["tree_sha256"] == tree_digest(SECOND)
    task = advance(h, path, "qa")
    assert [c["status"] for c in task["candidates"]] == ["passed", "failed"]
    delta = task["candidates"][0]["diff"]
    assert delta == plan_diff(BASE, SECOND)
    assert all(text in delta for text in ("+fixed", "+migration", "+regression"))
    assert "weak" not in delta and "internal.bin" not in delta


def test_review_diff_keeps_unterminated_lines_separate():
    assert plan_diff({"a": b"old"}, {"a": b"new"}) == (
        "--- a/a\n+++ b/a\n@@ -1 +1 @@\n"
        "-old\n\\ No newline at end of file\n"
        "+new\n\\ No newline at end of file\n"
    )


@pytest.mark.parametrize("versions", [("a", "a"), ("a", "b", "a"), ("a", "original")])
def test_repeated_tree_stops_before_writing_or_building(hub, tmp_path, versions):
    from test_hub_github import grant

    from server.hub.editors import Editors
    from server.hub.worker import Worker

    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    auth = grant(h.pid)
    builds = Build(None)
    proposals = iter(versions)
    reads = []

    class Proposer:
        def in_scope(self, text):
            return False

        def propose(self, plan, before, instructions):
            return {"app": next(proposals).encode()}

    def source(op, binding):
        reads.append(op["id"])
        return "a" * 40, {"app": b"original"}

    root = tmp_path.resolve() / "workspaces"
    root.mkdir(mode=0o700)
    driver = Editors(
        h.database,
        root,
        source_reader=source,
        model_reader=lambda op: Proposer(),
        build=builds,
        grant_reader=lambda op: auth,
    )
    worker = Worker(h.database, "agent", {"agent": driver})
    for _ in versions[:-1]:
        assert worker.tick(h.get(path)["run_id"])["status"] == "completed"
        assert advance(h, path, "qa", fail=True)["status"] == "running"
    last = h.get(path)["run_id"]
    receipt = worker.tick(last)["receipt"]
    assert receipt["stopped"] == "repeated_patch"
    task = h.get(path)
    assert task["status"] == "failed" and "Repeated" in task["reason"]
    assert len(reads) == 1 and len(builds.calls) == len(task["candidates"]) == len(versions) - 1
    assert worker.tick() is None
    with h.database.connect() as db:
        assert not db.execute("SELECT 1 FROM hub_agent_write WHERE operation_id=%s", (last,)).fetchone()
