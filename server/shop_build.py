"""Shop staging and build helpers (Python 3.13)."""

import hashlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath

MANIFEST_SHA256 = "268fe5b9df3fbde250326400ad0c5cb9529b2775eb4c30c09baf1f36369a7b36"
TIMEOUT_SECONDS = 115.0
TOTAL_TESTS = 35
TESTS_RE = re.compile(rb"Tests:\s+35 passed,\s+35 total")

_HERE = Path(__file__).resolve().parent
ASSETS = _HERE / "shop_assets"
UPSTREAM = ASSETS / "upstream"
MANIFEST = ASSETS / "upstream.sha256"
PROJECT = Path(__file__).resolve().parents[1]


class BuildError(RuntimeError):
    """A stage/build step failed; raw subprocess output is never exposed."""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _env(home: Path, tmp: Path) -> dict[str, str]:
    # Fresh stripped environment: PATH/HOME/LANG/TMPDIR only.
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "TMPDIR": str(tmp),
    }


def _run(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[bytes, bytes]:
    proc = subprocess.Popen(
        argv,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.communicate()
        raise BuildError("subprocess timed out") from None
    if proc.returncode != 0:
        raise BuildError(f"subprocess failed: {Path(argv[0]).name}")
    return out, err


def _isolated_dirs() -> tuple[Path, Path]:
    return (
        Path(tempfile.mkdtemp(prefix="shop-home-")),
        Path(tempfile.mkdtemp(prefix="shop-tmp-")),
    )


def _manifest_entries() -> list[tuple[str, str]]:
    if _sha256_file(MANIFEST) != MANIFEST_SHA256:
        raise BuildError("manifest sha256 mismatch")
    entries: list[tuple[str, str]] = []
    for raw in MANIFEST.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        digest, sep, name = line.partition("  ")
        if not sep or not re.fullmatch(r"[0-9a-f]{64}", digest) or not name.startswith("./"):
            raise BuildError("malformed manifest line")
        entries.append((digest, name[2:]))
    return entries


def _safe_parts(rel: str) -> tuple[str, ...] | None:
    if not rel or rel.startswith("/") or "\\" in rel:
        return None
    parts = PurePosixPath(rel).parts
    if not parts or ".." in parts:
        return None
    return parts


def stage(root: Path) -> str:
    root = Path(root)
    if root.exists():
        if not root.is_dir() or any(root.iterdir()):
            raise BuildError("root must be an empty directory")
    else:
        root.mkdir(parents=True)

    upstream_root = UPSTREAM.resolve()
    staged = 0
    for digest, rel in _manifest_entries():
        parts = _safe_parts(rel)
        if parts is None:
            raise BuildError("unsafe path in manifest")
        if parts[0] in (".github", ".gitignore"):
            continue
        target = UPSTREAM.joinpath(*parts)
        node = UPSTREAM
        for part in parts:
            node = node / part
            if node.is_symlink():
                raise BuildError("symlink in upstream path")
        if not target.resolve().is_relative_to(upstream_root) or not target.is_file():
            raise BuildError("not a plain file under upstream")
        if _sha256_file(target) != digest:
            raise BuildError("upstream content hash mismatch")
        dest = root.joinpath(*parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, dest)
        staged += 1
    if staged == 0:
        raise BuildError("no files staged")

    home, tmp = _isolated_dirs()
    try:
        (home / ".npmrc").write_text("", encoding="utf-8")  # blank npmrc, isolated HOME
        _run(
            ["git", "apply", "--whitespace=error-all", str(ASSETS / "font-build-only.diff")],
            cwd=root,
            env=_env(home, tmp),
        )
        shutil.copyfile(root / "src" / "app" / "globals.css", root / "original.css")
        shutil.copyfile(ASSETS / "compile.mjs", root / "compile.mjs")
        cache = PROJECT / ".local" / "shop-cache"
        cache.mkdir(parents=True, exist_ok=True)
        _run(
            [
                "npm",
                "ci",
                "--offline",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--cache",
                str(cache),
            ],
            cwd=root,
            env=_env(home, tmp),
        )
        return _sha256_file(root / "package-lock.json")
    finally:
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(tmp, ignore_errors=True)


def build(root: Path, source: str) -> dict:
    root = Path(root)
    started = time.monotonic()
    source_bytes = source.encode("utf-8")
    source_sha = hashlib.sha256(source_bytes).hexdigest()

    tsx = root / "src" / "components" / "AddToCartButton.tsx"
    tsx.write_bytes(source_bytes)

    for name in (".next", "out"):  # remove only temporary build artifacts
        artifact = root / name
        if artifact.is_symlink() or artifact.is_file():
            artifact.unlink()
        elif artifact.is_dir():
            shutil.rmtree(artifact)

    shutil.copyfile(root / "original.css", root / "src" / "app" / "globals.css")

    home, tmp = _isolated_dirs()
    jest_log = b""
    try:
        for argv in (
            ["/bin/bash", str(ASSETS / "styles.sh"), str(root)],
            ["/bin/bash", str(ASSETS / "build.sh"), str(root), "--webpack"],
            ["/bin/bash", str(ASSETS / "jest.sh"), str(root)],
        ):
            out, err = _run(argv, cwd=PROJECT, env=_env(home, tmp))
            if argv[1].endswith("jest.sh"):
                jest_log = out + err
    finally:
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(tmp, ignore_errors=True)

    index = root / "out" / "index.html"
    if not index.is_file():
        raise BuildError("missing out/index.html")
    if not TESTS_RE.search(jest_log):
        raise BuildError("jest did not report 35 passed, 35 total")
    if _sha256_file(tsx) != source_sha:
        raise BuildError("AddToCartButton.tsx changed during build")

    return {
        "source_sha256": source_sha,
        "index_sha256": _sha256_file(index),
        "tests": TOTAL_TESTS,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }
