"""Mock GitHub REST at the HTTP boundary. No Git, storage or live credentials."""

import base64
import json
import secrets
from types import SimpleNamespace

import httpx2 as httpx
import pytest

from server.hub import workspace
from server.hub.app_source import AppSource, probe
from server.hub.models import Repository
from server.hub_build import source_for
from server.hub_github import blob_id

OP = {"project_id": "project"}
PIN, TREE, TIP = "a" * 40, "b" * 40, "c" * 40
RAW = b"\xff\x00\n"
BLOB = blob_id(RAW)


@pytest.fixture
def api(monkeypatch):
    source = source_for("api", OP["project_id"], 7, 1, directory="app")
    repo = dict(id=source["repo_id"], full_name=source["repo"], private=True)
    grant = dict(
        active=True,
        project_id=OP["project_id"],
        generation=1,
        installation_id=7,
        source=dict(source),
        write_repo_id=source["repo_id"],
        repositories=[{k: source[k] for k in ("repo_id", "repo", "branch", "directory")}],
    )
    rows = [
        dict(path="app", type="tree", mode="040000", sha="d" * 40),
        dict(path="app/run", type="blob", mode="100755", sha=BLOB, size=len(RAW)),
        dict(path="app-other/data", type="blob", mode="100644", sha="e" * 40, size=100),
    ]
    state = SimpleNamespace(
        source=source,
        repo=repo,
        grant=grant,
        calls=[],
        permissions={"contents": "read"},
        tree=dict(sha=TREE, truncated=False, tree=rows),
        blob=dict(
            sha=BLOB, size=len(RAW), encoding="base64", content=base64.b64encode(RAW).decode() + "\n"
        ),
        revision=PIN,
        tip=TIP,
        hook=lambda _: None,
    )
    app, installation = secrets.token_hex(), secrets.token_hex()

    def receive(request):
        path = request.url.path.removeprefix("/repos/" + source["repo"])
        state.calls.append(path)
        assert request.url.host == "api.github.com" and request.url.scheme == "https"
        expected = app if path.startswith("/app/installations/") else installation
        if not secrets.compare_digest(request.headers.get("Authorization", ""), "Bearer " + expected):
            pytest.fail("Incorrect authorization scope")
        if path == "/app/installations/7/access_tokens":
            assert request.method == "POST"
            assert json.loads(request.content) == dict(
                repository_ids=[repo["id"]], permissions={"contents": "read"}
            )
            data = dict(
                token=installation, expires_at="2099-01-01T00:00:00Z", permissions=state.permissions
            )
        else:
            assert request.method == "GET"
            if path == "/installation/repositories":
                data = dict(total_count=1, repositories=[repo])
            elif path == "/git/ref/heads/main":
                data = dict(ref="refs/heads/main", object=dict(type="commit", sha=state.tip))
            elif path in (f"/git/commits/{PIN}", f"/git/commits/{TIP}"):
                data = dict(sha=path.split("/")[-1], tree={"sha": TREE})
            elif path == f"/git/trees/{TREE}":
                assert request.url.params["recursive"] == "1"
                data = state.tree
            elif path == f"/git/blobs/{BLOB}":
                data = state.blob
            else:
                pytest.fail("Unexpected provider request")
        state.hook(path)
        return httpx.Response(200, json=data)

    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(receive), **kw)
    )
    state.jwt = lambda: app
    state.reader = AppSource(lambda _: grant, lambda *_: state.revision, state.jwt)
    return state


def test_uses_pinned_commit_and_never_downloads_siblings(api):
    assert api.reader(OP, api.source) == (PIN, {"app/run": RAW})
    assert api.calls[2:] == [
        f"/git/commits/{PIN}",
        f"/git/trees/{TREE}",
        f"/git/blobs/{BLOB}",
        "/installation/repositories",
    ]


def test_probe_only_checks_metadata_and_detects_branch_movement(api):
    assert probe(api.source, api.jwt, lambda: None) == TIP
    assert f"/git/trees/{TREE}" in api.calls
    api.hook = lambda path: setattr(api, "tip", PIN) if "/trees/" in path else None
    with pytest.raises(ValueError):
        probe(api.source, api.jwt, lambda: None)
    assert not any("/blobs/" in path for path in api.calls)
    api.calls.clear()
    assert probe(api.source | {"directory": "."}, api.jwt, lambda: None) == PIN
    assert not any("/trees/" in path for path in api.calls)


def test_probe_requires_live_guard_and_real_directory(api):
    with pytest.raises(ValueError):
        probe(api.source, api.jwt, lambda: False)
    assert not api.calls
    with pytest.raises(ValueError):
        probe(api.source | {"directory": "missing"}, api.jwt, lambda: None)
    assert all("/blobs/" not in path for path in api.calls)


@pytest.mark.parametrize(
    "branch,root",
    [
        ("feature//test", "."),
        ("topic/", "."),
        ("test.lock", "."),
        ("test/.hidden", "."),
        ("_topic", "."),
        ("a" * 129, "."),
        ("main", "../web"),
        ("main", "apps//one"),
        ("main", "apps/."),
        ("main", "apps/one/"),
    ],
)
def test_source_forms_and_probe_reject_unsupported_coordinates_before_provider_io(api, branch, root):
    repo = api.source["repo"]
    with pytest.raises(ValueError):
        Repository(type="github", repo=repo, branch=branch, path=root)
    with pytest.raises(ValueError):
        probe(api.source | {"branch": branch, "directory": root}, api.jwt, lambda: None)
    assert not api.calls
    assert Repository(type="github", repo=repo, branch="release/v1.2", path="services/web")


@pytest.mark.parametrize("at", range(1, 7))
def test_revocation_blocks_next_request_or_handoff(api, at):
    def revoke(_):
        if len(api.calls) == at:
            api.grant["active"] = False

    api.hook = revoke
    with pytest.raises(ValueError):
        api.reader(OP, api.source)
    assert len(api.calls) == at


@pytest.mark.parametrize(
    "issue",
    [
        "grant",
        "scope",
        "revision",
        "public",
        "wide_token",
        "tree",
        "truncated",
        "directory",
        "link",
        "oversize",
        "count",
        "path",
        "duplicate",
    ],
)
def test_metadata_failure_precedes_any_file_read(api, monkeypatch, issue):
    rows = api.tree["tree"]
    if issue == "grant":
        api.grant["source"]["service"] = "web"
    if issue == "scope":
        api.source["project_id"] = "other"
    if issue == "revision":
        api.revision = "main"
    if issue == "public":
        api.repo["private"] = False
    if issue == "wide_token":
        api.permissions["contents"] = "write"
    if issue == "tree":
        api.tree["sha"] = TIP
    if issue == "truncated":
        api.tree["truncated"] = True
    if issue == "directory":
        rows.pop(0)
    if issue == "link":
        rows[1]["mode"] = "120000"
    if issue == "oversize":
        rows[1]["size"] = workspace.MAX_BYTES + 1
    if issue == "count":
        monkeypatch.setattr(workspace, "MAX_FILES", 0)
    if issue == "path":
        rows[1]["path"] = "app/../outside"
    if issue == "duplicate":
        rows.append(rows[1])
    with pytest.raises(ValueError):
        api.reader(OP, api.source)
    assert not any("/blobs/" in path for path in api.calls)
    if issue in ("scope", "revision", "grant"):
        assert not api.calls


@pytest.mark.parametrize(
    "change",
    [
        {"sha": TIP},
        {"size": 4},
        {"encoding": "text"},
        {"content": "AAAA"},
        {"content": "!!!!"},
    ],
)
def test_rejects_inconsistent_blob(api, change):
    api.blob.update(change)
    with pytest.raises(ValueError):
        api.reader(OP, api.source)
