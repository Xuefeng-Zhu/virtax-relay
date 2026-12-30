"""Offline contract checks for the separate local-account and anonymous GitHub readers."""

import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from server import github_account as account
from server import github_public as public

REPO = "Atlas/Editor"
BRANCH = "release/1.x"
COMMIT = "a" * 40
TREE = "b" * 40
META = dict(full_name=REPO, private=False, visibility="public", default_branch="main")
REF = dict(name=BRANCH, commit=dict(sha=COMMIT, commit=dict(tree=dict(sha=TREE))))
PUBLIC = dict(full_name=REPO, private=False, visibility="public", owner="Atlas")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """An unplanned call always fails locally, even on a developer's signed-in Mac."""
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "GH_CONFIG_DIR", "HTTPS_PROXY"):
        monkeypatch.setenv(key, "not-forwarded")
    monkeypatch.setenv("HOME", "/test-home")
    monkeypatch.setenv("PATH", "/test-bin")
    monkeypatch.setattr(account.shutil, "which", lambda tool: "/test-bin/gh" if tool == "gh" else None)
    cli, https = Mock(side_effect=[]), Mock(side_effect=[])
    monkeypatch.setattr(account.subprocess, "run", cli)
    monkeypatch.setattr(public.http.client, "HTTPSConnection", https)
    return cli, https


def output(data, code=0):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return SimpleNamespace(returncode=code, stdout=raw)


def response(data, status=200):
    conn = Mock()
    reply = conn.getresponse.return_value
    reply.status = status
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    reply.read.side_effect = lambda limit: raw[:limit]
    return conn


def test_account_checks_identity_first_and_filters_every_row(offline):
    cli, https = offline
    rows = [
        PUBLIC,
        PUBLIC,
        PUBLIC | dict(full_name="Atlas/Restricted", private=True),
        PUBLIC | dict(full_name="Atlas/Internal", visibility="internal"),
        PUBLIC | dict(full_name="Other/Editor", owner="Other"),
        PUBLIC | dict(full_name="Other/Editor"),
        PUBLIC | dict(full_name="Atlas/Forged", owner="Other"),
        PUBLIC | dict(full_name="Atlas/sub/path"),
        PUBLIC | dict(full_name="Atlas/.."),
        PUBLIC | dict(full_name="Atlas/A", private=0),
        {"full_name": "Atlas/Incomplete"},
        None,
    ]
    cli.side_effect = [output(b"Atlas\n"), output(rows)]
    assert account.list_owned(2, "atlas") == {"login": "Atlas", "repos": [REPO], "more": False}
    https.assert_not_called()
    assert cli.call_count == 2
    for invocation, query, projection in zip(
        cli.call_args_list,
        [
            "user",
            "user/repos?visibility=public&affiliation=owner&sort=updated"
            "&direction=desc&per_page=50&page=2",
        ],
        [".login", "map({full_name, private, visibility, owner: .owner.login})"],
        strict=True,
    ):
        args = ["/test-bin/gh", "api", query, "--jq", projection]
        assert invocation.args[0] == args + ["--hostname", "github.com", "--method", "GET"]
        options = invocation.kwargs
        assert options["env"] == {
            "HOME": "/test-home",
            "PATH": "/test-bin",
            "GH_PROMPT_DISABLED": "1",
            "GH_NO_UPDATE_NOTIFIER": "1",
        }
        assert options["shell"] is False and 0 < options["timeout"] <= 15
        assert options["stdin"] == options["stderr"] == subprocess.DEVNULL


@pytest.mark.parametrize(
    "page,login", [(0, "Atlas"), (101, "Atlas"), (True, "Atlas"), (1, "a/b"), (1, "")]
)
def test_invalid_account_input_does_not_start_cli(offline, page, login):
    with pytest.raises(ValueError):
        account.list_owned(page, login)
    offline[0].assert_not_called()


@pytest.mark.parametrize("login", [b"Other\n", b"Atlas\nOther\n", b"\xff"])
def test_account_change_does_not_query_repositories(offline, login):
    cli, _ = offline
    cli.side_effect = [output(login)]
    with pytest.raises(ValueError):
        account.list_owned(1, "Atlas")
    assert cli.call_count == 1


@pytest.mark.parametrize("page,more", [(1, True), (100, False)])
def test_account_pagination_is_bounded(offline, page, more):
    cli, _ = offline
    page_rows = [PUBLIC | dict(full_name=f"Atlas/R{i}") for i in range(50)]
    cli.side_effect = [output(b"Atlas"), output(page_rows)]
    result = account.list_owned(page, "Atlas")
    assert len(result["repos"]) == 50 and result["more"] is more


@pytest.mark.parametrize(
    "failure",
    [
        output(b"not-forwarded", 1),
        output(b"\xff"),
        output(b"[NaN]"),
        output(b" " * 32769),
        output({}),
        output([PUBLIC] * 51),
        subprocess.TimeoutExpired("gh", 12),
        OSError("not-forwarded"),
    ],
)
def test_bad_cli_result_fails_closed_without_echoing_output(offline, failure):
    cli, _ = offline
    cli.side_effect = [output(b"Atlas"), failure]
    with pytest.raises(ValueError) as exc:
        account.list_owned(1, "Atlas")
    assert "not-forwarded" not in str(exc.value)
    assert cli.call_count == 2


def test_inspect_canonicalizes_and_lists_unique_safe_branches_without_auth(offline):
    cli, https = offline
    branches = [{"name": n} for n in (BRANCH, "main", "dev", BRANCH, "../bad", "x.lock")]
    connections = [response(META), response(branches)]
    https.side_effect = connections
    assert public.inspect_repo("https://github.com/atlas/editor.git/") == {
        "repo": REPO,
        "default_branch": "main",
        "branches": ["main", BRANCH, "dev"],
    }
    cli.assert_not_called()
    assert https.call_args_list == [call("api.github.com", timeout=10)] * 2
    paths = ["/repos/atlas/editor", "/repos/Atlas/Editor/branches?per_page=30"]
    for conn, path in zip(connections, paths, strict=True):
        conn.request.assert_called_once_with(
            "GET", path, headers={"User-Agent": "Relay-local/1", "Accept": "application/vnd.github+json"}
        )
        conn.getresponse.return_value.read.assert_called_once_with(512 * 1024 + 1)
        conn.close.assert_called_once()


@pytest.mark.parametrize(
    "repo",
    [
        "http://github.com/Atlas/Editor",
        "https://github.com.example/Atlas/Editor",
        "https://user@github.com/Atlas/Editor",
        "https://github.com/Atlas/Editor?token=example",
        "Atlas/%2e%2e",
        "Atlas/..",
        "a/b/c",
        "a/b\n",
    ],
)
def test_invalid_repository_never_leaves_machine(offline, repo):
    with pytest.raises(ValueError):
        public.inspect_repo(repo)
    offline[1].assert_not_called()


@pytest.mark.parametrize(
    "metadata",
    [
        [],
        {},
        META | dict(private=True),
        META | dict(private=0),
        META | dict(visibility="private"),
        META | dict(full_name="Other/Editor"),
        META | dict(default_branch="release/../dev"),
    ],
)
def test_rejects_malformed_or_inconsistent_metadata_before_listing(offline, metadata):
    _, https = offline
    https.side_effect = [response(metadata)]
    with pytest.raises(ValueError):
        public.inspect_repo(REPO)
    assert https.call_count == 1


@pytest.mark.parametrize(
    "branch", ["foo//bar", "../a", "-flag", "foo/.hidden", "ref%2Fbranch", "x?y", ""]
)
def test_invalid_branch_never_leaves_machine(offline, branch):
    with pytest.raises(ValueError):
        public.discover(REPO, branch)
    offline[1].assert_not_called()


def blob(path, **changes):
    return dict(path=path, mode="100644", type="blob", size=42) | changes


def test_pin_rechecks_fresh_head_without_reading_tree_or_files(offline):
    _, https = offline
    next_commit = "c" * 40
    moved = REF | dict(commit=REF["commit"] | dict(sha=next_commit))
    https.side_effect = [response(REF), response(moved)]
    assert public.branch_head(REPO, BRANCH) == (COMMIT, TREE)
    assert public.branch_head(REPO, BRANCH) == (next_commit, TREE)
    assert https.call_count == 2


def test_discovery_encodes_branch_and_pins_tree_filtering_candidate_paths(offline):
    cli, https = offline
    entries = [
        blob("en.json"),
        blob("en.json"),
        blob("a/en-US.json", size=32768),
        blob("b/messages.json", mode="100755"),
        blob("c/package.nls.json"),
        blob("index.js"),
        blob("x/en.json", type="tree"),
        blob("y/en.json", mode="120000"),
        blob("z/en.json", size=32769),
        blob("empty/en.json", size=0),
        blob("bad/en.json", size=True),
        blob("../en.json"),
        blob("a/b/c/d/e/f/g/h/en.json"),
        blob("bad%2F/en.json"),
        blob(None),
    ]
    head = response(REF)
    tree = response(dict(sha=TREE, truncated=False, tree=entries))
    https.side_effect = [head, tree]
    assert public.discover(REPO, BRANCH) == {
        "repo": REPO,
        "branch": BRANCH,
        "revision": COMMIT,
        "truncated": False,
        "paths": ["a/en-US.json", "b/messages.json", "c/package.nls.json", "en.json"],
    }
    assert head.request.call_args.args == ("GET", "/repos/Atlas/Editor/branches/release%2F1.x")
    assert tree.request.call_args.args == ("GET", f"/repos/Atlas/Editor/git/trees/{TREE}?recursive=1")
    tree.getresponse.return_value.read.assert_called_once_with(16 * 1024 * 1024 + 1)
    cli.assert_not_called()


@pytest.mark.parametrize("truncated,count", [(True, 1), (False, 301)])
def test_marks_partial_discovery(offline, truncated, count):
    entries = [blob(f"app{i}/en.json") for i in range(count)]
    offline[1].side_effect = [response(REF), response(dict(sha=TREE, truncated=truncated, tree=entries))]
    result = public.discover(REPO, BRANCH)
    assert result["truncated"] is True and len(result["paths"]) == min(300, count)


@pytest.mark.parametrize(
    "responses",
    [
        [REF | dict(name="another")],
        [REF | dict(commit={})],
        [REF | dict(commit=REF["commit"] | dict(sha="short"))],
        [REF, dict(sha=COMMIT, truncated=False, tree=[])],
        [REF, dict(sha=TREE, truncated=0, tree=[])],
        [REF, dict(sha=TREE, truncated=False, tree={})],
    ],
)
def test_discovery_requires_exact_branch_commit_and_tree(offline, responses):
    offline[1].side_effect = [response(data) for data in responses]
    with pytest.raises(ValueError):
        public.discover(REPO, BRANCH)


@pytest.mark.parametrize(
    "status,body",
    [(302, b""), (404, b""), (429, b""), (500, b""), (200, b"{"), (200, b"NaN"), (200, b"x" * 524289)],
)
def test_http_failure_closes_connection_without_redirect_or_retry(offline, status, body):
    conn = response(body, status)
    offline[1].side_effect = [conn]
    with pytest.raises(ValueError):
        public.inspect_repo(REPO)
    conn.close.assert_called_once()
    assert offline[1].call_count == 1
