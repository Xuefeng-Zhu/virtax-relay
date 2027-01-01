import base64
import binascii
import hashlib
from typing import Any, Callable
from urllib.parse import quote

import httpx2 as httpx
from fastapi import HTTPException

API_URL = "https://api.github.com"
MAX_BYTES = 256 * 1024
HEX = frozenset("0123456789abcdef")


def _deny(status: int, detail: str) -> None:
    raise HTTPException(status_code=status, detail=detail)


def _segment(value: str) -> str:
    parts = value.split("/")
    if any(not p or p in (".", "..") for p in parts):
        _deny(422, "invalid path")
    return "/".join(quote(p, safe="") for p in parts)


def _is_sha(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) in (40, 64)
        and all(c in HEX for c in value)
    )


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in HEX for c in value)


class AppWire:
    """GitHub REST adapter, mode="app". Fixed api.github.com, no persisted credentials."""

    mode = "app"

    def __init__(
        self,
        repo_id: int,
        repo: str,
        installation: int,
        token: Callable[[], str],
        check: Callable[[dict], bool] | None = None,
    ) -> None:
        if not isinstance(repo_id, int) or isinstance(repo_id, bool) or repo_id <= 0:
            raise ValueError("invalid repo_id")
        parts = repo.split("/") if isinstance(repo, str) else []
        if len(parts) != 2 or any(not p for p in parts):
            raise ValueError("invalid repo")
        if (
            not isinstance(installation, int)
            or isinstance(installation, bool)
            or installation <= 0
        ):
            raise ValueError("invalid installation")
        if not callable(token):
            raise ValueError("invalid token callable")
        if check is not None and not callable(check):
            raise ValueError("invalid check callable")
        self.repo_id = repo_id
        self.repo = repo
        self.installation = installation
        self._token = token
        self._check = check
        self._repo_path = "/".join(quote(p, safe="") for p in parts)
        self._owner = parts[0]
        self._http = httpx.Client(
            base_url=API_URL,
            timeout=httpx.Timeout(20.0, connect=10.0),
            trust_env=False,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._http.close()

    # -- transport ------------------------------------------------------

    def _req(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        body: dict | None = None,
    ) -> Any:
        try:
            auth = self._token()
            if not isinstance(auth, str) or not auth:
                _deny(502, "token unavailable")
            resp = self._http.request(
                method,
                path,
                params=params,
                json=body,
                headers={
                    "Authorization": f"Bearer {auth}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        except httpx.HTTPError:
            _deny(502, "github unreachable")
        if resp.status_code == 404:
            return None
        if resp.status_code < 200 or resp.status_code >= 300:
            _deny(502, "github request failed")
        try:
            return resp.json()
        except ValueError:
            _deny(502, "github response invalid")

    def _get(self, path: str, *, params: dict | None = None) -> Any:
        return self._req("GET", path, params=params)

    def _post(self, plan: dict, path: str, body: dict) -> Any:
        try:
            allowed = self._check is not None and self._check(plan) is True
        except Exception:
            allowed = False
        if not allowed:
            _deny(403, "write denied")
        data = self._req("POST", path, body=body)
        if data is None:
            _deny(502, "github write failed")
        return data

    # -- plan validation --------------------------------------------------

    def _valid_plan(self, plan: dict) -> None:
        if not isinstance(plan, dict):
            _deny(422, "invalid plan")
        try:
            repo_id = plan["repo_id"]
            repo = plan["repo"]
            base = plan["base"]
            revision = plan["revision"]
            head = plan["head"]
            path = plan["path"]
            sha256 = plan["sha256"]
            title = plan["title"]
            message = plan["message"]
            body = plan["body"]
        except KeyError:
            _deny(422, "invalid plan")
        if repo_id != self.repo_id or repo != self.repo:
            _deny(403, "plan repository mismatch")
        for value in (base, head, path, title, message):
            if not isinstance(value, str) or not value:
                _deny(422, "invalid plan")
            _segment(value)
        if not _is_sha(revision) or not _is_hex64(sha256):
            _deny(422, "invalid plan")
        if not isinstance(body, str):
            _deny(422, "invalid plan")

    # -- read endpoints ---------------------------------------------------

    def inspect(self) -> dict:
        data = self._get("/installation/repositories", params={"per_page": 2})
        repos = (data or {}).get("repositories") if isinstance(data, dict) else None
        if (
            not isinstance(repos, list)
            or len(repos) != 1
            or data.get("total_count") != 1
        ):
            _deny(403, "installation scope mismatch")
        entry = repos[0]
        if (
            entry.get("id") != self.repo_id
            or entry.get("full_name") != self.repo
            or entry.get("private") is not False
        ):
            _deny(403, "repository mismatch")
        branch = entry.get("default_branch")
        if not isinstance(branch, str) or not branch:
            _deny(502, "repository metadata invalid")
        return {
            "repo_id": self.repo_id,
            "repo": self.repo,
            "installation": self.installation,
            "mode": self.mode,
            "default_branch": branch,
        }

    def head(self, base: str) -> str | None:
        if not isinstance(base, str) or not base:
            _deny(422, "invalid ref")
        ref = _segment(base)
        data = self._get(f"/repos/{self._repo_path}/git/ref/heads/{ref}")
        if data is None:
            return None
        sha = (data.get("object") or {}).get("sha")
        if not _is_sha(sha):
            _deny(502, "ref invalid")
        return sha

    def issue(self, number: int) -> dict:
        if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
            _deny(422, "invalid issue number")
        data = self._get(f"/repos/{self._repo_path}/issues/{number}")
        if data is None:
            _deny(404, "issue not found")
        if "pull_request" in data:
            _deny(422, "not an issue")
        if data.get("number") != number or not isinstance(data.get("id"), int):
            _deny(502, "issue invalid")
        title = data.get("title")
        body = data.get("body")
        return {
            "number": number,
            "title": title if isinstance(title, str) else "",
            "body": body[:MAX_BYTES] if isinstance(body, str) else "",
            "issue_id": data["id"],
        }

    def content(self, path: str, sha: str) -> str:
        if not isinstance(path, str) or not path:
            _deny(422, "invalid path")
        if not _is_sha(sha):
            _deny(422, "invalid revision")
        data = self._get(
            f"/repos/{self._repo_path}/contents/{_segment(path)}",
            params={"ref": sha},
        )
        if (
            data is None
            or data.get("type") != "file"
            or data.get("encoding") != "base64"
        ):
            _deny(422, "content unavailable")
        if not isinstance(data.get("size"), int) or data["size"] > MAX_BYTES:
            _deny(413, "content too large")
        try:
            blob = base64.b64decode("".join((data.get("content") or "").split()), validate=True)
        except (binascii.Error, ValueError):
            _deny(502, "content decode failed")
        if len(blob) > MAX_BYTES:
            _deny(413, "content too large")
        try:
            return blob.decode("utf-8")
        except UnicodeDecodeError:
            _deny(422, "content not utf-8")

    # -- verification -----------------------------------------------------

    def lookup(self, plan: dict) -> dict | None:
        self._valid_plan(plan)
        repo = self._repo_path

        prs = self._get(
            f"/repos/{repo}/pulls",
            params={
                "state": "all",
                "head": f"{self._owner}:{plan['head']}",
                "per_page": 50,
            },
        )
        if not isinstance(prs, list):
            _deny(502, "github response invalid")
        if len(prs) > 1:
            _deny(409, "ambiguous pull requests")
        pr = prs[0] if prs else None

        ref = self._get(f"/repos/{repo}/git/ref/heads/{_segment(plan['head'])}")
        if pr is None and ref is None:
            return None

        if pr is not None:
            if pr.get("draft") is not False:
                raise HTTPException(status_code=409, detail="PR is draft")
            if pr.get("title") != plan.get("title"):
                raise HTTPException(status_code=409, detail="title mismatch")
            if pr.get("body") != plan.get("body"):
                raise HTTPException(status_code=409, detail="body mismatch")
            head = pr.get("head") or {}
            base = pr.get("base") or {}
            hrepo = head.get("repo") or {}
            brepo = base.get("repo") or {}
            if head.get("ref") != plan["head"]:
                _deny(409, "head ref mismatch")
            if (
                hrepo.get("id") != self.repo_id
                or hrepo.get("full_name") != self.repo
            ):
                _deny(409, "head repository mismatch")
            if base.get("ref") != plan["base"] or base.get("sha") != plan["revision"]:
                _deny(409, "base mismatch")
            if (
                brepo.get("id") != self.repo_id
                or brepo.get("full_name") != self.repo
            ):
                _deny(409, "base repository mismatch")
            commit = head.get("sha")
            number = pr.get("number")
            url = pr.get("html_url")
            state = "merged" if pr.get("merged") else pr.get("state")
            if ref is not None and (ref.get("object") or {}).get("sha") != commit:
                _deny(409, "ambiguous head")
        else:
            if self.head(plan["base"]) != plan["revision"]:
                _deny(409, "base mismatch")
            commit = (ref.get("object") or {}).get("sha")
            number = None
            url = None
            state = "branch"

        if not _is_sha(commit):
            _deny(502, "commit unresolved")
        if number is not None and not isinstance(number, int):
            _deny(502, "pull request invalid")
        if url is not None and not isinstance(url, str):
            _deny(502, "pull request invalid")
        if not isinstance(state, str) or not state:
            _deny(502, "pull request invalid")

        detail = self._get(f"/repos/{repo}/commits/{quote(commit, safe='')}")
        if detail is None or detail.get("sha") != commit:
            _deny(409, "commit mismatch")
        if (detail.get("commit") or {}).get("message") != plan["message"]:
            _deny(409, "commit message mismatch")
        parents = detail.get("parents") or []
        if len(parents) != 1 or (parents[0] or {}).get("sha") != plan["revision"]:
            _deny(409, "commit parents mismatch")
        files = detail.get("files") or []
        if len(files) != 1 or (files[0] or {}).get("filename") != plan["path"]:
            _deny(409, "changed files mismatch")

        text = self.content(plan["path"], commit)
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != plan["sha256"]:
            _deny(409, "content digest mismatch")

        return {"commit": commit, "number": number, "url": url, "state": state}

    # -- publish ----------------------------------------------------------

    def _guard(self, plan: dict) -> None:
        self.inspect()
        if self.head(plan["base"]) != plan["revision"]:
            _deny(409, "base moved")

    def write(self, plan: dict, source: str) -> dict:
        self._valid_plan(plan)
        if not isinstance(source, str):
            _deny(422, "invalid source")
        raw = source.encode("utf-8")
        if len(raw) > MAX_BYTES:
            _deny(413, "content too large")
        if hashlib.sha256(raw).hexdigest() != plan["sha256"]:
            _deny(409, "source digest mismatch")

        repo = self._repo_path
        head_ref = f"refs/heads/{plan['head']}"

        self._guard(plan)
        if self.head(plan["head"]) is not None or self.lookup(plan) is not None:
            _deny(409, "already published")

        self._guard(plan)
        _commit = self._get(f"/repos/{repo}/git/commits/{plan['revision']}")
        _base_tree = (_commit.get("tree") or {}).get("sha")
        if not _is_sha(_base_tree):
            raise HTTPException(status_code=422, detail="invalid base tree sha")
        self._guard(plan)
        tree = self._post(plan, f"/repos/{repo}/git/trees", {
            "base_tree": _base_tree,
            "tree": [{
                "path": plan["path"],
                "mode": "100644",
                "type": "blob",
                "content": source,
            }],
        })
        tree_sha = tree.get("sha")
        if not _is_sha(tree_sha):
            _deny(502, "tree invalid")

        self._guard(plan)
        commit = self._post(plan, f"/repos/{repo}/git/commits", {
            "message": plan["message"],
            "tree": tree_sha,
            "parents": [plan["revision"]],
        })
        commit_sha = commit.get("sha")
        if not _is_sha(commit_sha):
            _deny(502, "commit invalid")

        self._guard(plan)
        if self.head(plan["head"]) is not None:
            _deny(409, "head ref exists")
        self._post(plan, f"/repos/{repo}/git/refs",
                   {"ref": head_ref, "sha": commit_sha})

        found = self.lookup(plan)
        if found is None or found.get("commit") != commit_sha:
            _deny(502, "publish verification failed")

        self._guard(plan)
        if self.head(plan["head"]) != commit_sha:
            raise HTTPException(status_code=409, detail="head mismatch")
        pr = self._post(plan, f"/repos/{repo}/pulls", {
            "title": plan["title"],
            "head": plan["head"],
            "base": plan["base"],
            "body": plan["body"],
            "draft": False,
        })
        number = pr.get("number")
        if not isinstance(number, int):
            _deny(502, "pull request invalid")

        found = self.lookup(plan)
        if (
            found is None
            or found.get("number") != number
            or found.get("commit") != commit_sha
        ):
            _deny(502, "pull request verification failed")
        return found
