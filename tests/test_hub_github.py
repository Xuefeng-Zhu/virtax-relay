"""Offline GitHub REST protocol and Hub ledger tests. Every GitHub request uses MockTransport."""

import base64
import copy
import json
from contextlib import closing

import httpx2 as httpx
import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workflow import Driver, action, advance, new, prepare

from server.github_wire import API_URL, AppWire
from server.hub.agent import plan_diff
from server.hub.github import GitHubDelivery, schedule_checks
from server.hub.identity import Problem, digest
from server.hub.identity import grant as owner_grant
from server.hub.jobs import Runner
from server.hub.lifecycle import enable
from server.hub.worker import Worker
from server.hub.workspace import WorkspaceError, tree
from server.hub_build import source_for
from server.hub_delivery import DeliveryError, Journal, apply, binding
from server.hub_github import HubWire, blob_id, merge_result

BASE = "a" * 40
ORIGINAL = {"api.py": b"old\n", "old.py": b"remove\n", "run": b"kept\n"}
CHANGED = {"api.py": b"patched\n", "tests/check.py": b"new\n", "run": b"kept\n"}


def grant(project="p", directory="."):
    source = source_for("api", project, 7, 1, directory=directory)
    return dict(
        source=source,
        active=True,
        project_id=project,
        generation=1,
        installation_id=7,
        repositories=[{k: source[k] for k in ("repo_id", "repo", "branch", "directory")}],
        write_repo_id=source["repo_id"],
    )


def scoped(files, directory):
    return dict(files) if directory == "." else {directory + "/" + k: v for k, v in files.items()}


def manifest(auth, files, old):
    source = auth["source"]
    mapping = tree(files)
    return dict(
        source=copy.deepcopy(source),
        base_sha=BASE,
        repo=source["repo"],
        branch="main",
        files=mapping,
        tree_sha256=digest(mapping),
        image="sha256:" + digest(mapping),
        services=["api"],
        tests=["checks"],
        migrations=[],
        diff=plan_diff(old, files),
    )


class Rest:
    @staticmethod
    def jwt():
        return "offline-jwt"

    def __init__(self, directory="."):
        source = grant()["source"]
        self.repo = dict(id=source["repo_id"], full_name=source["repo"], private=True)
        self.prefix = "/repos/" + source["repo"]
        self.installation = dict(total_count=1, repositories=[self.repo])
        self.token_scopes = []
        self.bad_permissions = None
        self.calls = []
        self.writes = []
        self.pr = None
        self.refs = {"main": BASE}
        self.commits = {}
        self.trees = {}
        self.files = {}
        self.hide = False
        self.lose = None
        self.hook = lambda *args: None
        self.raw_tree = scoped(ORIGINAL, directory)
        if directory != ".":
            self.raw_tree["outside"] = b"never alter"
        initial = {
            path: ("100755" if path.endswith("run") else "100644", blob_id(raw))
            for path, raw in self.raw_tree.items()
        }
        self.files.update({blob_id(v): v for v in self.raw_tree.values()})
        self.seed(BASE, initial)

    def seed(self, revision, files, parents=(), message="initial"):
        root = digest(files)[:40]
        self.trees[root] = dict(files)
        self.commits[revision] = dict(
            sha=revision, tree={"sha": root}, parents=[{"sha": p} for p in parents], message=message
        )

    def snapshot(self, revision):
        return self.trees[self.commits[revision]["tree"]["sha"]]

    def move(self, revision):
        parent = self.refs["main"]
        self.refs["main"] = revision
        self.seed(revision, self.snapshot(parent), [parent])
        self.pr["base"]["sha"] = revision
        self.preview()

    def preview(self):
        head = self.pr["head"]["sha"]
        base = self.pr["base"]["sha"]
        merge = digest([head, base])[:40]
        self.seed(merge, self.snapshot(head), [base, head])
        self.pr.update(mergeable=True, merge_commit_sha=merge)

    def __call__(self, req):
        assert req.url.host == "api.github.com" and req.url.scheme == "https"
        assert req.headers["X-GitHub-Api-Version"] == "2022-11-28"
        method, path = req.method, req.url.path
        data = json.loads(req.content) if req.content else None
        self.calls.append((method, path))
        self.hook(method, path)
        if path == "/app/installations/7/access_tokens":
            assert req.headers["Authorization"] == "Bearer offline-jwt"
            assert method == "POST" and data["repository_ids"] == [self.repo["id"]]
            self.token_scopes.append(data["permissions"])
            return httpx.Response(
                201,
                json=dict(
                    token="offline-installation",
                    expires_at="2099-01-01T00:00:00Z",
                    permissions=self.bad_permissions or data["permissions"] | {"metadata": "read"},
                ),
            )
        assert req.headers["Authorization"] == "Bearer offline-installation"
        if path == "/installation/repositories":
            assert method == "GET" and req.url.params["per_page"] == "2"
            return httpx.Response(200, json=self.installation)
        assert path.startswith(self.prefix + "/")
        route = path[len(self.prefix) :]
        if method == "GET":
            response = self.read(route, req.url.params)
            return httpx.Response(200 if response is not None else 404, json=response)
        assert self.token_scopes[-1] == {"contents": "write", "pull_requests": "write"}
        self.writes.append((method, route, data))
        response = self.mutate(route, method, data)
        if route == self.lose:
            self.hide = True
            raise httpx.ReadTimeout("simulated lost response")
        return httpx.Response(201, json=response)

    def read(self, route, params):
        if route == "/pulls":
            assert params["state"] == "all" and params["head"].startswith("Xuefeng-Zhu:relay/")
            if self.hide:
                raise httpx.ConnectError("temporary observation outage")
            return [self.pr] if self.pr else []
        if route.startswith("/pulls/") and route.split("/")[-1].isdigit():
            return self.pr
        if route.startswith("/git/ref/heads/"):
            ref = route.removeprefix("/git/ref/heads/")
            if ref in self.refs:
                return dict(ref="refs/heads/" + ref, object=dict(sha=self.refs[ref], type="commit"))
            return None
        if route.startswith("/git/commits/"):
            return self.commits[route.split("/")[-1]]
        if route.startswith("/git/trees/"):
            obj = route.split("/")[-1]
            assert params["recursive"] == "1"
            return dict(
                sha=obj,
                truncated=False,
                tree=[
                    dict(path=k, mode=m, type="blob", sha=v, size=len(self.files[v]))
                    for k, (m, v) in self.trees[obj].items()
                ],
            )
        if route.startswith("/git/blobs/"):
            oid = route.split("/")[-1]
            raw = self.files[oid]
            return dict(
                sha=oid, encoding="base64", size=len(raw), content=base64.b64encode(raw).decode()
            )
        if route.startswith("/contents/"):
            obj = self.snapshot(params["ref"])[route.removeprefix("/contents/")][1]
            raw = self.files[obj]
            return dict(
                type="file", encoding="base64", size=len(raw), content=base64.b64encode(raw).decode()
            )
        if route.startswith("/compare/"):
            return {"status": "ahead", "base_commit": {"sha": BASE}, "merge_base_commit": {"sha": BASE}}
        raise AssertionError(route)

    def mutate(self, route, method, data):
        if route == "/git/trees":
            assert method == "POST"
            files = dict(self.trees[data["base_tree"]])
            for change in data["tree"]:
                path = change["path"]
                if "sha" in change:
                    assert change["sha"] is None
                    del files[path]
                else:
                    raw = change["content"].encode()
                    self.files[blob_id(raw)] = raw
                    files[path] = (change["mode"], blob_id(raw))
            obj = digest(files)[:40]
            self.trees[obj] = files
            return {"sha": obj}
        if route == "/git/commits":
            assert method == "POST" and len(data["parents"]) == 1
            obj = digest(data)[:40]
            self.seed(obj, self.trees[data["tree"]], data["parents"], data["message"])
            return self.commits[obj]
        if route.startswith("/git/refs"):
            if method == "POST":
                branch = data["ref"].removeprefix("refs/heads/")
                assert branch not in self.refs
            else:
                assert method == "PATCH" and data["force"] is False
                branch = route.removeprefix("/git/refs/heads/")
                assert self.commits[data["sha"]]["parents"] == [{"sha": self.refs[branch]}]
            assert branch.startswith("relay/")
            self.refs[branch] = data["sha"]
            if self.pr:
                self.pr["head"]["sha"] = data["sha"]
                self.preview()
            return dict(ref="refs/heads/" + branch, object=dict(type="commit", sha=data["sha"]))
        if route == "/pulls":
            assert method == "POST" and data["draft"] is False and self.pr is None

            def ref(key):
                return dict(repo=dict(self.repo), ref=data[key], sha=self.refs[data[key]])

            self.pr = dict(
                data,
                number=18,
                head=ref("head"),
                base=ref("base"),
                state="open",
                merged=False,
                merged_at=None,
                html_url="https://github.com/" + self.repo["full_name"] + "/pull/18",
            )
            self.preview()
            return self.pr
        raise AssertionError("Unexpected mutation")


@pytest.fixture
def api(monkeypatch):
    server = Rest()
    constructor = AppWire.__init__

    def start(client, *args, **kwargs):
        constructor(client, *args, **kwargs)
        client._http.close()
        client._http = httpx.Client(base_url=API_URL, transport=httpx.MockTransport(server))

    monkeypatch.setattr(AppWire, "__init__", start)
    return server


def deliver(
    tmp_path,
    api,
    *,
    version=1,
    files=None,
    prior=None,
    change=None,
    grant_reader=None,
    writable=True,
    directory=".",
):
    auth = grant(directory=directory)
    auth.update(
        role="owner",
        actor_id="actor",
        member_version=1,
        service_version=1,
        actor_version=1,
        task_id="t",
        candidate_id=f"c{version}",
    )
    files = scoped(files or CHANGED, directory)
    initial = scoped(prior or ORIGINAL, directory)
    body = manifest(auth, files, initial)
    if change:
        change(body)
    report = {"passed": True}
    accepted = {k: auth[k] for k in ("actor_id", "member_version", "service_version", "actor_version")}
    accepted.update(digest=digest(body), report_digest=digest(report))
    candidate = dict(
        id=f"c{version}",
        task_id="t",
        version=version,
        manifest=body,
        report=report,
        digest=digest(body),
        accepted=accepted,
    )
    approval = binding(candidate, auth)
    check = grant_reader or (lambda: auth)

    def allowed():
        assert binding(candidate, check()) == approval

    with closing(
        HubWire(approval, body, lambda: "offline-jwt", allowed, lambda *args: None, writable=writable)
    ) as wire:
        return apply(Journal(tmp_path / "db"), candidate, approval, check, wire, files=files)


def test_multi_file_and_previously_reviewed_update(api, tmp_path):
    api.__init__("app")
    first = deliver(tmp_path, api, directory="app")
    assert first["status"] == "confirmed"
    obj = first["pr"]["head_sha"]
    saved = api.snapshot(obj)
    assert saved["outside"] == api.snapshot(BASE)["outside"]
    assert saved["app/run"][0] == "100755"
    assert "app/old.py" not in saved and "app/tests/check.py" in saved
    assert any(entry.get("sha", 42) is None for entry in api.writes[0][2]["tree"])
    updated = deliver(
        tmp_path, api, directory="app", version=2, files=CHANGED | {"api.py": b"v2"}, prior=CHANGED
    )
    assert updated["pr"]["parent"] == obj and updated["pr"]["number"] == first["pr"]["number"]
    assert [r for _, r, _ in api.writes].count("/pulls") == 1
    assert api.writes[-1][0] == "PATCH" and api.writes[-1][2]["force"] is False


@pytest.mark.parametrize(
    "case",
    ["extra-repo", "mismatch", "public", "permission", "missing-diff", "workflow", "stale-source"],
)
def test_scope_denied(api, tmp_path, case):
    options = {}
    if case == "extra-repo":
        api.installation["total_count"] = 2
    if case == "mismatch":
        api.installation["repositories"] = [api.repo | {"id": 111}]
    if case == "public":
        api.repo["private"] = False
    if case == "permission":
        api.bad_permissions = {"contents": "write", "pull_requests": "write", "actions": "write"}
    if case == "missing-diff":
        options["change"] = lambda body: body.update(diff="API only")
    if case == "workflow":
        options["files"] = CHANGED | {".github/workflows/release.yml": b"script"}
    if case == "stale-source":
        options["change"] = lambda body: body["source"].update(generation=9)
    with pytest.raises((DeliveryError, WorkspaceError)):
        deliver(tmp_path, api, **options)
    assert not api.writes


@pytest.mark.parametrize(
    "case",
    ["draft", "repo", "base", "ref", "fork", "url", "number", "commit", "unexpected-merge", "tree"],
)
def test_changed_provider_identity(api, tmp_path, case):
    result = deliver(tmp_path, api)
    old = len(api.writes)
    pr = api.pr
    if case == "draft":
        pr["draft"] = True
    if case == "repo":
        pr["base"]["repo"]["id"] = 99
    if case == "base":
        pr["base"]["ref"] = "other"
    if case == "ref":
        api.refs[pr["head"]["ref"]] = "7" * 40
    if case == "fork":
        pr["head"]["repo"]["full_name"] = "fork/example"
    if case == "url":
        pr["html_url"] = "https://example.invalid/"
    if case == "number":
        pr["number"] = 19
    if case == "commit":
        api.commits[result["pr"]["head_sha"]]["message"] = "external"
    if case == "unexpected-merge":
        pr["merged"] = True
    if case == "tree":
        api.commits[pr["merge_commit_sha"]]["parents"][0]["sha"] = "e" * 40
    with pytest.raises(DeliveryError):
        deliver(tmp_path, api, writable=False)
    assert len(api.writes) == old


def test_integration_requires_latest_base_and_dependencies(api, tmp_path):
    def current():
        return deliver(tmp_path, api, writable=False)["pr"]

    dependencies = {"worker": "17"}
    first = deliver(tmp_path, api)["pr"]
    for newer in ("c" * 40, "d" * 40):
        target = merge_result(first, dependencies, None)["target"]
        receipt = {"target": target, "passed": True}
        assert merge_result(first, dependencies, receipt) == dict(
            status="passed", target=target, required_check_verified=False
        )
        assert merge_result(first, {"worker": "18"}, receipt)["status"] == "pending"
        api.move(newer)
        first = current()
        assert merge_result(first, dependencies, receipt)["status"] == "pending"
    api.pr["mergeable"] = False
    assert merge_result(current(), dependencies, None)["status"] == "conflict"
    assert len(api.writes) == 4


def test_stale_old_target_stops_ref_update(api, tmp_path):
    def move(method, path):
        if method == "GET" and "/git/commits/" in path and len(api.writes) == 2:
            api.refs["main"] = "3" * 40

    api.hook = move
    with pytest.raises(DeliveryError):
        deliver(tmp_path, api)
    assert [r for _, r, _ in api.writes] == ["/git/trees", "/git/commits"] and set(api.refs) == {"main"}


def approved_task(h, auth, files=CHANGED, prior=ORIGINAL, *, revise=None, repair_path=None):
    if repair_path:
        path = repair_path
        assert h.get(path)["status"] == "running"
    elif revise:
        path = revise
        action(h, path, "revise")
    else:
        prepare(h)
        path = new(h)
        action(h, path, "plan")
        advance(h, path, "fork")
    if not repair_path:
        action(h, path, "approve_plan")

    class Candidate(Driver):
        def apply(self, op, guard):
            return super().apply(op, guard) | {"manifest": manifest(auth, files, prior)}

    runner = Runner(h.database)
    lease = runner.claim("agent", ["agent"], h.get(path)["run_id"])
    runner.execute(lease, Candidate(h))
    advance(h, path, "qa")
    if not repair_path:
        action(h, path, "share_preview")
    advance(h, path, "preview")
    action(h, path, "open_pr", 409)
    review = next(r for r in h.get("")["reviews"] if path.endswith("/" + r["target_id"]))
    action(h, path, "accept", review_id=review["id"])
    assert h.get(path)["status"] == "accepted"
    action(h, path, "open_pr")
    return path


def dispatcher(h, auth, files=CHANGED, reader=None):
    driver = GitHubDelivery(
        h.database,
        lambda op: auth,
        lambda op, candidate: dict(files),
        lambda: "offline-jwt",
        integration_reader=reader,
    )
    return Worker(h.database, "github", {"deliver": driver})


def overdue(db, h):
    db.execute(
        """UPDATE hub_task SET updated_at=clock_timestamp()-interval '2 days'
        WHERE project_id=%s AND status='pr_open'""",
        (h.pid,),
    )


@pytest.mark.parametrize("end", ["closed", "merged"])
def test_periodic_readback_coalesces_missed_checks_and_stops(hub, api, end):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)
    worker = dispatcher(h, auth)
    with h.database.connect() as db, db.transaction():
        access = owner_grant(db, h.owner, h.pid)
        assert schedule_checks(db, access) == []
    assert not api.calls
    assert worker.tick(h.get(path)["run_id"])["status"] == "completed"
    writes = list(api.writes)
    with h.database.connect() as db, db.transaction():
        assert schedule_checks(db, access) == []
        overdue(db, h)
    with h.database.connect() as db, db.transaction():
        db.execute("SELECT id FROM hub_task WHERE project_id=%s FOR UPDATE", (h.pid,))
        with h.database.connect() as racing, racing.transaction():
            assert schedule_checks(racing, access) == []
        (first,) = schedule_checks(db, access)
        assert schedule_checks(db, access) == []
    assert worker.tick(first)["receipt"]["state"] == "open"
    with h.database.connect() as db, db.transaction():
        assert schedule_checks(db, access) == []
        overdue(db, h)
        (second,) = schedule_checks(db, access)
        assert first != second
    api.pr.update(
        state="closed",
        merged=end == "merged",
        merged_at="2027-01-01T00:00:00Z" if end == "merged" else None,
    )
    del api.refs[api.pr["head"]["ref"]]
    assert worker.tick(second)["receipt"]["state"] == end
    assert h.get(path)["status"] == ("merged" if end == "merged" else "pr_closed")
    assert api.writes == writes
    assert api.token_scopes[-2:] == [{"contents": "read", "pull_requests": "read"}] * 2
    assert h.get(h.path + "/deployments")["items"] == []
    with h.database.connect() as db, db.transaction():
        db.execute("UPDATE hub_task SET updated_at=to_timestamp(0) WHERE project_id=%s", (h.pid,))
        assert schedule_checks(db, access) == []
        assert bool(
            db.execute("SELECT 1 FROM hub_base_refresh WHERE project_id=%s", (h.pid,)).fetchone()
        ) == (end == "merged")


def test_invalid_qa_is_skipped_by_periodic_checks(hub, api):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)
    task = h.get(path)
    assert dispatcher(h, auth).tick(task["run_id"])["status"] == "completed"
    with h.database.connect() as db:
        overdue(db, h)
        db.execute(
            "UPDATE hub_candidate SET report=report-'postgres' WHERE id=%s", (task["candidate_id"],)
        )
        assert schedule_checks(db, owner_grant(db, h.owner, h.pid)) == []
    assert h.get(path)["status"] == "pr_open"


def test_poll_requires_original_consent_enabled_gates_and_exact_pr(hub, api):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)
    oid = h.get(path)["run_id"]
    assert dispatcher(h, auth).tick(oid)["status"] == "completed"
    h.member("owner")
    with h.database.connect() as db, db.transaction():
        overdue(db, h)
        owner = owner_grant(db, h.owner, h.pid)
        assert schedule_checks(db, owner_grant(db, h.user, h.pid)) == []
        enable(db, owner, "pr", False, "maintenance")
        assert schedule_checks(db, owner) == []
        enable(db, owner, "pr", True, "test")
        db.execute(
            """UPDATE hub_operation SET receipt=jsonb_set(receipt,'{pr,number}','99')
            WHERE id=%s""",
            (oid,),
        )
        assert schedule_checks(db, owner) == []
        db.execute("UPDATE hub_actor SET token_digest=NULL WHERE id=%s", (h.owner,))
        with pytest.raises(Problem):
            schedule_checks(db, owner)
        assert (
            db.execute(
                "SELECT count(*) AS n FROM hub_operation WHERE project_id=%s AND kind='deliver'",
                (h.pid,),
            ).fetchone()["n"]
            == 1
        )


@pytest.mark.parametrize("end", ["closed", "merged"])
def test_durable_hub_apply_update_check(hub, api, end):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)
    assert not api.calls
    first = dispatcher(h, auth).tick(h.get(path)["run_id"])
    assert first["status"] == "completed" and h.get(path)["status"] == "pr_open"
    assert first["receipt"]["integration"]["status"] == "pending"
    files = CHANGED | {"api.py": b"second\n"}
    approved_task(h, auth, files, CHANGED, revise=path)
    second = dispatcher(h, auth, files).tick(h.get(path)["run_id"])
    assert (
        second["status"] == "completed"
        and second["receipt"]["pr"]["parent"] == first["receipt"]["pr"]["head_sha"]
    )
    assert second["receipt"]["url"] == first["receipt"]["url"]
    assert len(api.writes) == 7 and api.writes[-1][0] == "PATCH"
    api.pr.update(
        state="closed",
        merged=end == "merged",
        merged_at="2027-01-01T00:00:00Z" if end == "merged" else None,
    )
    del api.refs[api.pr["head"]["ref"]]
    action(h, path, "check_pr")
    checked = dispatcher(h, auth, files).tick(h.get(path)["run_id"])
    assert checked["status"] == "completed" and checked["receipt"]["state"] == end
    assert api.token_scopes[-1] == {"contents": "read", "pull_requests": "read"}
    assert len(api.writes) == 7 and h.get(path)["pr_status"] == end
    assert h.get(h.path + "/deployments")["items"] == []
    assert "offline-" not in json.dumps(checked)


@pytest.mark.parametrize("lost", ["/pulls", "/git/refs", "/git/commits"])
def test_held_operation_lookup_never_resends(hub, api, lost):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)
    oid = h.get(path)["run_id"]
    api.lose = lost
    assert dispatcher(h, auth).tick(oid)["status"] == "held"
    count = len(api.writes)
    api.hide = False
    result = dispatcher(h, auth).reconcile(h.pid, oid)
    if lost == "/pulls":
        assert result["state"] == "open" and h.get(path)["status"] == "pr_open"
    else:
        assert result is None and h.get(path)["status"] == "delivering"
        assert dispatcher(h, auth).reconcile(h.pid, oid) is None
    assert api.token_scopes[-1] == {"contents": "read", "pull_requests": "read"}
    assert len(api.writes) == count


@pytest.mark.parametrize(
    "damage", ["installation", "generation", "actor", "service", "candidate", "file", "revoked"]
)
def test_no_dispatch_without_current_consent(hub, api, damage):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)
    oid = h.get(path)["run_id"]
    files = dict(CHANGED)
    if damage == "installation":
        auth["source"]["installation_id"] = auth["installation_id"] = 44
    if damage == "generation":
        auth["source"]["generation"] = auth["generation"] = 9
    if damage == "actor":
        auth["actor_id"] = h.user
    if damage == "service":
        auth["service_version"] = 2
    if damage == "candidate":
        auth["candidate_id"] = "another"
    if damage == "file":
        files["api.py"] = b"replacement"
    if damage == "revoked":
        auth["active"] = False
    assert dispatcher(h, auth, files).tick(oid)["status"] == "held"
    assert not api.calls and not api.writes


def test_qa_receipt_change_after_approval_blocks_dispatch(hub, api):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)
    task = h.get(path)
    with h.database.connect() as db:
        db.execute(
            """UPDATE hub_operation SET receipt=jsonb_set(receipt,'{report,worker}','false')
             WHERE project_id=%s AND kind='qa' AND request_key=%s""",
            (h.pid, task["candidate_id"]),
        )
    assert dispatcher(h, auth).tick(task["run_id"])["status"] == "held"
    assert not api.calls and not api.writes


def test_revocation_after_first_delivery_read_stops_all_followup_requests(hub, api):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)

    def revoke(method, route):
        if method == "GET" and route.startswith(api.prefix):
            auth["active"] = False

    api.hook = revoke
    assert dispatcher(h, auth).tick(h.get(path)["run_id"])["status"] == "held"
    assert not api.writes and len([url for _, url in api.calls if url.startswith(api.prefix)]) == 1


def test_revocation_after_git_objects_prevents_branch_write(hub, api):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)

    def revoke(method, path):
        if "/git/commits/" in path and len(api.writes) == 2:
            auth["active"] = False

    api.hook = revoke
    assert dispatcher(h, auth).tick(h.get(path)["run_id"])["status"] == "held"
    assert [r for _, r, _ in api.writes] == ["/git/trees", "/git/commits"] and api.pr is None


@pytest.mark.parametrize("change", ["none", "dependencies", "result", "conflict"])
def test_reader_rechecks_dependency_snapshot_and_result(hub, api, change):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)
    reads = []
    deps = {"worker": "17"}

    def reader(op, pr):
        if not reads and change == "conflict":
            api.pr["mergeable"] = False
        if reads and change == "dependencies":
            deps["worker"] = "18"
        target = merge_result(pr, deps, None)["target"]
        reads.append(target)
        return deps, dict(target=target, passed=not (change == "result" and len(reads) == 2))

    result = dispatcher(h, auth, reader=reader).tick(h.get(path)["run_id"])
    verdict = result["receipt"]["integration"]
    assert len(reads) == (1 if change == "conflict" else 2)
    assert (
        verdict["status"]
        == {"none": "passed", "dependencies": "pending", "result": "failed", "conflict": "conflict"}[
            change
        ]
    )
    assert verdict["required_check_verified"] is False
    observed = h.get(path)["integration"]
    assert observed["status"] == verdict["status"]
    assert set(observed) == {"status", "checked_at", "base_sha", "head_sha"}
    assert observed["head_sha"] == result["receipt"]["pr"]["head_sha"]
    with h.database.connect() as db:
        db.execute(
            """UPDATE hub_operation SET receipt=jsonb_set(receipt,'{integration,status}','"passed"')
                   -'generation' WHERE id=%s""",
            (h.get(path)["run_id"],),
        )
    assert h.get(path)["integration"] is None
    assert len(api.writes) == 4


def test_branch_moves_while_check_running(hub, api):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)

    def reader(op, pr):
        dependencies = {"worker": "17"}
        old = merge_result(pr, dependencies, None)["target"]
        api.move("f" * 40)
        return dependencies, dict(target=old, passed=True)

    result = dispatcher(h, auth, reader=reader).tick(h.get(path)["run_id"])
    assert result["receipt"]["integration"]["status"] == "pending"
    assert result["receipt"]["pr"]["base_sha"] == "f" * 40 and len(api.writes) == 4


def test_lost_reply_and_foreign_head_cannot_be_projected(hub, api):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)
    oid = h.get(path)["run_id"]
    api.lose = "/pulls"
    assert dispatcher(h, auth).tick(oid)["status"] == "held"
    api.hide = False
    old = api.pr["head"]["sha"]
    branch = api.pr["head"]["ref"]
    different = "9" * 40
    api.seed(different, api.snapshot(old), [BASE], api.commits[old]["message"])
    api.refs[branch] = api.pr["head"]["sha"] = different
    api.preview()
    with pytest.raises(DeliveryError):
        dispatcher(h, auth).reconcile(h.pid, oid)
    assert h.get(path)["status"] == "delivering" and len(api.writes) == 4
    api.refs[branch] = api.pr["head"]["sha"] = old
    api.preview()
    assert dispatcher(h, auth).reconcile(h.pid, oid)["pr"]["head_sha"] == old
    assert len(api.writes) == 4


def test_readback_rejects_stale_commit_tree_before_projection(hub, api):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)

    def mutate(method, route):
        if api.pr and route.endswith("/pulls/18"):
            head = api.pr["head"]["sha"]
            api.commits[head]["tree"]["sha"] = "4" * 40

    api.hook = mutate
    assert dispatcher(h, auth).tick(h.get(path)["run_id"])["status"] == "held"
    assert h.get(path)["pr_url"] is None and len(api.writes) == 4


def test_late_grant_revocation_cannot_project(hub, api):
    h = hub
    auth = grant(h.pid)
    path = approved_task(h, auth)

    def revoke(method, route):
        if api.pr and route.endswith("/pulls/18"):
            auth["active"] = False

    api.hook = revoke
    assert dispatcher(h, auth).tick(h.get(path)["run_id"])["status"] == "held"
    assert len(api.writes) == 4 and h.get(path)["pr_url"] is None
