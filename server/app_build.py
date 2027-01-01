from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Iterator

from . import app_source

INSTALL_TIMEOUT_MS = 150_000
BUILD_TIMEOUT_MS = 100_000
INSTALLER = "npm ci --ignore-scripts"
REGISTRY = "https://registry.npmjs.org/"
LANG_DEFAULT = "en_US.UTF-8"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"

_MODULE_DIR = pathlib.Path(__file__).resolve().parent
_PROFILE_PATH = _MODULE_DIR / "app_build.sb"
_SHARED_CACHE = _MODULE_DIR.parent / ".local" / "react-npm-cache"


class BuildError(RuntimeError):
    """Fail-closed build error."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _which(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise BuildError(f"{name} not found on PATH")
    return path


def _validate_lock(lock_bytes: bytes) -> int:
    try:
        lock = json.loads(lock_bytes.decode("utf-8"))
    except Exception as exc:
        raise BuildError(f"package-lock.json invalid JSON: {exc}") from exc
    if not isinstance(lock, dict) or lock.get("lockfileVersion") != 3:
        raise BuildError("package-lock.json must be lockfileVersion 3")
    packages = lock.get("packages")
    if not isinstance(packages, dict):
        raise BuildError("package-lock.json missing packages object")
    count = 0
    for key, meta in packages.items():
        if key == "":
            continue
        if not isinstance(meta, dict):
            raise BuildError(f"package entry not an object: {key!r}")
        if meta.get("link") is True:
            raise BuildError(f"link packages not allowed: {key!r}")
        resolved = meta.get("resolved")
        if not isinstance(resolved, str) or not resolved.startswith(REGISTRY):
            raise BuildError(f"resolved must start with {REGISTRY}: {key!r}")
        integrity = meta.get("integrity")
        if not isinstance(integrity, str) or not integrity.startswith("sha512-"):
            raise BuildError(f"integrity must start with sha512-: {key!r}")
        count += 1
    return count


def _run_bounded(
    argv: list[str],
    *,
    cwd: pathlib.Path,
    env: dict[str, str],
    timeout_ms: int,
    log_path: pathlib.Path,
) -> None:
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            rc = proc.wait(timeout=timeout_ms / 1000.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=5)
            raise BuildError(f"timeout after {timeout_ms} ms: {argv[0]}")
        if rc != 0:
            raise BuildError(f"exit {rc}: {argv[0]}")


class _Runtime:
    def __init__(
        self,
        *,
        adapter: str,
        pins: dict,
        temp_path: pathlib.Path,
        project_root: pathlib.Path,
        node_bin: str,
        install_info: dict,
    ) -> None:
        self._adapter = adapter
        self._pins = pins
        self._temp_path = temp_path
        self._project_root = project_root
        self._node_bin = node_bin
        self.install = install_info

    def render(self, source: str) -> tuple[pathlib.Path, dict]:
        if not isinstance(source, str):
            raise BuildError("source must be str")
        source_bytes = source.encode("utf-8")
        source_sha = _sha256(source_bytes)

        reducer_path = self._temp_path / self._pins["path"]
        if not reducer_path.is_file():
            raise BuildError(f"reducer path missing: {self._pins['path']}")
        reducer_path.write_bytes(source_bytes)
        if _sha256(reducer_path.read_bytes()) != source_sha:
            raise BuildError("source write verification failed")

        if self._adapter == "next":
            cli_rel = "node_modules/next/dist/bin/next"
            cli_args = ["build", "--no-lint"]
            out_rel = "out"
        elif self._adapter == "react":
            cli_rel = "node_modules/webpack/bin/webpack.js"
            cli_args = ["--config", "webpack.prod.js"]
            out_rel = "dist"
        else:
            raise BuildError(f"unknown adapter: {self._adapter}")

        cli_path = self._project_root / cli_rel
        if not cli_path.is_file():
            raise BuildError(f"build cli missing: {cli_rel}")
        out_dir = self._project_root / out_rel
        next_cache = self._project_root / ".next"

        for d in (next_cache, out_dir):
            if d.exists():
                shutil.rmtree(d)

        home = self._temp_path / ".build-home"
        tmpdir = self._temp_path / ".build-tmp"
        home.mkdir(parents=True, exist_ok=True)
        tmpdir.mkdir(parents=True, exist_ok=True)

        build_env = {
            "PATH": f"{pathlib.Path(self._node_bin).parent}:/usr/bin:/bin",
            "HOME": str(home),
            "TMPDIR": str(tmpdir),
            "LANG": LANG_DEFAULT,
            "NODE_ENV": "production",
            "NEXT_TELEMETRY_DISABLED": "1",
        }
        if self._adapter == "next":
            build_env["NEXT_PRIVATE_BUILD_WORKER"] = "1"

        if not _PROFILE_PATH.is_file():
            raise BuildError("app_build.sb profile missing")

        argv = [
            SANDBOX_EXEC,
            "-D",
            f"ROOT={self._temp_path}",
            "-D",
            f"NODE={self._node_bin}",
            "-f",
            str(_PROFILE_PATH),
            self._node_bin,
            str(cli_path),
            *cli_args,
        ]

        log_path = self._temp_path / ".build.log"
        start = time.monotonic()
        try:
            _run_bounded(
                argv,
                cwd=self._project_root,
                env=build_env,
                timeout_ms=BUILD_TIMEOUT_MS,
                log_path=log_path,
            )
        finally:
            with contextlib.suppress(OSError):
                log_path.unlink()
        build_ms = int((time.monotonic() - start) * 1000)

        index_path = out_dir / "index.html"
        if not index_path.is_file():
            raise BuildError(f"index.html missing in {out_dir}")
        entry_sha = _sha256(index_path.read_bytes())

        return out_dir, {
            "build_ms": build_ms,
            "entry_sha256": entry_sha,
            "source_sha256": source_sha,
        }


@contextlib.contextmanager
def workspace(v: dict) -> Iterator[_Runtime]:
    if sys.platform != "darwin":
        raise BuildError("only macOS is supported")

    snapshot = v.get("snapshot")
    if not isinstance(snapshot, dict):
        raise BuildError("v.snapshot must be a dict")
    app_source.validate(snapshot)

    adapter = snapshot.get("adapter")
    if adapter not in ("next", "react"):
        raise BuildError(f"unsupported adapter: {adapter!r}")
    pins = app_source.PINS.get(adapter)
    if not isinstance(pins, dict):
        raise BuildError(f"no pins for adapter: {adapter!r}")

    repo = snapshot.get("repo")
    revision = snapshot.get("revision")
    if not isinstance(repo, str) or not isinstance(revision, str):
        raise BuildError("snapshot repo/revision must be strings")

    downloaded = app_source.download(adapter, repo, revision)
    if not isinstance(downloaded, dict):
        raise BuildError("app_source.download returned non-dict")

    manifest_files = pins.get("files")
    if not isinstance(manifest_files, dict):
        raise BuildError("pins.files must be a dict")

    for path in downloaded:
        if path not in manifest_files:
            raise BuildError(f"downloaded file not in manifest: {path}")
    for path, expected in manifest_files.items():
        data = downloaded.get(path)
        if data is None:
            raise BuildError(f"manifest file not downloaded: {path}")
        if not isinstance(data, bytes):
            raise BuildError(f"downloaded file not bytes: {path}")
        if _sha256(data) != expected:
            raise BuildError(f"sha256 mismatch (download): {path}")

    tmp = tempfile.TemporaryDirectory(prefix="appbuild-", dir="/private/tmp")
    temp_path = pathlib.Path(tmp.name)
    try:
        for path, expected in manifest_files.items():
            dest = temp_path / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(downloaded[path])
            if _sha256(dest.read_bytes()) != expected:
                raise BuildError(f"sha256 mismatch (disk): {path}")

        root_rel = pins.get("root", "")
        if not isinstance(root_rel, str):
            raise BuildError("pins.root must be a string")
        project_root = (temp_path / root_rel).resolve() if root_rel else temp_path.resolve()

        if not (project_root / "package.json").is_file():
            raise BuildError("package.json missing at project root")
        lock_path = project_root / "package-lock.json"
        if not lock_path.is_file():
            raise BuildError("package-lock.json missing at project root")
        lock_bytes = lock_path.read_bytes()
        lock_sha = _sha256(lock_bytes)
        packages = _validate_lock(lock_bytes)

        node_bin = _which("node")
        npm_bin = _which("npm")

        home = temp_path / ".home"
        tmpdir = temp_path / ".tmp"
        prefix = temp_path / ".prefix"
        npmrc = temp_path / ".npmrc"
        for d in (home, tmpdir, prefix):
            d.mkdir(parents=True, exist_ok=True)
        npmrc.write_bytes(b"")

        cache_dir = _SHARED_CACHE
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            cache_dir = temp_path / ".npm-cache"
            cache_dir.mkdir(parents=True, exist_ok=True)

        install_env = {
            "PATH": f"{pathlib.Path(node_bin).parent}:/usr/bin:/bin",
            "HOME": str(home),
            "TMPDIR": str(tmpdir),
            "LANG": LANG_DEFAULT,
            "NPM_CONFIG_USERCONFIG": str(npmrc),
            "NPM_CONFIG_PREFIX": str(prefix),
            "npm_config_cache": str(cache_dir),
        }

        install_log = temp_path / ".install.log"
        argv = [
            npm_bin,
            "ci",
            "--ignore-scripts",
            "--no-fund",
            "--no-audit",
            f"--registry={REGISTRY}",
            "--fetch-retries=1",
        ]
        start = time.monotonic()
        try:
            _run_bounded(
                argv,
                cwd=project_root,
                env=install_env,
                timeout_ms=INSTALL_TIMEOUT_MS,
                log_path=install_log,
            )
        finally:
            with contextlib.suppress(OSError):
                install_log.unlink()
        install_ms = int((time.monotonic() - start) * 1000)

        install_info = {
            "adapter": adapter,
            "lock_sha256": lock_sha,
            "installer": INSTALLER,
            "install_ms": install_ms,
            "packages": packages,
        }

        yield _Runtime(
            adapter=adapter,
            pins=pins,
            temp_path=temp_path,
            project_root=project_root,
            node_bin=node_bin,
            install_info=install_info,
        )
    finally:
        tmp.cleanup()


def environment() -> dict:
    if sys.platform != "darwin":
        return {"ready": False, "reason": "only macOS is supported"}
    if not pathlib.Path(SANDBOX_EXEC).is_file():
        return {"ready": False, "reason": f"{SANDBOX_EXEC} not found"}
    if not _PROFILE_PATH.is_file():
        return {"ready": False, "reason": "app_build.sb profile not found next to module"}
    if shutil.which("node") is None:
        return {"ready": False, "reason": "node not found on PATH"}
    if shutil.which("npm") is None:
        return {"ready": False, "reason": "npm not found on PATH"}
    try:
        pins = app_source.PINS
        if not isinstance(pins, dict) or not pins:
            return {"ready": False, "reason": "app_source.PINS empty or invalid"}
        for adapter in ("next", "react"):
            p = pins.get(adapter)
            if not isinstance(p, dict) or not isinstance(p.get("files"), dict):
                return {"ready": False, "reason": f"app_source.PINS[{adapter!r}] invalid"}
    except Exception as exc:
        return {"ready": False, "reason": f"app_source unavailable: {exc}"}
    return {"ready": True, "reason": "ok"}
