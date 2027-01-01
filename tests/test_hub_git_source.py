"""Disposable local repositories only. No remote, database or user Git settings."""

import os
import shutil
import subprocess

import pytest

from server.hub import git_source, workspace
from server.hub.git_source import LocalSource
from server.hub_build import source_for

SOURCE = source_for("api", "project", 7, 1, directory="app")
KEY = ("project", SOURCE["repo_id"], SOURCE["repo"])
OP = {"project_id": "project"}


def git(root, *args, data=b""):
    return (
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            input=data,
            capture_output=True,
            check=True,
            cwd=root,
            env=git_source.ENV,
        )
        .stdout.decode()
        .strip()
    )


@pytest.fixture
def mirror(tmp_path):
    root = tmp_path.resolve()
    root.chmod(0o700)
    git(root, "init", "-q", "--template=", "-b", "main")
    (root / "app" / "nested").mkdir(parents=True)
    (root / "app" / "nested" / "binary").write_bytes(b"\xff\0\n")
    (root / "app" / "run").write_bytes(b"original")
    (root / "app" / "run").chmod(0o755)
    (root / "app-copy").write_bytes(b"outside")
    (root / "outside").symlink_to("app/run")
    git(root, "add", ".")
    git(root, "commit", "-qm", "initial")
    return root, git(root, "rev-parse", "main")


def test_pinned_snapshot_ignores_branch_worktree_global_settings_and_replacement(mirror, monkeypatch):
    root, original = mirror
    reads = []

    def pin(op, source):
        assert source == SOURCE and op == OP
        reads.append(source)
        (root / "app" / "run").write_bytes(b"branch moved")
        git(root, "commit", "-qam", "moved")
        git(root, "replace", original, "main")
        (root / "app" / "run").write_bytes(b"uncommitted")
        return original

    reader = LocalSource({KEY: root}, pin)
    monkeypatch.setenv("GIT_DIR", os.devnull)
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(root / "app" / "nested" / "binary"))
    assert reader(OP, SOURCE) == (original, {"app/run": b"original", "app/nested/binary": b"\xff\0\n"})
    assert reads == [SOURCE]


def test_bare_repository_without_branch(tmp_path):
    root = tmp_path.resolve()
    root.chmod(0o700)
    git(root, "init", "--bare", "--template=")
    oid = git(root, "hash-object", "-w", "--stdin", data=b"contents")
    tree = git(root, "mktree", data=f"100644 blob {oid}\tfile\n".encode())
    commit = git(root, "commit-tree", tree, "-m", "fixture")
    reader = LocalSource({KEY: root}, lambda *_: commit)
    assert reader(OP, SOURCE | {"directory": "."}) == (commit, {"file": b"contents"})
    for invalid in (tree, oid, "HEAD", commit[:10], commit + "^", "0" * 40, None):
        with pytest.raises(workspace.WorkspaceError):
            LocalSource({KEY: root}, lambda *_: invalid)(OP, SOURCE | {"directory": "."})


def test_objects_directory_and_alternates_are_pinned(mirror):
    root, sha = mirror
    reader = LocalSource({KEY: root}, lambda *_: sha)
    objects = root / ".git" / "objects"
    link = objects / "info" / "alternates"
    link.write_bytes(b"")
    with pytest.raises(workspace.WorkspaceError):
        reader(OP, SOURCE)
    link.unlink()
    original = objects.rename(objects.with_name("original"))
    shutil.copytree(original, objects)
    with pytest.raises(workspace.WorkspaceError):
        reader(OP, SOURCE)


def test_authorization_and_exact_mirror(mirror):
    root, _ = mirror

    def revoked(*args):
        raise PermissionError

    reader = LocalSource({KEY: root}, revoked)
    with pytest.raises(PermissionError):
        reader(OP, SOURCE)
    for change in (
        dict(repo="foreign/repo"),
        dict(repo_id=1),
        dict(project_id="foreign"),
        dict(directory=".."),
        dict(directory=":(glob)**"),
        dict(directory="app/"),
    ):
        with pytest.raises(workspace.WorkspaceError):
            reader(OP, SOURCE | change)
    with pytest.raises(workspace.WorkspaceError):
        reader(dict(project_id="foreign"), SOURCE)
    root.chmod(0o755)
    with pytest.raises(workspace.WorkspaceError):
        LocalSource({KEY: root}, revoked)


@pytest.mark.parametrize("reason", ["bytes", "count", "path", "link", "submodule", "empty", "env"])
def test_metadata_rejected_before_batch(mirror, monkeypatch, reason):
    root, sha = mirror
    if reason == "submodule":
        git(root, "update-index", "--add", "--cacheinfo", f"160000,{sha},app/dependency")
    elif reason == "env":
        (root / "app" / ".env.test").write_text("synthetic")
        git(root, "add", "app")
    elif reason == "link":
        (root / "app" / "symlink").symlink_to("../app-copy")
        git(root, "add", "app")
    if reason in ("submodule", "env", "link"):
        git(root, "commit", "-qm", "invalid")
        sha = git(root, "rev-parse", "main")
    if reason in ("bytes", "count", "path"):
        field = {"bytes": "MAX_BYTES", "count": "MAX_FILES", "path": "MAX_PATH_BYTES"}[reason]
        monkeypatch.setattr(workspace, field, 1)

    run = git_source._git

    def metadata(*args, **kwargs):
        assert "--batch" not in args
        return run(*args, **kwargs)

    monkeypatch.setattr(git_source, "_git", metadata)
    source = SOURCE | {"directory": "missing"} if reason == "empty" else SOURCE
    with pytest.raises(workspace.WorkspaceError):
        LocalSource({KEY: root}, lambda *_: sha)(OP, source)
