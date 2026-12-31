"""Read-only discovery and snapshotting of public GitHub HTML form pages.

Repository content is fetched anonymously, parsed with html.parser and kept
as plain data.  Repository code is never executed, rendered or displayed.
"""

from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser

from . import catalog_source as cs
from . import github_public as gh

_MAX_PATHS = 300
_MAX_PATH_LEN = 180
_MAX_HTML_BYTES = 24000
_MAX_LICENSE_BYTES = 4096
_MAX_TAG_LEN = 420
_MAX_FIELDS = 40

_LICENSE_NAMES = ("LICENSE", "LICENSE.md", "LICENSE.txt")
_EDITABLE_TYPES = frozenset({"text", "tel", "email", "search"})
_ALLOWED_ATTRS = frozenset(
    {
        "id",
        "type",
        "name",
        "class",
        "placeholder",
        "autocomplete",
        "data-sb-validations",
        "aria-label",
        "aria-describedby",
    }
)

_ID_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_SEG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_HEX40_RE = re.compile(r"[0-9a-f]{40}")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_BIDI_RE = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")

_SNAP_KEYS = frozenset(
    {
        "repo",
        "branch",
        "revision",
        "path",
        "sha256",
        "text",
        "license",
        "license_path",
        "fields",
    }
)
_FIELD_KEYS = frozenset({"id", "kind", "tag"})


def _repo_parts_checked(repo):
    if not isinstance(repo, str):
        raise ValueError("invalid repo: expected strict github owner/name")
    try:
        parts = gh._repo_parts(repo)
    except Exception:
        raise ValueError("invalid repo: expected strict github owner/name") from None
    if (
        not isinstance(parts, (tuple, list))
        or len(parts) != 2
        or not all(isinstance(p, str) and p for p in parts)
    ):
        raise ValueError("invalid repo: expected strict github owner/name")
    return parts[0], parts[1]


def _path_ok(path):
    if not isinstance(path, str) or not path or len(path) > _MAX_PATH_LEN:
        return False
    if not path.isascii():
        return False
    low = path.lower()
    if not (low.endswith(".htm") or low.endswith(".html")):
        return False
    if ".." in path:
        return False
    for seg in path.split("/"):
        if not _SEG_RE.fullmatch(seg):
            return False
    if cs._SECRET_RE.search(path):
        return False
    return True


def _check_text_safe(text, what, allow_cr=False):
    if cs._SECRET_RE.search(text):
        raise ValueError(f"{what} contains forbidden patterns")
    if _BIDI_RE.search(text):
        raise ValueError(f"{what} contains unicode bidi characters")
    for ch in text:
        o = ord(ch)
        if o < 0x20 and ch not in "\n\t" and not (allow_cr and ch == "\r"):
            raise ValueError(f"{what} contains unsafe control characters")
        if 0x7F <= o <= 0x9F:
            raise ValueError(f"{what} contains unsafe control characters")


def _check_html_text(text):
    if not isinstance(text, str):
        raise ValueError("html must be text")
    data = text.encode("utf-8")
    if not 1 <= len(data) <= _MAX_HTML_BYTES:
        raise ValueError("html size out of range (1..24000 bytes)")
    if "\x00" in text or "\r" in text:
        raise ValueError("html contains NUL or CR")
    if not text.endswith("\n"):
        raise ValueError("html must end with LF line endings")
    _check_text_safe(text, "html")


def _decode_html(raw):
    if not isinstance(raw, (bytes, bytearray)):
        raise ValueError("unexpected file content")
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("html is not valid UTF-8") from None
    _check_html_text(text)
    return text


class _FormParser(HTMLParser):
    """Collects editable <input> fields inside qualifying <form> elements."""

    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.source = source
        self.form_stack = []  # True where the innermost open form lacks novalidate
        self.candidates = []
        self.seen_ids = set()
        self.id_counts = {}  # init in __init__; global duplicate-id counts across all tags

    def _fail(self, message):
        if not hasattr(self, "skipped"):
            self.skipped = []
        self.skipped.append(message)
        return None

    def _count_ids(self, attrs):
        for name, value in attrs:
            if name == "id" and value:
                self.id_counts[value] = self.id_counts.get(value, 0) + 1

    def handle_starttag(self, tag, attrs):
        self._count_ids(attrs)
        if tag == "form":
            names = [name for name, _ in attrs]
            self.form_stack.append("novalidate" not in names)
        elif tag == "input":
            self._handle_input(attrs, self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        self._count_ids(attrs)
        if tag == "input":
            self._handle_input(attrs, self.get_starttag_text())
        # a self-closing <form/> scopes nothing

    def handle_endtag(self, tag):
        if tag == "form" and self.form_stack:
            self.form_stack.pop()

    def _handle_input(self, attrs, tag_text):
        if not self.form_stack or not self.form_stack[-1]:
            return
        names = [name for name, _ in attrs]
        attr = dict(attrs)
        kind = (attr.get("type") or "text").strip().lower()
        if kind not in _EDITABLE_TYPES:
            return  # not an editable field; leave it alone
        if len(set(names)) != len(names):
            self._fail("duplicate attribute on editable input")
            return
        for name in names:
            if name not in _ALLOWED_ATTRS:
                self._fail(f"unsupported attribute {name!r} on editable input")
                return
        if tag_text is None or len(tag_text) > _MAX_TAG_LEN:
            self._fail("editable input tag exceeds 420 characters")
            return
        if "\n" in tag_text:
            self._fail("editable input tag must be single-line")
            return
        if tag_text.count("<") != 1 or tag_text.count(">") != 1:
            self._fail("markup inside editable input tag")
            return
        if self.source.count(tag_text) != 1:
            self._fail("editable input tag literal is not unique in source")
            return
        field_id = attr.get("id")
        if not field_id or not _ID_RE.fullmatch(field_id):
            self._fail("editable input needs a conservative ascii id starting with a letter")
            return
        if field_id in self.seen_ids:
            self._fail(f"duplicate field id {field_id!r}")
            return
        self.seen_ids.add(field_id)
        self.candidates.append({"id": field_id, "kind": kind, "tag": tag_text})


def fields(text):
    """Return [{'id', 'kind', 'tag'}] for the editable fields of an HTML page."""
    _check_html_text(text)
    parser = _FormParser(text)
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        raise ValueError("html could not be parsed") from None
    items = [c for c in parser.candidates if parser.id_counts.get(c.get("id"), 0) == 1]
    if not 1 <= len(items) <= _MAX_FIELDS:
        raise ValueError("expected 1..40 editable form fields")
    return items


def discover(repo, branch):
    """List candidate form pages of a public repo branch."""
    owner, name = _repo_parts_checked(repo)
    if not isinstance(branch, str) or not gh._branch_ok(branch):
        raise ValueError("invalid branch")
    revision, tree_sha = gh.branch_head(repo, branch)
    if not isinstance(revision, str) or not _HEX40_RE.fullmatch(revision):
        raise ValueError("unexpected revision from branch head")
    if not isinstance(tree_sha, str) or not _HEX40_RE.fullmatch(tree_sha):
        raise ValueError("unexpected tree sha from branch head")
    tree = gh._get(
        f"/repos/{owner}/{name}/git/trees/{tree_sha}?recursive=1",
        gh._TREE_LIMIT,
    )
    if not isinstance(tree, dict) or not isinstance(tree.get("tree"), list):
        raise ValueError("unexpected tree response shape")
    if tree.get("sha") != tree_sha:
        raise ValueError("tree sha mismatch")
    truncated = tree.get("truncated", False)
    if not isinstance(truncated, bool):
        raise ValueError("unexpected tree response shape")
    paths = []
    for entry in tree["tree"]:
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != "blob" or entry.get("mode") != "100644":
            continue
        path = entry.get("path")
        size = entry.get("size")
        if not _path_ok(path):
            continue
        if not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= _MAX_HTML_BYTES:
            continue
        paths.append(path)
    unique = sorted(set(paths))
    truncated = truncated or len(unique) > _MAX_PATHS
    return {
        "repo": repo,
        "branch": branch,
        "revision": revision,
        "paths": unique[:_MAX_PATHS],
        "truncated": truncated,
    }


def _fetch_license(repo, revision):
    for name in _LICENSE_NAMES:
        raw = cs._get(repo, revision, name, _MAX_LICENSE_BYTES + 1, missing_ok=True)
        if raw is None:
            continue
        if not isinstance(raw, (bytes, bytearray)):
            raise ValueError("unexpected license content")
        data = bytes(raw)
        if not 1 <= len(data) <= _MAX_LICENSE_BYTES:
            raise ValueError("license size out of range (1..4096 bytes)")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("license is not valid UTF-8") from None
        _check_text_safe(text, "license", allow_cr=True)
        cs._check_license(text)
        return text, name
    raise ValueError("no root MIT LICENSE, LICENSE.md or LICENSE.txt found")


def fetch(repo, branch, revision, path):
    """Snapshot one discovered form page pinned to an exact revision."""
    info = discover(repo, branch)
    if info["revision"] != revision:
        raise ValueError("revision is not the current branch head")
    if not isinstance(path, str) or path not in info["paths"]:
        raise ValueError("path is not a discovered form page")
    raw = cs._get(repo, revision, path, _MAX_HTML_BYTES + 1, missing_ok=False)
    if raw is None:
        raise ValueError("file could not be read at pinned revision")
    text = _decode_html(raw)
    license_text, license_path = _fetch_license(repo, revision)
    snap = {
        "repo": repo,
        "branch": branch,
        "revision": revision,
        "path": path,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "text": text,
        "license": license_text,
        "license_path": license_path,
        "fields": fields(text),
    }
    validate(snap)
    return snap


def validate(snap):
    """Re-verify a snapshot offline, against its own contents only."""
    if not isinstance(snap, dict) or set(snap.keys()) != _SNAP_KEYS:
        raise ValueError("snapshot must have exactly the expected keys")
    for key in ("repo", "branch", "revision", "path", "sha256", "text", "license", "license_path"):
        if not isinstance(snap[key], str):
            raise ValueError(f"snapshot field {key!r} must be a string")
    items = snap["fields"]
    if not isinstance(items, list):
        raise ValueError("snapshot field 'fields' must be a list")
    for it in items:
        if (
            not isinstance(it, dict)
            or set(it.keys()) != _FIELD_KEYS
            or not all(isinstance(it[k], str) for k in ("id", "kind", "tag"))
        ):
            raise ValueError("invalid field entry in snapshot")
    _repo_parts_checked(snap["repo"])
    if not gh._branch_ok(snap["branch"]):
        raise ValueError("invalid branch")
    if not _HEX40_RE.fullmatch(snap["revision"]):
        raise ValueError("invalid revision")
    if not _path_ok(snap["path"]):
        raise ValueError("invalid path")
    if not _HEX64_RE.fullmatch(snap["sha256"]):
        raise ValueError("invalid sha256")
    text = snap["text"]
    _check_html_text(text)
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != snap["sha256"]:
        raise ValueError("sha256 mismatch")
    if snap["license_path"] not in _LICENSE_NAMES:
        raise ValueError("invalid license path")
    license_text = snap["license"]
    if not 1 <= len(license_text.encode("utf-8")) <= _MAX_LICENSE_BYTES:
        raise ValueError("license size out of range (1..4096 bytes)")
    _check_text_safe(license_text, "license", allow_cr=True)
    cs._check_license(license_text)
    if fields(text) != items:
        raise ValueError("fields do not match html content")
    return True
