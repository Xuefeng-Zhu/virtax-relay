"""Isolated static-export build for reviewed flow snapshots."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from pathlib import Path, PurePosixPath

from .flow_source import validate
from .shop_build import BuildError, _env, _isolated_dirs, _run

KIT = Path(__file__).parent / "flow_kit"
PROJECT = Path(__file__).resolve().parents[1]
LOCK_SHA256 = "2325262fdf2d250e7e45cd58e729b9f9c114808f1ac3ec031b4354956abbe0be"

_FONT_IMPORT_RE = re.compile(
    r"^[ \t]*import\b[^\n]*?from\s*['\"]next/font/(?:google|local)['\"][^\n]*\r?\n?",
    re.M,
)
_FONT_CALL_RE = re.compile(
    r"const\s+([A-Za-z_$][\w$]*)\s*=\s*([A-Za-z_$][\w$]*)\s*\(\s*\{.*?\}\s*\)\s*;?",
    re.S,
)
_TAILWIND_RE = re.compile(r"@import\s+['\"]tailwindcss['\"]")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rel(s: dict, full: str) -> str:
    sroot = s.get("root") or ""
    if sroot:
        if not full.startswith(sroot):
            raise BuildError("file outside snapshot root")
        rel = full[len(sroot) :]
    else:
        rel = full
    p = PurePosixPath(rel)
    if not rel or p.is_absolute() or ".." in p.parts:
        raise BuildError("invalid file path")
    return rel


def _strip_fonts(src: str) -> str:
    """Drop next/font imports and neutralize simple font constant calls."""
    if "next/font" not in src:
        return src
    out, dropped = _FONT_IMPORT_RE.subn("", src)
    if dropped:
        imports = " ".join(_FONT_IMPORT_RE.findall(src))

        def neutralize(m):
            if not re.search(r"\b" + re.escape(m[2]) + r"\b", imports):
                return m[0]
            return f'const {m[1]} = {{variable:"",className:""}};'

        out = _FONT_CALL_RE.sub(neutralize, out)
    return out


def _stage(s: dict, root: Path, path, text) -> None:
    files = dict(s.get("files") or {})
    if path and text:
        if path not in (s.get("editable") or ()):
            raise BuildError("file is not editable")
        if path not in files:
            raise BuildError("edit target not in snapshot")
        files[path] = text
    for full, content in files.items():
        rel = _rel(s, full)
        dest = root.joinpath(*PurePosixPath(rel).parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        content = str(content)
        if PurePosixPath(rel).name in ("layout.tsx", "layout.jsx", "layout.js"):
            content = _strip_fonts(content)
        dest.write_text(content, encoding="utf-8")


def _write_configs(root: Path) -> None:
    alias = ["./src/*"] if (root / "src").is_dir() else ["./*"]
    tsconfig = {
        "compilerOptions": {
            "target": "ES2020",
            "lib": ["dom", "dom.iterable", "esnext"],
            "strict": True,
            "noEmit": True,
            "esModuleInterop": True,
            "module": "ESNext",
            "moduleResolution": "bundler",
            "resolveJsonModule": True,
            "isolatedModules": True,
            "jsx": "react-jsx",
            "incremental": True,
            "plugins": [{"name": "next"}],
            "paths": {"@/*": alias},
        },
        "include": ["**/*.ts", "**/*.tsx", ".next/types/**/*.ts"],
        "exclude": ["node_modules"],
    }
    (root / "tsconfig.json").write_text(json.dumps(tsconfig, indent=2) + "\n", encoding="utf-8")
    (root / "next.config.mjs").write_text(
        "const nextConfig = {\n"
        "  output: 'export',\n"
        "  trailingSlash: true,\n"
        "  images: { unoptimized: true },\n"
        "  experimental: { cpus: 1 },\n"
        "};\n\n"
        "export default nextConfig;\n",
        encoding="utf-8",
    )


def _copy_kit(root: Path) -> None:
    for name in ("package.json", "package-lock.json"):
        src = KIT / name
        if not src.is_file():
            raise BuildError("build kit incomplete")
        shutil.copy2(src, root / name)
    if _sha256((root / "package-lock.json").read_bytes()) != LOCK_SHA256:
        raise BuildError("package-lock hash mismatch")


def _find_tailwind_css(root: Path) -> str | None:
    for p in sorted(root.rglob("*.css")):
        if "node_modules" in p.parts:
            continue
        try:
            content = p.read_text(encoding="utf-8")
        except OSError:
            continue
        if _TAILWIND_RE.search(content):
            return str(p.relative_to(root))
    return None


def _step(argv: list, *, cwd: Path, env: dict, what: str) -> None:
    try:
        _run(argv, cwd=cwd, env=env)
    except Exception:
        raise BuildError(what) from None


def build(s: dict, root: Path, path=None, text=None) -> dict:
    validate(s)
    root = Path(root)
    if root.exists():
        if not root.is_dir() or any(root.iterdir()):
            raise BuildError("root must be an empty temporary directory")
    else:
        root.mkdir(parents=True)

    t0 = time.monotonic()
    home, tmp = _isolated_dirs()
    try:
        _stage(s, root, path, text)

        edited = bool(path and text)
        source = str(text) if edited else str(s.get("text") or "")
        source_sha256 = _sha256(source.encode("utf-8"))
        if edited:
            rel = _rel(s, path)
            staged = root.joinpath(*PurePosixPath(rel).parts)
            expected = _strip_fonts(source) if PurePosixPath(rel).name in ("layout.tsx", "layout.jsx", "layout.js") else source
            if not staged.is_file() or _sha256(staged.read_bytes()) != _sha256(expected.encode("utf-8")):
                raise BuildError("source hash mismatch")

        _write_configs(root)
        _copy_kit(root)
        css_rel = _find_tailwind_css(root)

        env = _env(home, tmp)
        _step(
            [
                "npm",
                "ci",
                "--offline",
                "--cache",
                str(PROJECT / ".local" / "shop-cache"),
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
            ],
            cwd=root,
            env=env,
            what="dependency install failed",
        )
        if css_rel is not None:
            shutil.copy2(KIT / "compile.mjs", root / "compile.mjs")
            _step(
                ["/bin/bash", str(KIT / "styles.sh"), str(root), css_rel],
                cwd=PROJECT,
                env=env,
                what="style compile failed",
            )
        _step(
            ["/bin/bash", str(KIT / "build.sh"), str(root), "--webpack"],
            cwd=PROJECT,
            env=env,
            what="build failed",
        )

        index = root / "out" / "index.html"
        if not index.is_file():
            raise BuildError("missing out/index.html")
        out = root / "out"
        return {
            "index_sha256": _sha256(index.read_bytes()),
            "source_sha256": source_sha256,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "routes": sum(1 for _ in out.rglob("*.html")),
        }
    finally:
        for d in (home, tmp):
            shutil.rmtree(d, ignore_errors=True)
