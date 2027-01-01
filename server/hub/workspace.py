"""In-memory change planning and reconciliation for one authorized repository."""

import hashlib
import json
import unicodedata

MAX_FILES = 2048
MAX_BYTES = 16 * 1024 * 1024
MAX_PATH_BYTES = 4096


class WorkspaceError(ValueError):
    """A fail-closed rejection. Messages never include paths or contents."""


class Unchanged(WorkspaceError):
    """The proposal was valid but leaves every byte as it was."""


def _check_path(path: object) -> None:
    # Control, format and surrogate characters are checked before encoding.
    if not isinstance(path, str) or any(
        unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in path
    ):
        raise WorkspaceError("invalid path")
    if (
        len(path.encode()) > MAX_PATH_BYTES
        or unicodedata.normalize("NFC", path) != path
        or "\\" in path
        or ":" in path  # drive letters and alternate data streams
    ):
        raise WorkspaceError("invalid path")
    for part in path.split("/"):
        # Trailing dots and spaces alias other names on some filesystems.
        if not part or part.endswith((".", " ")):
            raise WorkspaceError("invalid path")
        folded = part.casefold()
        if folded == ".git" or folded.startswith(".env"):
            raise WorkspaceError("protected path")


def _is_workflow(path: str) -> bool:
    # Existing workflows may be present and synced from upstream, never authored.
    return path.casefold().split("/")[:2] == [".github", "workflows"]


def _clashes(files: dict[str, bytes]) -> set[str]:
    """Return paths involved in file/directory or case-insensitive collisions."""
    kinds: dict[str, set[tuple[str, bool]]] = {}
    owners: dict[str, set[str]] = {}
    for path in files:
        parts = path.split("/")
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            key = unicodedata.normalize("NFC", prefix.casefold())
            kinds.setdefault(key, set()).add((prefix, depth == len(parts)))
            owners.setdefault(key, set()).add(path)
    return {path for key, found in kinds.items() if len(found) > 1 for path in owners[key]}


def _validated(files: dict[str, bytes]) -> dict[str, bytes]:
    if not isinstance(files, dict) or len(files) > MAX_FILES:
        raise WorkspaceError("invalid file map or file limit exceeded")
    result = dict(files)
    for path, data in result.items():
        _check_path(path)
        if not isinstance(data, bytes):
            raise WorkspaceError("invalid file data")
    if sum(map(len, result.values())) > MAX_BYTES:
        raise WorkspaceError("size limit exceeded")
    if _clashes(result):
        raise WorkspaceError("path collision")
    return result


def tree(files: dict[str, bytes]) -> dict[str, str]:
    return {path: hashlib.sha256(data).hexdigest() for path, data in _validated(files).items()}


def tree_digest(files: dict[str, bytes]) -> str:
    encoded = json.dumps(tree(files), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def propose(
    files: dict[str, bytes],
    changes: dict[str, bytes | None],
    *,
    repo: str,
    authorized_repo: str,
    root: str,
    plan_approved: bool,
    remaining: int,
    expected: str,
) -> dict[str, bytes]:
    """Return a new map with all changes applied, or raise without side effects."""
    if not isinstance(repo, str) or not repo or repo != authorized_repo:
        raise WorkspaceError("repository not authorized")
    if plan_approved is not True:
        raise WorkspaceError("plan not approved")
    if type(remaining) is not int or remaining <= 0:
        raise WorkspaceError("budget exhausted")
    before = _validated(files)
    if expected != tree_digest(before):
        raise WorkspaceError("workspace changed since planning")
    if root != ".":
        _check_path(root)
    if not isinstance(changes, dict) or not changes:
        raise WorkspaceError("no changes")

    result = dict(before)
    for path, data in changes.items():
        _check_path(path)
        if _is_workflow(path):
            raise WorkspaceError("workflow edits are not allowed")
        if root != "." and not path.startswith(f"{root}/"):
            raise WorkspaceError("change outside permitted root")
        if data is None:
            result.pop(path, None)
        else:
            result[path] = data

    result = _validated(result)
    if result == before:
        raise Unchanged("unchanged")
    return result


def merge(
    base: dict[str, bytes],
    local: dict[str, bytes],
    upstream: dict[str, bytes],
) -> tuple[dict[str, bytes], list[str]]:
    """Three-way file-level merge. Any conflict leaves local as it was."""
    base, local, upstream = map(_validated, (base, local, upstream))
    merged: dict[str, bytes] = {}
    conflicts: set[str] = set()
    for path in base.keys() | local.keys() | upstream.keys():
        old, ours, theirs = (side.get(path) for side in (base, local, upstream))
        if _is_workflow(path) and ours != old and ours != theirs:
            raise WorkspaceError("workflow edits are not allowed")
        if ours == theirs or theirs == old:
            value = ours
        elif ours == old:
            value = theirs
        else:
            conflicts.add(path)
            continue
        if value is not None:
            merged[path] = value

    conflicts |= _clashes(merged)
    if conflicts:
        return local, sorted(conflicts)
    return _validated(merged), []


def write_status(
    observed: dict[str, bytes],
    before_digest: str,
    after_digest: str,
    *,
    dispatched: bool,
) -> str:
    """Reconcile a write. A dispatched write is never eligible for retry."""
    current = tree_digest(observed)
    if current == after_digest:
        return "confirmed"
    if current == before_digest and dispatched is False:
        return "prepare"
    return "hold"
