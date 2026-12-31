"""Reusable loader for operator-reviewed public GitHub Next.js App Router archives.

Input is a plain directory exported from a PUBLIC git archive (no .git).  A
single npm app (at the repository root or nested) is discovered with no per-repo
configuration; its bounded TS/CSS source set is collected into a snapshot dict.
``validate`` re-checks a snapshot with no filesystem I/O.  This is defense in
depth on top of operator review, not a sandbox.  Error messages never include
source code, only repository-relative paths and short reason tags.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath

from .catalog_source import _SECRET_RE
from .github_public import _branch_ok, _repo_parts, _sha_ok

__all__ = ["discover", "validate"]

_ADAPTER = "next"
_MAX_FILES = 60
_MAX_BYTES = 190 * 1024

_ALLOWED_DEPS = {"react", "react-dom", "next"}
_NEXT_MAJORS = {15, 16}
_REACT_MAJORS = {18, 19}
_CODE_SUFFIXES = (".ts", ".tsx", ".js", ".jsx")
_SOURCE_SUFFIXES = {".css", ".ts", ".tsx", ".js", ".jsx"}
_LAYOUT_NAMES = {"layout.ts", "layout.tsx", "layout.js", "layout.jsx"}
_ROOT_DIRS = ("app/", "components/", "lib/", "hooks/", "pages/", "styles/")
_ENTRY_SUFFIXES = (".tsx", ".jsx", ".js")
_SIBLING_LAYOUT_NAMES = ("layout.tsx", "layout.jsx", "layout.js")
_SPECIAL_PAGE_NAMES = frozenset(n + s for n in ("_app", "_document") for s in _CODE_SUFFIXES)

def entry(root, paths):
    names = set(paths)
    cands = []
    for src in ("", "src/"):
        base = root + src
        for stem in (base + "app/page", base + "pages/index"):
            for suf in _ENTRY_SUFFIXES:
                cand = stem + suf
                if cand in names:
                    cands.append((cand, src == "src/"))
    if len(cands) != 1:
        _fail("expected exactly one app/page.* or pages/index.* entry under root %r, found %d" % (root, len(cands)))
    page_rel, src_mode = cands[0]
    prefix = root + ("src/" if src_mode else "")
    app_router = page_rel.startswith(prefix + "app/")
    for p in sorted(names):
        if not p.startswith(prefix):
            continue
        rest = p[len(prefix):]
        if app_router and rest.startswith("pages/"):
            _fail("mixed routers: %s uses app/ but pages/ exists (%s)" % (page_rel, p))
        if not app_router and rest.startswith("app/"):
            _fail("mixed routers: %s uses pages/ but app/ exists (%s)" % (page_rel, p))
        if rest.startswith("pages/api/"):
            _fail("pages/api routes are not supported: %s" % p)
        if PurePosixPath(p).name in ("_document.ts", "_document.tsx", "_document.js", "_document.jsx"):
            _fail("pages/_document is not supported: %s" % p)
    return page_rel, src_mode

def require_layout(snapshot):
    from pathlib import PurePosixPath
    root = snapshot["root"]
    files = snapshot["files"]
    page_rel, src_mode = entry(root, files)
    page = PurePosixPath(page_rel)
    parent = page.parent.name
    if parent == "pages" and page.stem == "index":
        return
    if parent == "app" and page.stem == "page":
        siblings = [n for n in _SIBLING_LAYOUT_NAMES
                    if str(page.parent / n) in files]
        if len(siblings) != 1:
            _fail("app/page requires exactly one sibling layout")
        return
    _fail("unsupported entry location")


def editable_sources(files):
    return sorted(
        p for p in files
        if p.endswith(_CODE_SUFFIXES)
        and PurePosixPath(p).name not in _LAYOUT_NAMES
        and PurePosixPath(p).name not in _SPECIAL_PAGE_NAMES
    )


_IGNORED_DIRS = {
    ".github",
    "docs",
    "node_modules",
    ".next",
    "tests",
    "test",
    "__tests__",
    "__mocks__",
    "e2e",
    "coverage",
    ".vscode",
    ".idea",
}
_TEST_DIRS = {"__tests__", "__mocks__", "tests", "test", "e2e", "fixtures"}
_SUSPICIOUS_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\..*)?|\.gitmodules|\.npmrc|id_rsa|id_ed25519"
    r"|[^/]*\.(?:pem|key|p12|pfx|keystore)|[^/]*credentials[^/]*)$",
    re.I,
)
_TEST_NAME_RE = re.compile(r".*\.(?:test|spec|stories)\.[a-z0-9]+$", re.I)
_ROUTE_NAME_RE = re.compile(r"(?:middleware|route)\.[jt]sx?")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_IMPORT_RE = re.compile(
    r"\b(?:import|export)\b[^'\"]*?\bfrom\s*['\"]([^'\"]+)['\"]"
    r"|\bimport\s*['\"]([^'\"]+)['\"]"
    r"|\b(?:require|import)\s*\(\s*['\"]([^'\"]+)['\"]\s*\)"
)
_URL_RE = re.compile(r"https?://[^\s'\"<>`\])}]*", re.I)
_CSS_BAD_RE = re.compile(r"@import[^;]*https?:|url\(\s*['\"]?https?:|expression\s*\(|javascript:", re.I)
_BAD_RES = (
    (re.compile(r"\beval\s*\("), "eval"),
    (re.compile(r"\bnew\s+Function\s*\("), "function construction"),
    (re.compile(r"\bfetch\s*\("), "network call"),
    (re.compile(r"\b(?:XMLHttpRequest|WebSocket|EventSource|sendBeacon|axios)\b"), "network API"),
    (re.compile(r"['\"]use\s+server['\"]"), "server action"),
    (
        re.compile(
            r"\bnode:|\bchild_process\b|\bprocess\s*\.|\bDeno\s*\.|\bBun\s*\."
            r"|__dirname\b|__filename\b"
        ),
        "filesystem/process API",
    ),
)
_SECRET = _SECRET_RE if hasattr(_SECRET_RE, "search") else re.compile(_SECRET_RE)
_SNAPSHOT_KEYS = {
    "repo",
    "branch",
    "revision",
    "root",
    "adapter",
    "license_path",
    "license",
    "files",
    "editable",
    "path",
    "text",
    "sha256",
    "next",
    "lock",
}


def _fail(msg: str) -> None:
    raise ValueError(msg)


def _repo_ok(repo: object) -> bool:
    if not isinstance(repo, str) or not repo:
        return False
    try:
        parts = _repo_parts(repo)
        return bool(parts) and all(isinstance(p, str) and p for p in parts)
    except Exception:
        return False


def _flag_ok(fn, value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return bool(fn(value))
    except Exception:
        return False


def _major(version: object) -> int:
    m = re.match(r"^[^\d]*(\d+)", str(version).strip())
    return int(m.group(1)) if m else -1


def _mit_ok(text: str) -> bool:
    low = text.lower()
    return "mit license" in low and "permission is hereby granted" in low


def _safe_rel(p: object) -> bool:
    if not isinstance(p, str) or not p or "\\" in p or "\x00" in p:
        return False
    pp = PurePosixPath(p)
    if pp.is_absolute() or pp.as_posix() != p:
        return False
    return ".." not in pp.parts


def _visible(rel: str) -> bool:
    return not any(c.lower() in _IGNORED_DIRS for c in PurePosixPath(rel).parts)


def _is_test(rel: str) -> bool:
    comps = PurePosixPath(rel).parts
    if any(c.lower() in _TEST_DIRS for c in comps[:-1]):
        return True
    return bool(_TEST_NAME_RE.match(comps[-1]))


def _forbidden_route(rel: str) -> bool:
    comps = PurePosixPath(rel).parts
    if any(len(c) > 2 and c.startswith("[") and c.endswith("]") for c in comps):
        return True
    return bool(_ROUTE_NAME_RE.fullmatch(comps[-1]))


def _check_spec(rel: str, spec: str, root_parts: tuple, alias_parts: tuple) -> None:
    if not spec or "\\" in spec or "\x00" in spec or spec.startswith("/"):
        _fail(f"invalid import in {rel}")
    if spec.startswith("@/"):
        parts, rest = list(alias_parts), spec[2:]
    elif spec.startswith("."):
        parts, rest = list(PurePosixPath(rel).parent.parts), spec
    else:
        if spec.split("/")[0] not in _ALLOWED_DEPS:
            _fail(f"external import in {rel}")
        return
    for seg in rest.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if not parts:
                _fail(f"import escapes app root in {rel}")
            parts.pop()
        else:
            parts.append(seg)
    if tuple(parts[: len(root_parts)]) != root_parts:
        _fail(f"import escapes app root in {rel}")


def _check_source(rel: str, text: str, root_parts: tuple, alias_parts: tuple) -> None:
    if _SECRET.search(text):
        _fail(f"credential signal in {rel}")
    if rel.endswith(_CODE_SUFFIXES) and re.search(r"\b(getServerSideProps|getInitialProps|getStaticProps|getStaticPaths)\b", text):
        _fail("%s: getServerSideProps/getInitialProps/getStaticProps/getStaticPaths are server data hooks and are not allowed (static export only)" % rel)
    if rel.endswith(".css"):
        if _CSS_BAD_RE.search(text):
            _fail(f"external reference in {rel}")
        return
    for rx, tag in _BAD_RES:
        if rx.search(text):
            _fail(f"forbidden {tag} in {rel}")
    for m in _URL_RE.finditer(text):
        if not m.group(0).lower().startswith("http://www.w3.org/"):
            _fail(f"external URL in {rel}")
    for m in _IMPORT_RE.finditer(text):
        spec = next((g for g in m.groups() if g), None)
        if spec is not None:
            _check_spec(rel, spec, root_parts, alias_parts)


def discover(folder: Path, repo: str, branch: str, revision: str) -> dict:
    """Build a snapshot from a reviewed public-archive directory.

    Raises ValueError on any violation (messages carry no source code).
    """
    if not _repo_ok(repo):
        _fail("invalid repository")
    if not _flag_ok(_branch_ok, branch):
        _fail("invalid branch")
    if not _flag_ok(_sha_ok, revision):
        _fail("invalid revision")
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        _fail("invalid source folder")

    entries: dict[str, Path] = {}
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        base = Path(dirpath)
        for dn in dirnames:
            st = (base / dn).lstat()
            if stat.S_ISLNK(st.st_mode):
                _fail("symlinks are not allowed")
            if dn == ".git":
                _fail("git metadata is not allowed")
        for fn in filenames:
            p = base / fn
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                _fail("suspicious file type")
            if fn == ".git":
                _fail("git metadata is not allowed")
            rel = p.relative_to(folder).as_posix()
            if _SUSPICIOUS_RE.search(rel):
                _fail("suspicious file name")
            entries[rel] = p

    lic_file = entries.get("LICENSE")
    if lic_file is None:
        _fail("missing root LICENSE")
    try:
        license_text = lic_file.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        _fail("LICENSE is not utf-8")
    if not _mit_ok(license_text):
        _fail("root LICENSE must be MIT")

    pkgs = [r for r in entries if PurePosixPath(r).name == "package.json" and _visible(r)]
    if len(pkgs) != 1:
        _fail("expected exactly one package.json")
    pkg_rel = pkgs[0]
    parent = PurePosixPath(pkg_rel).parent
    app_dir = "" if parent.as_posix() == "." else parent.as_posix()
    root = f"{app_dir}/" if app_dir else ""
    root_parts = tuple(app_dir.split("/")) if app_dir else ()

    lock_rel = root + "package-lock.json"
    if lock_rel not in entries:
        _fail("missing package-lock.json")
    page_rel, src_mode = entry(root, entries)

    try:
        pkg = json.loads(entries[pkg_rel].read_bytes().decode("utf-8"))
    except Exception:
        _fail("invalid package.json")
    if not isinstance(pkg, dict):
        _fail("invalid package.json")
    deps = pkg.get("dependencies")
    if not isinstance(deps, dict) or not deps or not set(deps) <= _ALLOWED_DEPS:
        _fail("dependencies must be limited to react, react-dom, next")
    if "next" not in deps or "react" not in deps:
        _fail("next and react are required")
    next_v = deps["next"]
    if not isinstance(next_v, str) or _major(next_v) not in _NEXT_MAJORS:
        _fail("next 15 or 16 required")
    for name in ("react", "react-dom"):
        if name in deps:
            v = deps[name]
            if not isinstance(v, str) or _major(v) not in _REACT_MAJORS:
                _fail("react 18 or 19 required")

    for rel in entries:
        if root and not rel.startswith(root):
            continue
        if _visible(rel) and _forbidden_route(rel):
            _fail("middleware, route handlers and dynamic segments are not allowed")

    prefixes = (root + "src/",) if src_mode else tuple(root + p for p in _ROOT_DIRS)
    alias_parts = root_parts + (("src",) if src_mode else ())
    files: dict[str, str] = {}
    total = 0
    for rel in sorted(entries):
        if not rel.startswith(prefixes):
            continue
        if not _visible(rel) or _is_test(rel):
            continue
        pp = PurePosixPath(rel)
        if pp.suffix not in _SOURCE_SUFFIXES or pp.name.endswith(".d.ts"):
            continue
        data = entries[rel].read_bytes()
        total += len(data)
        if len(files) >= _MAX_FILES or total > _MAX_BYTES:
            _fail("source scope exceeds limits")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            _fail("source files must be utf-8")
        _check_source(rel, text, root_parts, alias_parts)
        files[rel] = text
    if page_rel not in files:
        _fail("entry page not collectable")

    lock_sha = hashlib.sha256(entries[lock_rel].read_bytes()).hexdigest()
    editable = editable_sources(files)
    page_text = files[page_rel]
    snap = {
        "repo": repo,
        "branch": branch,
        "revision": revision,
        "root": root,
        "adapter": _ADAPTER,
        "license_path": "LICENSE",
        "license": license_text,
        "files": files,
        "editable": editable,
        "path": page_rel,
        "text": page_text,
        "sha256": hashlib.sha256(page_text.encode("utf-8")).hexdigest(),
        "next": next_v,
        "lock": lock_sha,
    }
    validate(snap)
    return snap


def validate(s: dict) -> None:
    """Re-verify a snapshot produced by ``discover`` without filesystem I/O.

    Checks exact keys, safe paths, types, digests, source-set membership and
    re-applies every code restriction.  Raises ValueError on any inconsistency.
    """
    if not isinstance(s, dict) or set(s) != _SNAPSHOT_KEYS:
        _fail("invalid snapshot keys")
    repo, branch, revision = s["repo"], s["branch"], s["revision"]
    if not _repo_ok(repo) or not _flag_ok(_branch_ok, branch) or not _flag_ok(_sha_ok, revision):
        _fail("invalid repo/branch/revision")
    root = s["root"]
    if not isinstance(root, str) or (root and (not root.endswith("/") or not _safe_rel(root[:-1]))):
        _fail("invalid root")
    if s["adapter"] != _ADAPTER or s["license_path"] != "LICENSE":
        _fail("invalid adapter or license path")
    lic = s["license"]
    if not isinstance(lic, str) or not _mit_ok(lic):
        _fail("invalid license")
    root_parts = tuple(root[:-1].split("/")) if root else ()

    files = s["files"]
    if not isinstance(files, dict) or not 1 <= len(files) <= _MAX_FILES:
        _fail("invalid files mapping")
    total = 0
    for k, v in files.items():
        if not _safe_rel(k) or not isinstance(v, str):
            _fail("invalid file entry")
        if root and not k.startswith(root):
            _fail("file outside app root")
        pp = PurePosixPath(k)
        if pp.suffix not in _SOURCE_SUFFIXES or pp.name.endswith(".d.ts"):
            _fail("invalid file type")
        if not _visible(k) or _is_test(k) or _forbidden_route(k):
            _fail("disallowed file")
        try:
            total += len(v.encode("utf-8"))
        except UnicodeEncodeError:
            _fail("invalid file encoding")
        if total > _MAX_BYTES:
            _fail("source scope exceeds limits")

    path = s["path"]
    if not isinstance(path, str) or path not in files:
        _fail("invalid entry path")
    valid_rel, src_mode = entry(root, files)
    if valid_rel != path:
        _fail("invalid entry path")
    if src_mode:
        if not all(k.startswith(root + "src/") for k in files):
            _fail("source set mismatch")
        alias_parts = root_parts + ("src",)
    else:
        prefixes = tuple(root + p for p in _ROOT_DIRS)
        if not all(k.startswith(prefixes) for k in files):
            _fail("source set mismatch")
        alias_parts = root_parts

    editable = s["editable"]
    expect = editable_sources(files)
    if not isinstance(editable, list) or editable != expect:
        _fail("invalid editable list")
    if not editable or sum(len(files[p].encode()) for p in editable) > 38000:
        _fail("editable sources must fit the 38 KB public context limit")

    text = s["text"]
    if not isinstance(text, str) or text != files[path]:
        _fail("entry text mismatch")
    sha = s["sha256"]
    if not isinstance(sha, str) or not _HEX64_RE.fullmatch(sha):
        _fail("invalid sha256")
    if sha != hashlib.sha256(text.encode("utf-8")).hexdigest():
        _fail("sha256 mismatch")
    next_v = s["next"]
    if not isinstance(next_v, str) or _major(next_v) not in _NEXT_MAJORS:
        _fail("invalid next version")
    lock = s["lock"]
    if not isinstance(lock, str) or not _HEX64_RE.fullmatch(lock):
        _fail("invalid lock digest")

    for k, v in files.items():
        _check_source(k, v, root_parts, alias_parts)
