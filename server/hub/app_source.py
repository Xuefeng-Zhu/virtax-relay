"""Trusted worker reads pinned source bytes with a single-repository GitHub App token."""

import base64
import re
from contextlib import closing

from ..hub_build import authorize_source, valid_branch, valid_directory
from ..hub_delivery import DeliveryError, require
from ..hub_github import _InstallationWire, blob_id, in_scope, sha
from . import workspace


class _Reader(_InstallationWire):
    def _req(self, method, path, **kwargs):
        require(
            method == "GET"
            or (method == "POST" and path == f"/app/installations/{self.installation}/access_tokens"),
            "Read-only source",
        )
        try:
            return super()._req(method, path, **kwargs)
        except Exception:
            pass  # Drop provider details, including any credentials in callback errors.
        raise DeliveryError("GitHub source unavailable")

    def tree(self, revision):
        commit = self._get(f"{self.prefix}/git/commits/{sha(revision)}")
        require(
            isinstance(commit, dict)
            and commit.get("sha") == revision
            and isinstance(commit.get("tree"), dict),
            "Commit mismatch",
        )
        oid = sha(commit["tree"].get("sha"))
        result = self._get(f"{self.prefix}/git/trees/{oid}", params={"recursive": "1"})
        require(
            isinstance(result, dict)
            and result.get("sha") == oid
            and result.get("truncated") is False
            and isinstance(result.get("tree"), list)
            and len(result["tree"]) <= 100_000,
            "Incomplete Git tree",
        )
        entries = {}
        for row in result["tree"]:
            require(
                isinstance(row, dict)
                and isinstance(row.get("path"), str)
                and row["path"]
                and row["path"] not in entries,
                "Invalid tree entry",
            )
            entries[row["path"]] = row
        directory = self.source["directory"]
        if directory != ".":
            entry = entries.get(directory)
            require(
                entry and entry.get("type") == "tree" and entry.get("mode") == "040000",
                "Missing service directory",
            )
            sha(entry.get("sha"))
        return entries

    def blob(self, oid, size):
        data = self._get(f"{self.prefix}/git/blobs/{oid}")
        require(
            isinstance(data, dict)
            and data.get("sha") == oid
            and data.get("encoding") == "base64"
            and type(data.get("size")) is int
            and data["size"] == size
            and isinstance(data.get("content"), str),
            "Blob metadata mismatch",
        )
        encoded = data["content"].replace("\n", "").replace("\r", "")
        require(len(encoded) == 4 * ((size + 2) // 3), "Invalid blob length")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise DeliveryError("Invalid blob encoding") from None
        require(len(raw) == size and blob_id(raw) == oid, "Blob identity mismatch")
        return raw

    def files(self, revision):
        entries, total = {}, 0
        for path, row in self.tree(revision).items():
            if not in_scope(path, self.source["directory"]):
                continue
            if row.get("type") == "tree":
                require(row.get("mode") == "040000", "Invalid directory mode")
                sha(row.get("sha"))
                continue
            size = row.get("size")
            require(
                row.get("type") == "blob"
                and row.get("mode") in ("100644", "100755")
                and type(size) is int
                and size >= 0,
                "Unsupported source file",
            )
            total += size
            require(
                total <= workspace.MAX_BYTES and len(entries) < workspace.MAX_FILES,
                "Source exceeds workspace limits",
            )
            entries[path] = sha(row.get("sha")), size
        require(entries, "Empty service directory")
        workspace.tree(dict.fromkeys(entries, b""))
        return {path: self.blob(*spec) for path, spec in entries.items()}


def probe(source, app_jwt, guard):
    """Confirm a private branch and optional service directory without downloading files."""
    source = dict(source)
    branch = source["branch"]
    require(
        source["kind"] == "github"
        and re.fullmatch(r"[\w.-]+/[\w.-]+", source["repo"], re.ASCII)
        and all(part not in (".", "..") for part in source["repo"].split("/"))
        and valid_branch(branch)
        and valid_directory(source["directory"]),
        "Invalid repository, branch or directory",
    )
    if source["directory"] != ".":
        workspace._check_path(source["directory"])
    with closing(_Reader(source, app_jwt, guard)) as wire:
        wire.connect()
        tip = sha(wire._head(branch))
        if source["directory"] != ".":
            wire.tree(tip)
            require(wire._head(branch) == tip, "Branch moved during probe")
        wire.inspect()
        require(guard() is not False, "GitHub read revoked")
        return tip


class AppSource:
    def __init__(self, grant_reader, revision_reader, app_jwt):
        self.grant_reader, self.revision_reader, self.app_jwt = grant_reader, revision_reader, app_jwt

    def __call__(self, op, source):
        return self._read(op, source, lambda: self.grant_reader(op), repair=True)

    def read_merge(self, op):
        """Fetch the confirmed merge commit with the build job's read-only grant."""
        require(op.get("kind") == "build" and op["intent"].get("delivery_id"), "Expected a merge build")

        def scope():
            return self.grant_reader(op)

        return self._read(op, scope()["source"], scope, repair=False)

    def read_base(self, op, service_id=None):
        """Only read a commit recorded in the dispatch intent for this exact service."""
        require(op.get("kind") in ("base_init", "base"), "Expected a Base operation")

        def scope():
            if service_id is None:
                return self.grant_reader(op)
            return self.grant_reader(op, service_id=service_id)

        grant = scope()
        require("write_repo_id" not in grant, "Base access must be read-only")
        return self._read(op, grant["source"], scope, repair=False, service_id=service_id)

    def _read(self, op, source, scope, *, repair, service_id=None):
        source = dict(source)
        require(
            source["kind"] == "github" and op["project_id"] == source["project_id"],
            "Wrong project or source",
        )

        def guard():
            grant = scope()
            require(repair or "write_repo_id" not in grant, "Base access must be read-only")
            require(
                authorize_source(grant["source"], grant, repair=repair) == source, "Source grant changed"
            )

        guard()
        if repair:
            revision = sha(self.revision_reader(op, dict(source)))
        elif service_id is None:
            revision = sha(op["intent"]["commit_sha"])
        else:
            revision = sha(op["intent"]["base_inputs"][service_id]["sha"])
        with closing(_Reader(source, self.app_jwt, guard)) as wire:
            wire.connect()
            files = wire.files(revision)
            wire.inspect()
            guard()
            return revision, files
