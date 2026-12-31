"""Verified public-source snapshots for the isolated reducer app.

Only files listed in the adjacent, locally reviewed ``app_pins.json``
manifest may be fetched, and only through :mod:`github_public` (``gh``)
and :mod:`catalog_source` (``cs``).  No shell, no model tools, no
arbitrary code and no generic raw GitHub / URL access: discovery uses
only the git-tree endpoint built from a strict ``owner/name`` plus the
branch-head tree SHA, and every content fetch goes through ``cs._get``
at fixed, revision-pinned paths taken exclusively from ``PINS``.

Public API:
    PINS                                     reviewed manifest (from app_pins.json)
    validate(snap)                           local-only shape/hash verification
    discover(repo, branch)                   head + tree survey of allowed paths
    download(adapter, repo, revision)        manifest byte verification
    fetch(repo, branch, revision, path)      fully verified snapshot dict
"""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import catalog_source as cs
from . import github_public as gh

__all__ = ["PINS", "validate", "discover", "download", "fetch"]

MAX_FILE_BYTES = 1024 * 1024  # hard cap per manifest file (1 MB)
MAX_WORKERS = 5  # concurrent cs._get calls, never more

SNAPSHOT_KEYS = frozenset(
    {
        "repo",
        "branch",
        "revision",
        "path",
        "text",
        "sha256",
        "license",
        "license_path",
        "adapter",
    }
)
_PIN_KEYS = frozenset({"repo", "revision", "root", "path", "license", "files"})
_REQUIRED_ADAPTERS = frozenset({"next", "react"})
_REGULAR_BLOB_MODES = frozenset({"100644", "100755"})

_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")


# ---------------------------------------------------------------------------
# Trusted manifest (the only local IO permitted in this module)
# ---------------------------------------------------------------------------


def _resolve_file(files, root, value, what, adapter):
    """Resolve a pin field to a full repo-relative key present in ``files``."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"pin {adapter!r}: {what} must be a non-empty string")
    if value in files:
        return value
    if root and (root + value) in files:
        return root + value
    raise ValueError(
        f"pin {adapter!r}: {what} {value!r} is not present in the manifest "
        f"files (root={root!r}); refusing to use an unpinned path"
    )


def _validate_pin(adapter, entry):
    if not isinstance(entry, dict):
        raise ValueError(f"pin {adapter!r} must be a JSON object")
    if set(entry) != _PIN_KEYS:
        raise ValueError(
            f"pin {adapter!r} keys must be exactly {sorted(_PIN_KEYS)}; got {sorted(entry)}"
        )
    repo = entry["repo"]
    if not isinstance(repo, str):
        raise ValueError(f"pin {adapter!r}: repo must be a string")
    gh._repo_parts(repo)  # raises ValueError unless strict owner/name
    revision = entry["revision"]
    if not isinstance(revision, str) or not _HEX40.fullmatch(revision):
        raise ValueError(f"pin {adapter!r}: revision must be 40 lowercase hex, got {revision!r}")
    root = entry["root"]
    if not isinstance(root, str) or (root and not root.endswith("/")):
        raise ValueError(f"pin {adapter!r}: root must be '' or a path ending in '/', got {root!r}")
    files = entry["files"]
    if not isinstance(files, dict) or not files:
        raise ValueError(f"pin {adapter!r}: files must be a non-empty object")
    for key, digest in files.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"pin {adapter!r}: file keys must be non-empty strings")
        if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
            raise ValueError(f"pin {adapter!r}: files[{key!r}] must be 64 lowercase hex, got {digest!r}")
    files = dict(files)
    path = _resolve_file(files, root, entry["path"], "path", adapter)
    license_path = _resolve_file(files, root, entry["license"], "license", adapter)
    return {
        "repo": repo,
        "revision": revision,
        "root": root,
        "path": path,
        "license": license_path,
        "files": files,
    }


def _load_pins():
    pins_path = Path(__file__).resolve().with_name("app_pins.json")
    try:
        with pins_path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except OSError as exc:
        raise ValueError(f"cannot read trusted manifest {pins_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"trusted manifest {pins_path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"trusted manifest {pins_path} must contain a JSON object")
    missing = _REQUIRED_ADAPTERS - set(raw)
    if missing:
        raise ValueError(f"trusted manifest {pins_path} is missing pins for {sorted(missing)}")
    return {adapter: _validate_pin(adapter, entry) for adapter, entry in raw.items()}


PINS = _load_pins()


# ---------------------------------------------------------------------------
# Local-only validation
# ---------------------------------------------------------------------------


def validate(snap):
    """Verify a snapshot's shape and hashes locally.  No network, no IO.

    Returns True when the snapshot is exactly the approved shape and every
    mandatory hash matches both the payload and the reviewed manifest.
    Raises ValueError with a precise reason otherwise.
    """
    if not isinstance(snap, dict):
        raise ValueError(f"snapshot must be a dict, got {type(snap).__name__}")
    if set(snap) != SNAPSHOT_KEYS:
        raise ValueError(f"snapshot keys must be exactly {sorted(SNAPSHOT_KEYS)}; got {sorted(snap)}")
    for key in SNAPSHOT_KEYS:
        if not isinstance(snap[key], str):
            raise ValueError(f"snapshot[{key!r}] must be a string")

    repo = snap["repo"]
    branch = snap["branch"]
    revision = snap["revision"]
    adapter = snap["adapter"]
    path = snap["path"]
    text = snap["text"]
    sha256 = snap["sha256"]
    license_text = snap["license"]
    license_path = snap["license_path"]

    gh._repo_parts(repo)  # strict owner/name, raises ValueError
    if not gh._branch_ok(branch):
        raise ValueError(f"invalid branch name: {branch!r}")
    if not _HEX40.fullmatch(revision):
        raise ValueError(f"revision must be 40 lowercase hex, got {revision!r}")
    if adapter not in PINS:
        raise ValueError(f"unknown adapter {adapter!r}; expected one of {sorted(PINS)}")
    pin = PINS[adapter]
    if path != pin["path"]:
        raise ValueError(
            f"path {path!r} is not the approved reducer path for adapter {adapter!r} ({pin['path']!r})"
        )
    if not _HEX64.fullmatch(sha256):
        raise ValueError(f"sha256 must be 64 lowercase hex, got {sha256!r}")

    computed = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if computed != sha256:
        raise ValueError(f"sha256 field {sha256} does not match the text payload ({computed})")
    expected = pin["files"][path]
    if sha256 != expected:
        raise ValueError(
            f"text sha256 {sha256} does not match the reviewed manifest hash "
            f"{expected} for {path!r} (adapter {adapter!r})"
        )

    if license_path != pin["license"]:
        raise ValueError(
            f"license_path {license_path!r} is not the approved license path "
            f"for adapter {adapter!r} ({pin['license']!r})"
        )
    license_digest = hashlib.sha256(license_text.encode("utf-8")).hexdigest()
    if license_digest != pin["files"][license_path]:
        raise ValueError(
            f"license sha256 {license_digest} does not match the reviewed "
            f"manifest hash {pin['files'][license_path]} for {license_path!r}"
        )
    return True


# ---------------------------------------------------------------------------
# Discovery (head + tree only)
# ---------------------------------------------------------------------------


def discover(repo, branch):
    """Survey ``repo``@``branch`` and return the allowed reducer paths.

    Returns ``{repo, branch, revision, paths, truncated}`` where ``paths``
    lists the approved reducer path of every adapter whose complete
    manifest is present in the tree as regular blobs.  Raises ValueError
    with guidance when no reviewed project matches.
    """
    owner, name = gh._repo_parts(repo)  # strict owner/name, raises ValueError
    if not isinstance(branch, str) or not gh._branch_ok(branch):
        raise ValueError(f"invalid branch name: {branch!r}")

    revision, tree_sha = gh.branch_head(repo, branch)
    if not isinstance(revision, str) or not _HEX40.fullmatch(revision):
        raise ValueError(
            f"branch head for {repo}@{branch} returned malformed revision "
            f"{revision!r}; expected 40 lowercase hex"
        )
    if not isinstance(tree_sha, str) or not _HEX40.fullmatch(tree_sha):
        raise ValueError(
            f"branch head for {repo}@{branch} returned malformed tree sha "
            f"{tree_sha!r}; expected 40 lowercase hex"
        )

    tree = gh._get(
        f"/repos/{owner}/{name}/git/trees/{tree_sha}?recursive=1",
        gh._TREE_LIMIT,
    )
    if not isinstance(tree, dict) or not isinstance(tree.get("tree"), list):
        raise ValueError(f"malformed tree response for {repo}@{revision}")
    truncated = bool(tree.get("truncated"))

    blobs = set()
    for entry in tree["tree"]:
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "blob" and entry.get("mode") in _REGULAR_BLOB_MODES:
            blobs.add(entry.get("path"))

    paths = []
    for adapter, pin in PINS.items():
        if set(pin["files"]) <= blobs:
            paths.append(pin["path"])

    if not paths:
        expected = "; ".join(
            f"{a}: repo={p['repo']} reviewed-revision={p['revision']} "
            f"reducer={p['path']} files={len(p['files'])}"
            for a, p in sorted(PINS.items())
        )
        message = (
            f"no matching reviewed project for {repo}@{branch} (revision "
            f"{revision}): none of the trusted manifests in app_pins.json have "
            f"all of their files present as regular blobs in this tree. "
            f"Expected one of: {expected}. Only a strict public owner/name "
            f"whose exact approved file bytes match the manifest may be used "
            f"(matching forks included); fetch() re-verifies every byte."
        )
        if truncated:
            message += (
                " Note: the recursive tree was truncated by the API, so the "
                "presence of all manifest files could not be confirmed."
            )
        raise ValueError(message)

    return {
        "repo": repo,
        "branch": branch,
        "revision": revision,
        "paths": paths,
        "truncated": truncated,
    }


# ---------------------------------------------------------------------------
# Manifest byte verification (cs._get only, <= 5 threads, <= 1 MB per file)
# ---------------------------------------------------------------------------


def download(adapter, repo, revision):
    """Fetch and hash-check every manifest file for ``adapter``.

    Returns ``{path: bytes}`` for the full repo-relative paths listed in
    PINS[adapter]["files"].  Any download error, oversize file or sha256
    mismatch raises ValueError; unapproved bytes are never returned.
    """
    if adapter not in PINS:
        raise ValueError(f"unknown adapter {adapter!r}; expected one of {sorted(PINS)}")
    gh._repo_parts(repo)
    if not isinstance(revision, str) or not _HEX40.fullmatch(revision):
        raise ValueError(f"revision must be 40 lowercase hex, got {revision!r}")

    files = PINS[adapter]["files"]
    results = {}
    failures = []

    def _fetch_one(path, expected):
        try:
            data = cs._get(repo, revision, path, MAX_FILE_BYTES)
        except Exception as exc:  # re-raised below with full context
            return path, None, f"cs._get failed: {exc!r}"
        if not isinstance(data, (bytes, bytearray)):
            return path, None, f"cs._get returned {type(data).__name__}, expected bytes"
        data = bytes(data)
        if len(data) > MAX_FILE_BYTES:
            return path, None, (f"size {len(data)} exceeds the {MAX_FILE_BYTES} byte per-file limit")
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected:
            return (
                path,
                None,
                (
                    f"sha256 mismatch: manifest requires {expected}, downloaded "
                    f"{digest}; these are not the reviewed bytes and must not be used"
                ),
            )
        return path, data, None

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = [pool.submit(_fetch_one, path, digest) for path, digest in sorted(files.items())]
        for future in as_completed(futures):
            path, data, error = future.result()
            if error is not None:
                failures.append(f"{path}: {error}")
            else:
                results[path] = data

    if failures:
        raise ValueError(
            f"manifest verification failed for adapter {adapter!r} at "
            f"{repo}@{revision}:\n  "
            + "\n  ".join(sorted(failures))
            + f"\nOnly bytes hashing to app_pins.json may be used. If the branch "
            f"moved, re-run discover({repo!r}, ...) and fetch with the current "
            f"revision; the reviewed revision for this adapter is "
            f"{PINS[adapter]['revision']}.",
        )
    return results


# ---------------------------------------------------------------------------
# Fully verified snapshot
# ---------------------------------------------------------------------------


def _adapter_for_path(path):
    matches = [a for a, pin in PINS.items() if pin["path"] == path]
    if not matches:
        raise ValueError(
            f"path {path!r} is not an approved reducer path in app_pins.json; "
            f"allowed: {sorted(p['path'] for p in PINS.values())}"
        )
    if len(matches) > 1:
        raise ValueError(f"path {path!r} is pinned by multiple adapters: {matches}")
    return matches[0]


def fetch(repo, branch, revision, path):
    """Return a validated snapshot for the approved reducer at ``path``.

    Re-runs discovery, requires the branch head to still equal ``revision``,
    downloads and hash-checks every manifest file for the adapter, then
    builds and locally validates the snapshot.  Only a fully verified
    snapshot is returned.
    """
    gh._repo_parts(repo)
    if not isinstance(branch, str) or not gh._branch_ok(branch):
        raise ValueError(f"invalid branch name: {branch!r}")
    if not isinstance(revision, str) or not _HEX40.fullmatch(revision):
        raise ValueError(f"revision must be 40 lowercase hex, got {revision!r}")
    adapter = _adapter_for_path(path)

    found = discover(repo, branch)
    if found["revision"] != revision:
        raise ValueError(
            f"incompatible revision: {repo}@{branch} head is now "
            f"{found['revision']}, not {revision}. Re-run "
            f"discover({repo!r}, {branch!r}) and call fetch with the current "
            f"revision; stale revisions are never fetched."
        )
    if path not in found["paths"]:
        raise ValueError(
            f"path {path!r} is not available for {repo}@{branch} at revision "
            f"{revision}: the complete reviewed manifest for adapter "
            f"{adapter!r} is not present as regular blobs in the tree. "
            f"discover() reported paths={found['paths']!r} "
            f"(truncated={found['truncated']})."
        )

    files = download(adapter, repo, revision)
    pin = PINS[adapter]

    try:
        text = files[pin["path"]].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"reducer {pin['path']!r} is not valid UTF-8: {exc}") from exc
    try:
        license_text = files[pin["license"]].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"license {pin['license']!r} is not valid UTF-8: {exc}") from exc

    snap = {
        "repo": repo,
        "branch": branch,
        "revision": revision,
        "path": pin["path"],
        "text": text,
        "sha256": hashlib.sha256(files[pin["path"]]).hexdigest(),
        "license": license_text,
        "license_path": pin["license"],
        "adapter": adapter,
    }
    validate(snap)
    return snap
