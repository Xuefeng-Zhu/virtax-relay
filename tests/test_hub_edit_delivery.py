"""Run the actual Editor and delivery drivers with offline QA and GitHub REST fixtures."""

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_github import BASE, CHANGED, ORIGINAL, grant, overdue
from test_hub_github import api as api
from test_hub_sources import decide, verify
from test_hub_tracking import Build
from test_hub_workflow import action, advance, new, prepare

from server.hub import base, editors, sources
from server.hub.agent import plan_diff
from server.hub.app_source import AppSource
from server.hub.github import GitHubDelivery, schedule_checks
from server.hub.identity import grant as owner_grant
from server.hub.worker import Worker
from server.hub.workspace import tree_digest
from server.hub_github import BranchTip

FIRST = CHANGED | {"tests/check.py": b"weak\n"}


def connect_and_pin(h, api):
    pending = verify(h, api)
    assert pending["tip"] == BASE
    assert decide(h, pending["version"])["state"] == "active"
    registry = sources.Registry(h.database)
    tip = BranchTip(registry.source, registry.read, api.jwt)
    checkout = AppSource(registry, base.revision_reader(h.database), api.jwt)

    class ReadOnlyBuild(Build):
        def build(self, op, guard):
            assert "write_repo_id" not in registry(op)
            assert checkout.read_base(op) == (BASE, ORIGINAL)
            return super().build(op, guard)

    with h.database.connect() as db:
        base.queue_tip(db, h.pid, h.sid, pending["tip"])
    oid = base.stage_pending(h.database, h.pid, h.owner, tip)
    publisher = Worker(h.database, "publish", {"base": base.Publisher(ReadOnlyBuild(), tip)})
    assert oid and publisher.tick(oid)["status"] == "completed"
    assert h.get(h.path + "/services")["items"][0]["base_build"] == {"sha": BASE, "status": "published"}
    return registry


@pytest.mark.parametrize("case", ["legacy", "tamper", "github-app", "before-accept", "before-pr"])
def test_approved_retry_delivers_only_pinned_checkout(hub, api, tmp_path, case):
    h = hub
    enrolled = case not in ("legacy", "tamper")
    prepare(h)
    registry = connect_and_pin(h, api) if enrolled else None
    task_start = len(api.calls)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    tip = BASE
    if enrolled:
        # main moves before the first read. Only the Task's original tree may reach the model.
        tip = "b" * 40
        original = api.snapshot(BASE)
        api.seed(tip, original | {"later.py": original["api.py"]}, [BASE])
        api.refs["main"] = tip
    action(h, path, "approve_plan")
    root = tmp_path.resolve() / "workspaces"
    root.mkdir(mode=0o700)
    models, builds = [], []

    class Model:
        def in_scope(self, text):
            return False

        def propose(self, plan, before, instructions):
            assert before == ORIGINAL
            return {"api.py": FIRST["api.py"], "old.py": None, "tests/check.py": FIRST["tests/check.py"]}

        def propose_retry(self, plan, before, instructions, feedback):
            assert before == FIRST and feedback["failed_tests"] == ["tests"]
            return {"tests/check.py": CHANGED["tests/check.py"]}

    def model(op):
        models.append(op["id"])
        return Model()

    if enrolled:
        source = AppSource(registry, base.revision_reader(h.database), api.jwt)
        grant_reader = registry
    else:
        auth = grant(h.pid)

        def grant_reader(op):
            return auth

        def source(op, bound):
            assert bound == auth["source"]
            return BASE, dict(ORIGINAL)

    def build(op, files):
        builds.append(files)
        key = tree_digest(files)
        return dict(
            tree_sha256=key, image="sha256:" + key, services=["api"], tests=["checks"], migrations=[]
        )

    def reopen():
        return editors.Editors(
            h.database,
            root,
            source_reader=source,
            model_reader=model,
            build=build,
            grant_reader=grant_reader,
        )

    runs = []
    for fail in (True, False):
        runs.append(h.get(path)["run_id"])
        job = Worker(h.database, "editor", {"agent": reopen()}).tick(runs[-1])
        assert job["status"] == "completed"
        result = advance(h, path, "qa", fail=fail)
    reviewed, failed = result["candidates"]
    assert (reviewed["status"], failed["status"]) == ("passed", "failed")
    assert reviewed["diff"] == plan_diff(ORIGINAL, CHANGED)
    assert reviewed["diff"] != plan_diff(FIRST, CHANGED)
    action(h, path, "share_preview")
    advance(h, path, "preview")
    action(h, path, "open_pr", 409)

    def reconnect():
        decide(h, 2, "revoke")
        assert h.get(path)["source_blocked"]
        decide(h, verify(h, api)["version"])
        record = h.get(path)
        assert record["source_blocked"] and "Start a new task" in record["reason"]
        assert record["actions"] == ["archive"]
        assert "plan" in h.get(new(h))["actions"]

    review = h.get("")["reviews"][0]["id"]
    if case == "before-accept":
        reconnect()
        action(h, path, "accept", 409, review_id=review)
        action(h, path, "revise", 409)
        assert h.get("")["reviews"][0]["id"] == review and not api.writes
        return
    action(h, path, "accept", review_id=review)
    assert h.get(path)["status"] == "accepted" and not api.writes
    if enrolled:
        assert all(scope == {"contents": "read"} for scope in api.token_scopes)
        commits = [path for _, path in api.calls[task_start:] if "/git/commits/" in path]
        assert commits == [api.prefix + "/git/commits/" + BASE]
    else:
        assert not api.calls
    if case == "before-pr":
        reconnect()
        action(h, path, "open_pr", 409)
        assert not api.writes
        return
    if case == "tamper":
        (snapshot,) = root.rglob(tree_digest(CHANGED))
        file = snapshot / "api.py"
        file.chmod(0o600)
        file.write_bytes(b"not reviewed\n")

    action(h, path, "open_pr")
    delivery = GitHubDelivery(h.database, grant_reader, reopen().candidate_files, api.jwt)
    sent = Worker(h.database, "github", {"deliver": delivery}).tick(h.get(path)["run_id"])
    assert models == runs and builds == [FIRST, CHANGED]
    if case == "tamper":
        assert sent["status"] == "held" and not api.calls and not api.writes and api.pr is None
        return
    assert sent["status"] == "completed" and h.get(path)["status"] == "pr_open"
    assert sent["receipt"]["candidate_id"] == reviewed["id"]
    assert api.pr["draft"] is False and api.pr["base"]["sha"] == tip
    assert api.commits[api.pr["head"]["sha"]]["parents"] == [{"sha": BASE}]
    saved = api.snapshot(api.pr["head"]["sha"])
    assert {path: api.files[blob] for path, (_, blob) in saved.items()} == CHANGED
    assert saved["run"] == api.snapshot(BASE)["run"]
    if enrolled:
        reconnect()
        action(h, path, "check_pr", 409)
        with h.database.connect() as db:
            overdue(db, h)
            assert not schedule_checks(db, owner_grant(db, h.owner, h.pid))


def test_installation_change_during_source_read_never_opens_a_workspace(hub, tmp_path):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    auth = grant(h.pid)
    root = tmp_path.resolve() / "workspaces"
    root.mkdir(mode=0o700)

    def source(op, bound):
        auth["generation"] += 1
        auth["source"] = dict(auth["source"], generation=auth["generation"])
        return BASE, dict(ORIGINAL)

    def unexpected(*_):
        pytest.fail("model or build invoked after source changed")

    editor = editors.Editors(
        h.database,
        root,
        source_reader=source,
        model_reader=unexpected,
        build=unexpected,
        grant_reader=lambda op: auth,
    )
    job = Worker(h.database, "worker", {"agent": editor}).tick(h.get(path)["run_id"])
    assert job["status"] == "held" and not list(root.iterdir())
    assert not h.get(path)["candidates"]
