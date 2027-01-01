"""Read an approved commit from a private local mirror without consulting its refs or config."""

import io
import os
import re
import selectors
import subprocess
import tempfile
import time
from pathlib import Path

from . import workspace

ENV = {
    "PATH": os.defpath,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_ALLOW_PROTOCOL": "",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_LITERAL_PATHSPECS": "1",
    "GIT_OPTIONAL_LOCKS": "0",
}


def _check(ok):
    if not ok:
        raise workspace.WorkspaceError("Invalid local source or revision")


def _identity(root):
    info = root.lstat()
    _check(root.is_dir() and root.resolve() == root and info.st_uid == os.getuid())
    _check(not info.st_mode & 0o077)
    admin = root / ".git" if os.path.lexists(root / ".git") else root
    objects = admin / "objects"
    _check(objects.is_dir() and objects.resolve() == objects)
    for path in (admin, objects):
        _check(path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o022)
    _check(not os.path.lexists(objects / "info" / "alternates"))
    _check(not os.path.lexists(objects / "info" / "http-alternates"))
    stat = objects.stat()
    return objects, info.st_dev, info.st_ino, stat.st_dev, stat.st_ino


def _git(root, env, *args, data=b"", limit=64):
    # Keep stdin separate from stdout so large batch queries cannot deadlock.
    with tempfile.TemporaryFile() as source:
        source.write(data)
        source.seek(0)
        with subprocess.Popen(
            ["git", *args],
            cwd=root,
            env=env,
            stdin=source,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as child:
            output = bytearray()
            end = time.monotonic() + 15
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    while True:
                        left = end - time.monotonic()
                        _check(left > 0 and selector.select(left))
                        chunk = os.read(child.stdout.fileno(), 65536)
                        if not chunk:
                            break
                        output.extend(chunk)
                        _check(len(output) <= limit)
                _check(child.wait(timeout=end - time.monotonic()) == 0)
                return bytes(output)
            finally:
                if child.poll() is None:
                    child.kill()


def _read(root, objects, sha, directory):
    # No replacement refs, filters, remote helpers or repository configuration from
    # the operator's clone. Only the object database is visible to these commands.
    _git(root, ENV, "init", "--bare", "--quiet", "--template=", "--object-format=sha1")
    env = dict(ENV, GIT_OBJECT_DIRECTORY=str(objects))
    _check(_git(root, env, "cat-file", "-t", sha) == b"commit\n")
    paths = [] if directory == "." else [directory + "/"]
    raw = _git(
        root,
        env,
        "ls-tree",
        "-rzl",
        "--full-tree",
        sha,
        "--",
        *paths,
        limit=workspace.MAX_FILES * (workspace.MAX_PATH_BYTES + 100),
    )
    _check(raw.endswith(b"\0") and raw.count(b"\0") <= workspace.MAX_FILES)
    entries, total = {}, 0
    for line in raw[:-1].split(b"\0"):
        header, name = line.split(b"\t", 1)
        mode, kind, oid, length = header.split()
        _check(mode in (b"100644", b"100755") and kind == b"blob")
        _check(re.fullmatch(b"[0-9a-f]{40}", oid) and length.isdigit())
        path = name.decode()
        _check(path not in entries and (not paths or path.startswith(paths[0])))
        entries[path] = oid, int(length)
        total += int(length)
        _check(total <= workspace.MAX_BYTES)
    workspace.tree(dict.fromkeys(entries, b""))
    query = b"".join(oid + b"\n" for oid, _ in entries.values())
    batch = io.BytesIO(
        _git(root, env, "cat-file", "--batch", data=query, limit=total + len(entries) * 64)
    )
    files = {}
    for path, (oid, size) in entries.items():
        _check(batch.readline() == oid + b" blob " + str(size).encode() + b"\n")
        files[path] = batch.read(size)
        _check(len(files[path]) == size and batch.read(1) == b"\n")
    _check(not batch.read(1))
    return files


class LocalSource:
    """Editors.source_reader. revision_reader binds the grant and Point to one commit."""

    def __init__(self, mirrors, revision_reader):
        self.mirrors = {key: (Path(path), _identity(Path(path))) for key, path in mirrors.items()}
        self.revision_reader = revision_reader

    def __call__(self, op, source):
        pid = op["project_id"]
        key = (pid, source["repo_id"], source["repo"])
        directory = source["directory"]
        _check(pid and source["project_id"] == pid and source["kind"] == "github")
        _check(type(source["repo_id"]) is int and source["repo_id"] > 0 and key in self.mirrors)
        _check(
            isinstance(directory, str)
            and (directory == "." or re.fullmatch(r"[a-zA-Z0-9_-]+(/[a-zA-Z0-9_-]+)*", directory))
        )
        root, pinned = self.mirrors[key]
        sha = self.revision_reader(op, dict(source))
        _check(isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha))
        try:
            _check(_identity(root) == pinned)
            with tempfile.TemporaryDirectory() as scratch:
                files = _read(scratch, pinned[0], sha, directory)
            _check(_identity(root) == pinned)
            return sha, files
        except (OSError, ValueError, subprocess.SubprocessError):
            raise workspace.WorkspaceError("Local source unavailable") from None
