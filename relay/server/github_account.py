"""List the local GitHub CLI account’s public repositories using fixed GET requests."""

import json
import os
import re
import shutil
import subprocess

_HOSTNAME = "github.com"
_TIMEOUT = 12
_MAX_BYTES = 32 * 1024
_PAGE_SIZE = 50
_MAX_PAGE = 100
_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_PROJECTION = "map({full_name, private, visibility, owner: .owner.login})"


def _reject_constant(value: str) -> None:
    raise ValueError("GitHub API response contained an invalid JSON constant.")


def _run_gh(api_args: list[str]) -> bytes:
    exe = shutil.which("gh")
    if exe is None:
        raise ValueError("GitHub CLI 'gh' not found on PATH. Install it and run 'gh auth login'.")
    env = {"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"}
    for key in ("HOME", "PATH"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    try:
        proc = subprocess.run(
            [exe, "api", *api_args, "--hostname", _HOSTNAME, "--method", "GET"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_TIMEOUT,
            env=env,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("GitHub CLI request timed out. Check connectivity and retry.") from None
    except OSError:
        raise ValueError("Could not execute the GitHub CLI. Verify the installation.") from None
    if proc.returncode != 0:
        raise ValueError("GitHub CLI request failed. Run 'gh auth status' to check authentication.")
    if len(proc.stdout) > _MAX_BYTES:
        raise ValueError("GitHub API response exceeded the 32KiB limit. Refusing to parse.")
    return proc.stdout


def _get_json(api_args: list[str]) -> object:
    try:
        text = _run_gh(api_args).decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("GitHub API response was not valid UTF-8.") from None
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise ValueError("GitHub API response was not valid JSON. Check auth or proxy errors.") from None


def list_owned(page: int, expected_login: str) -> dict:
    """Public repos owned by the authenticated account. expected_login is controller-supplied and verified first."""
    if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= _MAX_PAGE:
        raise ValueError("page must be an integer between 1 and 100.")
    if not isinstance(expected_login, str) or not _LOGIN_RE.fullmatch(expected_login):
        raise ValueError("expected_login must be a conservative ASCII GitHub login.")
    try:
        login = _run_gh(["user", "--jq", ".login"]).decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ValueError("Could not read the authenticated login. Run 'gh auth status'.") from None
    if not _LOGIN_RE.fullmatch(login) or login.lower() != expected_login.lower():
        raise ValueError(
            "The authenticated GitHub account changed. Check the account before restarting Relay."
        )
    query = (
        "user/repos?visibility=public&affiliation=owner&sort=updated"
        f"&direction=desc&per_page={_PAGE_SIZE}&page={page}"
    )
    data = _get_json([query, "--jq", _PROJECTION])
    if not isinstance(data, list) or len(data) > _PAGE_SIZE:
        raise ValueError("Unexpected GitHub API response shape. Expected a repository list.")
    repos: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        full_name, owner = item.get("full_name"), item.get("owner")
        if item.get("private") is not False or item.get("visibility") != "public":
            continue
        if (
            not isinstance(full_name, str)
            or not isinstance(owner, str)
            or not _LOGIN_RE.fullmatch(owner)
        ):
            continue
        prefix = owner + "/"
        if owner.lower() != login.lower() or not full_name.lower().startswith(prefix.lower()):
            continue
        if not _REPO_NAME_RE.fullmatch(full_name[len(prefix) :]) or not full_name[len(prefix) :].strip(
            "."
        ):
            continue
        if full_name not in repos:
            repos.append(full_name)
    return {"login": login, "repos": repos, "more": len(data) == _PAGE_SIZE and page < _MAX_PAGE}
