"""Anonymous reads of public GitHub branch heads and bounded Git tree metadata."""

import http.client
import json
import re
from urllib.parse import quote, urlsplit

from .catalog_source import _SECRET_RE, _location

_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,120}", re.ASCII)
_SHA = re.compile(r"[0-9a-f]{40}")
_SMALL_LIMIT = 512 * 1024
_TREE_LIMIT = 16 * 1024 * 1024


def _repo_parts(value, allow_url=False):
    error = "Expected a strict owner/repo name or GitHub HTTPS URL."
    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or _SECRET_RE.search(value)
        or any(ord(c) < 33 or ord(c) == 127 for c in value)
        or "%" in value
        or "\\" in value
    ):
        raise ValueError(error)
    path = value
    if allow_url and "://" in value:
        if "?" in value or "#" in value:
            raise ValueError(error)
        try:
            parsed = urlsplit(value)
        except ValueError:
            raise ValueError(error) from None
        if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
            raise ValueError(error)
        path = parsed.path
        if path.endswith("/"):
            path = path[:-1]
        if path.endswith(".git"):
            path = path[:-4]
        if path.startswith("/"):
            path = path[1:]
    pieces = path.split("/")
    if len(pieces) != 2:
        raise ValueError(error)
    owner, repo = pieces
    if not _OWNER.fullmatch(owner) or not _REPO.fullmatch(repo) or not repo.strip("."):
        raise ValueError(error)
    return owner, repo


def _branch_ok(value):
    if not isinstance(value, str) or _SECRET_RE.search(value) or not _BRANCH.fullmatch(value):
        return False
    if value.startswith("-") or value.endswith(".") or "//" in value or ".." in value:
        return False
    for component in value.split("/"):
        if (
            not component
            or component.startswith((".", "-"))
            or component.endswith(".")
            or component.lower().endswith(".lock")
        ):
            return False
    return True


def _object(value):
    if not isinstance(value, dict):
        raise ValueError("GitHub returned an unexpected JSON shape.")
    return value


def _sha_ok(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _reject_constant(_value):
    raise ValueError("Invalid JSON constant")


def _get(path, limit):
    connection = http.client.HTTPSConnection("api.github.com", timeout=10)
    try:
        connection.request(
            "GET",
            path,
            headers={
                "User-Agent": "Relay-local/1",
                "Accept": "application/vnd.github+json",
            },
        )
        response = connection.getresponse()
        if response.status == 404:
            raise ValueError("GitHub resource not found. Check the repository and branch.")
        if response.status in (403, 429):
            raise ValueError("GitHub rate limit may be exhausted. Try again later.")
        if 300 <= response.status < 400:
            raise ValueError("GitHub redirects are not supported.")
        if response.status != 200:
            raise ValueError("GitHub request failed. Try again later.")
        body = response.read(limit + 1)
    except TimeoutError:
        raise ValueError("GitHub request timed out. Try again later.") from None
    except (http.client.HTTPException, OSError):
        raise ValueError("GitHub request failed. Check your connection.") from None
    finally:
        connection.close()
    if len(body) > limit:
        raise ValueError("GitHub response exceeded the size limit.")
    try:
        return json.loads(body, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise ValueError("GitHub returned malformed JSON.") from None


def inspect_repo(value: str) -> dict:
    owner, name = _repo_parts(value, allow_url=True)
    requested = f"{owner}/{name}"
    metadata = _object(_get(f"/repos/{requested}", _SMALL_LIMIT))
    full_name = metadata.get("full_name")
    try:
        _repo_parts(full_name)
    except ValueError:
        raise ValueError("GitHub returned an invalid repository name.") from None
    if full_name.lower() != requested.lower():
        raise ValueError("GitHub returned a different repository.")
    if metadata.get("private") is not False or metadata.get("visibility") != "public":
        raise ValueError("Only public GitHub repositories are supported.")
    default = metadata.get("default_branch")
    if not _branch_ok(default):
        raise ValueError("GitHub returned an invalid default branch.")
    canonical = full_name
    response = _get(f"/repos/{canonical}/branches?per_page=30", _SMALL_LIMIT)
    if not isinstance(response, list):
        raise ValueError("GitHub returned an invalid branch list.")
    branches = [default]
    for item in response[:30]:
        item = _object(item)
        branch = item.get("name")
        if not isinstance(branch, str):
            raise ValueError("GitHub returned an invalid branch entry.")
        if _branch_ok(branch) and branch not in branches:
            branches.append(branch)
    return {"repo": canonical, "default_branch": default, "branches": branches}


def branch_head(repo: str, branch: str) -> tuple[str, str]:
    owner, name = _repo_parts(repo)
    if not _branch_ok(branch):
        raise ValueError("Invalid branch name. Use a conservative Git ref name.")
    slug = f"{owner}/{name}"
    encoded = quote(branch, safe="")
    info = _object(_get(f"/repos/{slug}/branches/{encoded}", _SMALL_LIMIT))
    if info.get("name") != branch:
        raise ValueError("GitHub returned a different branch.")
    commit = _object(info.get("commit"))
    revision = commit.get("sha")
    commit_detail = _object(commit.get("commit"))
    tree_info = _object(commit_detail.get("tree"))
    tree_sha = tree_info.get("sha")
    if not _sha_ok(revision) or not _sha_ok(tree_sha):
        raise ValueError("GitHub returned an invalid commit or tree SHA.")
    return revision, tree_sha


def discover(repo: str, branch: str) -> dict:
    revision, tree_sha = branch_head(repo, branch)
    payload = _object(_get(f"/repos/{repo}/git/trees/{tree_sha}?recursive=1", _TREE_LIMIT))
    server_truncated = payload.get("truncated")
    entries = payload.get("tree")
    if (
        payload.get("sha") != tree_sha
        or type(server_truncated) is not bool
        or not isinstance(entries, list)
    ):
        raise ValueError("GitHub returned an invalid tree response.")
    candidates = set()
    for entry in entries:
        entry = _object(entry)
        size = entry.get("size")
        path = entry.get("path")
        if (
            entry.get("type") != "blob"
            or entry.get("mode") not in ("100644", "100755")
            or type(size) is not int
            or not 1 <= size <= 32768
            or not isinstance(path, str)
            or _SECRET_RE.search(path)
        ):
            continue
        try:
            _location(repo, revision, path)
            candidates.add(path)
        except ValueError:
            continue
    ordered = sorted(candidates)
    return {
        "repo": repo,
        "branch": branch,
        "revision": revision,
        "paths": ordered[:300],
        "truncated": server_truncated or len(ordered) > 300,
    }
