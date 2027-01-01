"""One private, operator-owned checkout per Task branch. No in-place source edits."""

import fcntl
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from . import workspace
from .identity import digest

STATE = ".relay-checkout.json"
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _require(ok):
    if not ok:
        raise workspace.WorkspaceError("invalid or stale checkout")


@contextmanager
def _directory(parts, parent=None, *, create=False):
    """Walk relative to open directories without following even intermediate links."""
    fd = os.dup(parent) if parent is not None else os.open("/", DIRECTORY)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _write(parent, name, data):
    flags = os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY
    with os.fdopen(os.open(name, flags, 0o400, dir_fd=parent), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _read(parent, name, limit):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=parent), "rb") as stream:
        info = os.fstat(stream.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit)
        return stream.read(limit + 1)


def _snapshot(root, key):
    _require(isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key))
    files = {}
    remaining = workspace.MAX_BYTES

    def visit(folder, prefix):
        nonlocal remaining
        for name in os.listdir(folder):
            path = prefix + name
            if stat.S_ISDIR(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode):
                with _directory([name], folder) as child:
                    visit(child, path + "/")
            else:
                _require(len(files) < workspace.MAX_FILES)
                files[path] = _read(folder, name, remaining)
                remaining -= len(files[path])

    with _directory([key], root) as tree:
        visit(tree, "")
    _require(workspace.tree_digest(files) == key)
    return files


class Checkout:
    def __init__(self, root: Path, *, repo, base_sha, scope, authorize):
        self.root = Path(root).absolute()
        _require(
            isinstance(scope, (tuple, list)) and isinstance(repo, str) and isinstance(base_sha, str)
        )
        self.repo, self.base_sha, self.scope, self.authorize = repo, base_sha, tuple(scope), authorize
        _require(
            ".." not in self.root.parts
            and len(self.root.parts) > 1
            and re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII)
            and all(part not in (".", "..") for part in repo.split("/"))
            and re.fullmatch("[a-f0-9]{40}", base_sha)
            and len(self.scope) == 6
            and type(self.scope[2]) is int
            and self.scope[2] > 0
            and all(isinstance(s, str) and s for s in self.scope[:2] + self.scope[3:])
            and callable(authorize)
        )

    def _guard(self, op):
        intent = op["intent"]
        _require(
            type(op["generation"]) is int
            and self.scope
            == (
                op["project_id"],
                op["environment_id"],
                op["generation"],
                op["service_id"],
                intent["task_id"],
                intent["branch_id"],
            )
        )
        self.authorize(op)

    @contextmanager
    def _locked(self, op, *, initialize=False, resume_base=None):
        _require(initialize or isinstance(op, dict))
        binding = digest([self.repo, self.base_sha, self.scope])
        try:
            with (
                _directory(self.root.parts[1:-1]) as parent,
                _directory([self.root.name], parent, create=initialize) as root,
            ):
                info = os.fstat(root)
                _require(info.st_uid == os.getuid() and not info.st_mode & 0o077)
                fcntl.flock(root, fcntl.LOCK_EX)
                if not os.listdir(root):
                    _require(initialize)
                    state = {"binding": binding, "generation": self.scope[2], "writes": {}}
                else:
                    state = json.loads(_read(root, STATE, workspace.MAX_BYTES))
                    _require(isinstance(state, dict))
                    prior = state.get("generation", self.scope[2])
                    _require(type(prior) is int and 0 < prior <= self.scope[2])
                    original = (*self.scope[:2], prior, *self.scope[3:])
                    _require(
                        state["binding"] == digest([self.repo, self.base_sha, original])
                        and isinstance(state["writes"], dict)
                        and (
                            state["head"] in (state["base"], state.get("initial"))
                            or state["head"] in state["writes"].values()
                        )
                    )
                    if prior != self.scope[2]:
                        _require(resume_base and resume_base == state["base"] and not initialize)
                        _snapshot(root, resume_base)
                        self._guard(op)
                        state.update(generation=self.scope[2], binding=binding)
                        self._publish(root, state, _snapshot(root, state["head"]), op)
                if not initialize:
                    self._guard(op)
                yield root, state
        except (OSError, KeyError, json.JSONDecodeError) as exc:
            raise workspace.WorkspaceError("checkout unavailable") from exc

    def _store(self, root, key, files):
        if key not in os.listdir(root):
            stage = uuid4().hex
            with _directory([stage], root, create=True) as folder:
                for path, raw in files.items():
                    *parts, name = path.split("/")
                    with _directory(parts, folder, create=True) as parent:
                        _write(parent, name, raw)
                        os.fsync(parent)
                os.fsync(folder)
            os.rename(stage, key, src_dir_fd=root, dst_dir_fd=root)
        _require(_snapshot(root, key) == files)
        os.fsync(root)

    def _publish(self, root, state, files, op=None):
        self._store(root, state["head"], files)
        # Only the pointer publishes a snapshot. An interrupted write cannot be read by key.
        temp = uuid4().hex
        _write(root, temp, json.dumps(state).encode())
        try:
            if op is not None:
                self._guard(op)
            os.replace(temp, STATE, src_dir_fd=root, dst_dir_fd=root)
        except BaseException:
            os.unlink(temp, dir_fd=root)
            raise
        os.fsync(root)

    def initialize(self, files, *, initial=None):
        _require(isinstance(files, dict))
        files = files.copy()
        key = workspace.tree_digest(files)
        initial = files if initial is None else dict(initial)
        head = workspace.tree_digest(initial)
        with self._locked(None, initialize=True) as (root, state):
            if "base" in state:
                _require(state["base"] == key and _snapshot(root, key) == files)
                _require(state.get("initial", key) == head and _snapshot(root, head) == initial)
            else:
                if head != key:
                    self._store(root, key, files)
                state.update(base=key, initial=head, head=head)
                self._publish(root, state, initial)
        return key

    def _files(self, op, field, key=None):
        with self._locked(op) as (root, state):
            if field:
                key = state[field]
            _require(key in (state["base"], state.get("initial")) or key in state["writes"].values())
            files = _snapshot(root, key)
            self._guard(op)
            return files

    def read_tree(self, op, sha256):
        return self._files(op, None, sha256)

    def read(self, op):
        return self._files(op, "head")

    def resume(self, op, expected_base):
        """After a writer generation change, keep history while fencing older sessions."""
        with self._locked(op, resume_base=expected_base) as (root, state):
            _require(state["base"] == expected_base)
            _snapshot(root, state["base"])

    def base_files(self, op):
        return self._files(op, "base")

    def compare_and_set(self, op, old_digest, after):
        _require(isinstance(after, dict))
        after = after.copy()
        key = workspace.tree_digest(after)
        with self._locked(op) as (root, state):
            _require(
                op["kind"] == "agent"
                and isinstance(op["id"], str)
                and op["id"]
                and op["id"] not in state["writes"]
            )
            _require(state["head"] == old_digest and key != old_digest)
            _snapshot(root, old_digest)
            state["head"] = state["writes"][op["id"]] = key
            self._publish(root, state, after, op)
        return True

    def candidate_files(self, op, candidate):
        intent, manifest = op["intent"], candidate["manifest"]
        _require(
            op["kind"] == "deliver"
            and candidate["project_id"] == op["project_id"]
            and candidate["task_id"] == intent["task_id"]
            and candidate["id"] == intent["candidate_id"]
            and candidate["digest"] == intent["digest"] == digest(manifest)
            and manifest["repo"] == self.repo
            and manifest["base_sha"] == self.base_sha
        )
        files = self.read_tree(op, manifest["tree_sha256"])
        _require(workspace.tree(files) == manifest["files"])
        return files
