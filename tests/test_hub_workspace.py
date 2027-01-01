import hashlib

import pytest

from server.hub.workspace import (
    MAX_BYTES,
    MAX_FILES,
    WorkspaceError,
    merge,
    propose,
    tree,
    tree_digest,
    write_status,
)

BASE = {
    "app/core/main.py": b"v1",
    "app/db/migrations/001.sql": b"create",
    "tests/unit/test_main.py": b"test",
}


def apply(files, changes, **overrides):
    args = {
        "repo": "org/repo",
        "authorized_repo": "org/repo",
        "root": ".",
        "plan_approved": True,
        "remaining": 1,
        "expected": tree_digest(files),
    }
    return propose(files, changes, **(args | overrides))


def test_tree_and_digest():
    assert tree({"a": b"x"}) == {"a": hashlib.sha256(b"x").hexdigest()}
    assert tree_digest({}) == hashlib.sha256(b"{}").hexdigest()
    assert tree_digest({"a": b"1", "b": b"2"}) == tree_digest({"b": b"2", "a": b"1"})


def test_nested_add_edit_delete_without_mutation():
    original = dict(BASE)
    changes = {
        "app/core/main.py": b"v2",
        "app/db/migrations/002.sql": b"alter",
        "tests/unit/test_main.py": None,
    }
    assert apply(original, changes) == {
        "app/core/main.py": b"v2",
        "app/db/migrations/001.sql": b"create",
        "app/db/migrations/002.sql": b"alter",
    }
    assert original == BASE


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "..",
        "/a",
        "a/",
        "a//b",
        "a/./b",
        "a/../b",
        "a\\b",
        "C:/a",
        "a\0",
        "a\nb",
        "a\x7f",
        "\ud800",
        "e\u0301",
        "a\u200cb",
        ".git/config",
        "a/.GIT/x",
        ".git./x",
        ".env",
        "a/.ENV.local",
        "a" * 4097,
    ],
)
def test_unsafe_paths_rejected(path):
    with pytest.raises(WorkspaceError):
        tree({path: b""})
    with pytest.raises(WorkspaceError):
        apply(BASE, {path: None})


@pytest.mark.parametrize(
    "files",
    [
        {"a": b"", "a/b": b""},
        {"A": b"", "a": b""},
        {"App/x": b"", "app/y": b""},
        {"A": b"", "a/b": b""},
        {"a": "text"},
        {"a": bytearray(b"x")},
        {1: b""},
        [],
    ],
)
def test_invalid_maps_rejected(files):
    with pytest.raises(WorkspaceError):
        tree(files)


def test_limits():
    full = {str(i): b"" for i in range(MAX_FILES)}
    assert len(tree(full)) == MAX_FILES
    with pytest.raises(WorkspaceError):
        apply(full, {"extra": b""})
    big = {"a": bytes(MAX_BYTES)}
    assert tree(big)
    with pytest.raises(WorkspaceError):
        apply(big, {"b": b"x"})


@pytest.mark.parametrize(
    "overrides",
    [
        {"repo": "org/other"},
        {"repo": "Org/repo"},
        {"repo": "", "authorized_repo": ""},
        {"plan_approved": False},
        {"plan_approved": 1},
        {"remaining": 0},
        {"remaining": -1},
        {"remaining": True},
        {"expected": "stale"},
        {"root": "../app"},
        {"root": "app/"},
        {"root": "tests"},
    ],
)
def test_propose_fails_closed(overrides):
    files = dict(BASE)
    changes = {"app/core/main.py": b"v2"}
    with pytest.raises(WorkspaceError):
        apply(files, changes, **overrides)
    assert files == BASE
    assert changes == {"app/core/main.py": b"v2"}


def test_external_edit_rejected():
    expected = tree_digest(BASE)
    edited = BASE | {"external": b"x"}
    with pytest.raises(WorkspaceError):
        apply(edited, {"app/new": b""}, expected=expected)


@pytest.mark.parametrize("changes", [{}, {"app/core/main.py": b"v1"}, {"missing": None}])
def test_unchanged_rejected(changes):
    with pytest.raises(WorkspaceError):
        apply(BASE, changes)


def test_root_is_component_confined():
    assert apply(BASE, {"app/new": b""}, root="app")["app/new"] == b""
    for path in ("app", "app2/new", "tests/new"):
        with pytest.raises(WorkspaceError):
            apply(BASE, {path: b""}, root="app")


def test_file_can_become_directory_atomically():
    assert apply({"a": b"x"}, {"a": None, "a/b": b"x"}) == {"a/b": b"x"}


def test_workflows_cannot_be_authored_but_can_be_synced():
    path = ".github/workflows/ci.yml"
    files = {path: b"old"}
    for changes in ({path: b"new"}, {path: None}, {".GitHub/Workflows/x": b""}):
        with pytest.raises(WorkspaceError):
            apply(files, changes)
    assert merge(files, files, {path: b"new"}) == ({path: b"new"}, [])
    with pytest.raises(WorkspaceError):
        merge(files, {path: b"mine"}, files)


def test_errors_do_not_leak():
    with pytest.raises(WorkspaceError) as error:
        apply(BASE, {".env.private-name": b"private-content"})
    assert "private" not in str(error.value)


def test_merge_independent_creates_edits_and_deletes():
    local = BASE | {"app/core/main.py": b"local", "app/local": b"l"}
    upstream = BASE | {"app/upstream": b"u"}
    del upstream["tests/unit/test_main.py"]
    snapshots = dict(local), dict(upstream)
    merged, conflicts = merge(BASE, local, upstream)
    assert conflicts == []
    assert merged == {
        "app/core/main.py": b"local",
        "app/db/migrations/001.sql": b"create",
        "app/local": b"l",
        "app/upstream": b"u",
    }
    assert (local, upstream) == snapshots


@pytest.mark.parametrize(
    "base,local,upstream,expected",
    [
        ({"a": b"0"}, {"a": b"1"}, {"a": b"1"}, {"a": b"1"}),
        ({"a": b"0"}, {}, {}, {}),
        ({}, {"a": b""}, {"a": b""}, {"a": b""}),
        ({"a": b"0"}, {"a": b"0"}, {}, {}),
        ({"a": b"0"}, {}, {"a": b"0"}, {}),
    ],
)
def test_merge_convergence(base, local, upstream, expected):
    assert merge(base, local, upstream) == (expected, [])


@pytest.mark.parametrize(
    "base,local,upstream,conflicts",
    [
        ({"z": b"0", "a": b"0"}, {"z": b"1", "a": b"1"}, {"z": b"2"}, ["a", "z"]),
        ({}, {"a": b"1"}, {"a": b"2"}, ["a"]),
        ({"a": b"0"}, {}, {"a": b"2"}, ["a"]),
        ({}, {"a": b""}, {"a/b": b""}, ["a", "a/b"]),
        ({}, {"A": b""}, {"a": b""}, ["A", "a"]),
    ],
)
def test_merge_conflicts_return_local(base, local, upstream, conflicts):
    local = local | {"keep": b"k"}
    upstream = upstream | {"new": b"n"}
    assert merge(base, local, upstream) == (local, conflicts)


def test_write_status():
    after = apply(BASE, {"app/core/main.py": b"v2"})
    old, new = tree_digest(BASE), tree_digest(after)
    other = BASE | {"external": b""}
    for dispatched in (False, True):
        assert write_status(after, old, new, dispatched=dispatched) == "confirmed"
        assert write_status(other, old, new, dispatched=dispatched) == "hold"
    assert write_status(BASE, old, new, dispatched=False) == "prepare"
    assert write_status(BASE, old, new, dispatched=True) == "hold"
