"""Run the actual Editor and delivery drivers with offline QA and GitHub REST fixtures."""

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_github import BASE, CHANGED, ORIGINAL, grant
from test_hub_github import api as api
from test_hub_workflow import action, advance, new, prepare

from server.hub import editors
from server.hub.agent import plan_diff
from server.hub.github import GitHubDelivery
from server.hub.worker import Worker
from server.hub.workspace import tree_digest

FIRST = CHANGED | {"tests/check.py": b"weak\n"}


@pytest.mark.parametrize("tamper", [False, True])
def test_approved_retry_delivers_only_pinned_checkout(hub, api, tmp_path, tamper):
    h = hub
    prepare(h)
    path = new(h)
    action(h, path, "plan")
    advance(h, path, "fork")
    action(h, path, "approve_plan")
    auth = grant(h.pid)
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
            grant_reader=lambda op: auth,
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
    action(h, path, "accept", review_id=h.get("")["reviews"][0]["id"])
    assert h.get(path)["status"] == "accepted" and not api.calls
    if tamper:
        (snapshot,) = root.rglob(tree_digest(CHANGED))
        file = snapshot / "api.py"
        file.chmod(0o600)
        file.write_bytes(b"not reviewed\n")

    action(h, path, "open_pr")
    delivery = GitHubDelivery(
        h.database, lambda op: auth, reopen().candidate_files, lambda: "offline-jwt"
    )
    sent = Worker(h.database, "github", {"deliver": delivery}).tick(h.get(path)["run_id"])
    assert models == runs and builds == [FIRST, CHANGED]
    if tamper:
        assert sent["status"] == "held" and not api.calls and not api.writes and api.pr is None
        return
    assert sent["status"] == "completed" and h.get(path)["status"] == "pr_open"
    assert sent["receipt"]["candidate_id"] == reviewed["id"]
    assert api.pr["draft"] is False and api.pr["base"]["sha"] == BASE
    saved = api.snapshot(api.pr["head"]["sha"])
    assert {path: api.files[blob] for path, (_, blob) in saved.items()} == CHANGED
    assert saved["run"] == api.snapshot(BASE)["run"]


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
