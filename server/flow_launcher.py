import argparse
import http.client
import io
import os
import secrets
import sys
import tempfile
import zipfile
from pathlib import Path

import uvicorn

from . import agents, app, local, receiver
from .flow_gate import Gate
from .flow_source import discover
from .github_public import _repo_parts, _sha_ok

_MAX_PROJECTS = 10
_MAX_DOWNLOAD = 6 * 1024 * 1024
_MAX_ENTRIES = 450
_MAX_TOTAL = 20 * 1024 * 1024
_BLOCKED_ENV = (
    "RELAY_DATABASE_URL",
    "RELAY_OPERATORS_FILE",
    "RELAY_PUBLIC_IMPORT",
    "RELAY_PUBLIC_AGENT",
)


def _fetch_zip(owner: str, repo: str, sha: str) -> bytes:
    conn = http.client.HTTPSConnection("codeload.github.com", timeout=15)
    try:
        conn.request("GET", f"/{owner}/{repo}/zip/{sha}")
        resp = conn.getresponse()
        if resp.status != 200:
            raise ValueError(f"HTTP {resp.status} for {owner}/{repo}@{sha}")
        data = resp.read(_MAX_DOWNLOAD + 1)
        if len(data) > _MAX_DOWNLOAD:
            raise ValueError("archive exceeds 6MiB download cap")
        return data
    finally:
        conn.close()


def _extract(data: bytes, sha: str, dest: Path) -> Path:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        if zf.comment.decode("utf-8", "replace").strip() != sha:
            raise ValueError("archive comment does not match pinned revision")
        infos = zf.infolist()
        if len(infos) > _MAX_ENTRIES:
            raise ValueError("too many entries")
        if sum(i.file_size for i in infos) > _MAX_TOTAL:
            raise ValueError("total uncompressed size exceeds 20MiB")
        seen = set()
        root = None
        for info in infos:
            name = info.filename
            parts = Path(name).parts
            if not parts or name.startswith("/") or ".." in parts:
                raise ValueError(f"invalid or traversal path: {name!r}")
            kind = (info.external_attr >> 16) & 0o170000
            if kind == 0o120000:
                raise ValueError(f"symlink denied: {name!r}")
            if kind not in (0, 0o100000, 0o040000):
                raise ValueError(f"special entry denied: {name!r}")
            if name in seen:
                raise ValueError(f"duplicate entry: {name!r}")
            seen.add(name)
            if root is None:
                root = parts[0]
            elif parts[0] != root:
                raise ValueError("entries do not share a common root")
        if root is None:
            raise ValueError("empty archive")
        zf.extractall(dest)
    return dest / root


def load_project(value: str):
    name, _, sha = value.rpartition("@")
    owner, repo = _repo_parts(name, allow_url=True)
    if not _sha_ok(sha):
        raise ValueError(f"invalid revision: {value!r}")
    data = _fetch_zip(owner, repo, sha)
    tmp = tempfile.TemporaryDirectory()
    try:
        root = _extract(data, sha, Path(tmp.name))
        result = discover(root, f"{owner}/{repo}", "pinned", sha)
    except BaseException:
        tmp.cleanup()
        raise
    return result, tmp


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18974)
    parser.add_argument("--allow-one-run", action="store_true", required=True)
    parser.add_argument("--confirm-vibe-pro", action="store_true")
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        metavar="OWNER/REPO@SHA40",
        help="Only public MIT apps independently reviewed for local build and model sharing. Repeat for each approved revision.",
    )
    agents.add_arguments(parser)
    args = parser.parse_args()

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("interactive TTY required")
    for var in _BLOCKED_ENV:
        if var in os.environ:
            raise SystemExit(f"environment variable {var} is not allowed")

    if not 1024 <= args.port <= 65535:
        parser.error("Invalid loopback port")
    from .flow_api import environment

    state = environment()
    if not state["ready"]:
        parser.error(state["reason"])

    if not 1 <= len(args.project) <= _MAX_PROJECTS:
        parser.error(f"require 1..{_MAX_PROJECTS} --project OWNER/REPO@SHA40")

    pair = agents.from_args(parser, args)

    if args.confirm_vibe_pro:
        from .order_broker import _verify_allowance

        _verify_allowance()

    projects = []
    temps = []
    try:
        for value in args.project:
            project, tmp = load_project(value)
            projects.append(project)
            temps.append(tmp)

        directory = Path(__file__).resolve().parents[1] / ".local" / "public-next-reviewed"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with local.postgres(directory) as url, receiver.running(directory / "receiver", url):
            application = app.application(
                url,
                fleet=True,
                cloud=True,
                ci_folder=directory / "receiver",
                fleet_slots=2,
                fleet_tenant_slots=1,
            )
            service = application.state.workstreams
            permit = secrets.token_urlsafe(32)
            service.app_gate = Gate(service, pair, permit, projects)
            print(f"Local public project session http://127.0.0.1:{args.port}/")
            print("One-time approval: " + permit, flush=True)
            del permit
            uvicorn.run(
                application,
                host="127.0.0.1",
                port=args.port,
                proxy_headers=False,
                access_log=False,
            )
    finally:
        for tmp in temps:
            tmp.cleanup()


if __name__ == "__main__":
    main()
