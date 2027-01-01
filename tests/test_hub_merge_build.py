"""A merge may produce a verified image. Only a separate human review may release it."""

import pytest
from test_hub_base_inputs import approve
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_github import BASE, ORIGINAL, approved_task, grant
from test_hub_github import api as api
from test_hub_project_build import Compiler
from test_hub_workflow import action

from server.hub import merge_build, operator, sources
from server.hub.app_source import AppSource
from server.hub.github import GitHubDelivery
from server.hub.identity import digest
from server.hub.identity import grant as owner_grant
from server.hub.worker import Worker

FILES = ORIGINAL | {"api.py": b"change\n"}


def build_request(h, task_id):
    args = operator._parser().parse_args(
        ["--project", h.pid, "--actor", h.owner, "build-merge", "--task", task_id]
    )
    with h.database.connect() as db, db.transaction():
        return operator._execute(db, args, None)


def merge(h, api, *, closed=False, auto=True, files=FILES, prior=ORIGINAL, transition=None):
    approve(h, h.sid, "api", BASE)
    auth = grant(h.pid)
    path = approved_task(h, auth, files, prior)
    driver = GitHubDelivery(
        h.database,
        sources.Registry(h.database),
        lambda *_: files,
        lambda: "offline-jwt",
        build_merged=auto,
    )
    worker = Worker(h.database, "github", {"deliver": driver})
    assert worker.tick(h.get(path)["run_id"])["status"] == "completed"
    assert h.get(path)["status"] == "pr_open"
    head = api.pr["head"]["sha"]
    if transition:
        transition()
    else:
        api.seed("b" * 40, api.snapshot(BASE), [api.pr["merge_commit_sha"]])
        api.refs["main"] = "b" * 40
    merged = api.pr["merge_commit_sha"]
    api.pr.update(
        state="closed", merged=not closed, merged_at=None if closed else "2027-01-01T00:00:00Z"
    )
    del api.refs[api.pr["head"]["ref"]]
    later = api.refs["main"]
    action(h, path, "check_pr")
    result = worker.tick(h.get(path)["run_id"])
    assert result["status"] == "completed"
    assert h.get(path)["status"] == ("pr_closed" if closed else "merged")
    assert h.get(h.path + "/deployments")["items"] == []
    with h.database.connect() as db:
        builds = db.execute(
            "SELECT * FROM hub_operation WHERE project_id=%s AND kind='build'", (h.pid,)
        ).fetchall()
        if closed or not auto:
            assert not builds
            return path.split("/")[-1], merged
        (job,) = builds
        assert job["intent"]["commit_sha"] == merged and merged not in (head, later)
        assert (
            db.execute(
                "SELECT commit_sha FROM hub_base_refresh WHERE project_id=%s", (h.pid,)
            ).fetchone()["commit_sha"]
            == later
        )
    return job, merged


def report(op, release, guard):
    guard()
    return dict(
        operation_id=op["id"],
        commit_sha=op["intent"]["commit_sha"],
        revision_digest=digest(release),
        repair=op["intent"]["repair"],
        passed=True,
        isolated=True,
        production_access=False,
        evidence=digest(["test", release]),
    )


def builder(h, checks=report):
    reader = AppSource(sources.Registry(h.database), None, lambda: "offline-jwt")
    return merge_build.MergeBuild(h.database, reader.read_merge, Compiler(), checks)


def dispatch(h, driver):
    return Worker(h.database, "merged", {"build": driver})


def test_merge_pending_and_closed_pr_never_stage(hub, api):
    h = hub
    tid, _ = merge(h, api, closed=True)
    with pytest.raises(merge_build.Problem):
        build_request(h, tid)


@pytest.mark.parametrize(
    "case", ["normal", "lost", "gate", "source", "moved", "evidence", "pre_dispatch", "journal"]
)
def test_only_one_approved_image_can_advance(hub, api, case):
    h = hub
    job, sha = merge(h, api)
    assert build_request(h, job["intent"]["task_id"])["operation_id"] == job["id"]
    before = len(api.writes)
    driver = builder(h)
    worker = dispatch(h, driver)
    if case == "lost":
        apply = driver.apply

        def lose(*args):
            apply(*args)
            raise TimeoutError

        driver.apply = lose
        assert worker.tick(job["id"])["status"] == "held"
        count = len(api.calls)
        receipt = worker.reconcile(h.pid, job["id"])
        assert len(api.calls) == count
    else:
        result = worker.tick(job["id"])
        assert result["status"] == "completed"
        receipt = result["receipt"]
    assert len(api.writes) == before and api.token_scopes[-1] == {"contents": "read"}
    assert driver.compiler.inspect(receipt["artifact"]["key"])["inputs"]["commit"] == sha
    assert worker.tick(job["id"]) is None
    with h.database.connect() as db, db.transaction():
        (d,) = db.execute("SELECT * FROM hub_deployment WHERE project_id=%s", (h.pid,)).fetchall()
        assert d["status"] == "review" and d["approval"] is None
        assert d["binding"]["merge"]["commit_sha"] == sha

        def spec(rid):
            return db.execute("SELECT manifest FROM hub_revision WHERE id=%s", (rid,)).fetchone()[
                "manifest"
            ]["services"]

        old, new = spec(d["from_version"]), spec(d["revision_id"])
        assert {k for k in old if old[k] != new[k]} == {"api"}
        assert old["api"] | {"image": receipt["artifact"]["image"]} == new["api"]
        assert not db.execute(
            "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (h.eid,)
        ).fetchone()
        assert not db.execute(
            "SELECT 1 FROM hub_operation WHERE project_id=%s AND kind='deploy'", (h.pid,)
        ).fetchone()
    url = h.path + "/deployments/" + d["id"]
    assert any(sha in text for text in h.get(url)["evidence"])
    review = next(x for x in h.get("")["reviews"] if x["kind"] == "deployment")
    with h.database.connect() as db, db.transaction():
        if case == "gate":
            db.execute(
                "UPDATE hub_feature SET epoch=epoch+1 WHERE project_id=%s AND feature='release'",
                (h.pid,),
            )
        if case == "moved":
            db.execute("UPDATE hub_environment SET generation=generation+1 WHERE id=%s", (h.eid,))
        if case == "source":
            sources.decide(db, owner_grant(db, h.owner, h.pid), h.sid, "revoke", 2)
        if case == "evidence":
            db.execute(
                "UPDATE hub_operation SET receipt=jsonb_set(receipt,'{passed}','false') WHERE id=%s",
                (job["id"],),
            )
        if case == "journal":
            db.execute(
                "DELETE FROM hub_external_state WHERE project_id=%s AND scope=%s",
                (h.pid, "merge-build/" + job["id"]),
            )
    stale = case in {"source", "moved", "gate", "evidence", "journal"}
    action(
        h, url, "approve_deployment", 409 if stale else 200, environment_id=h.eid, review_id=review["id"]
    )
    with h.database.connect() as db, db.transaction():
        writes = db.execute(
            "SELECT * FROM hub_production_write WHERE environment_id=%s", (h.eid,)
        ).fetchall()
        assert len(writes) == int(not stale)
        if case == "pre_dispatch":
            sources.decide(db, owner_grant(db, h.owner, h.pid), h.sid, "revoke", 2)
    if case == "pre_dispatch":
        assert worker.runner.claim("ship", ["deploy"], writes[0]["operation_id"]) is None
        assert h.get(url)["status"] == "review"
    if case == "normal":
        lease = worker.runner.claim("ship", ["deploy"], writes[0]["operation_id"])
        assert worker.runner.guard(lease)["intent"]["binding"]["merge"]["commit_sha"] == sha


@pytest.mark.parametrize("case", ["failed", "wrong_sha", "unbound", "unsafe", "wrong_case"])
def test_unsafe_or_failing_regression_never_stages(hub, api, case):
    h = hub
    tid, sha = merge(h, api, auto=False)
    job = build_request(h, tid)

    def checks(*args):
        values = dict(
            failed=dict(passed=False),
            wrong_sha=dict(commit_sha=BASE),
            unbound=dict(revision_digest=digest("other")),
            unsafe=dict(production_access=True),
            wrong_case=dict(repair={"case_digest": "other"}),
        )
        return report(*args) | values[case]

    result = dispatch(h, builder(h, checks)).tick(job["operation_id"])
    if case == "failed":
        assert result["receipt"]["passed"] is False
    else:
        assert result["status"] == "held"
    assert h.get(h.path + "/deployments")["items"] == []
