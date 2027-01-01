"""Fetch and validate catalog source snapshots using only the standard library."""

import hashlib
import http.client
import json
import re
import unicodedata

__all__ = ["digest", "fetch_source", "validate_source"]

_HOST = "raw.githubusercontent.com"
_LICENSES = ("LICENSE", "LICENSE.md", "LICENSE.txt")
_BASENAMES = frozenset(("package.nls.json", "en.json", "messages.json", "en-US.json"))
_SOURCE_KEYS = frozenset(("repo", "revision", "path", "text", "license", "license_path", "sha256"))
_OWNER_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_REPO_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_SEGMENT_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,127}")
_REVISION_RE = re.compile(r"[0-9a-f]{40}")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_SECRET_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|sk-[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16}"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]{16,}",
    re.IGNORECASE,
)


def digest(obj: object) -> str:
    """Return the SHA256 of the canonical JSON representation."""
    try:
        encoded = json.dumps(
            obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    except (TypeError, ValueError, RecursionError):
        raise ValueError("value is not canonical JSON") from None
    return hashlib.sha256(encoded).hexdigest()


def _location(repo, revision, path):
    if type(repo) is not str:
        raise ValueError("invalid repository")
    parts = repo.split("/")
    if len(parts) != 2:
        raise ValueError("invalid repository")
    owner, name = parts
    if not _OWNER_RE.fullmatch(owner) or not _REPO_RE.fullmatch(name) or name in (".", ".."):
        raise ValueError("invalid repository")
    if type(revision) is not str or not _REVISION_RE.fullmatch(revision):
        raise ValueError("invalid revision")
    if type(path) is not str or not 0 < len(path) <= 180:
        raise ValueError("invalid path")
    segments = path.split("/")
    if not 1 <= len(segments) <= 8 or any(not _SEGMENT_RE.fullmatch(segment) for segment in segments):
        raise ValueError("invalid path")
    if segments[-1] not in _BASENAMES:
        raise ValueError("unsupported catalog path")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _nonfinite(_value):
    raise ValueError("nonfinite number")


def _unsafe(char):
    return unicodedata.category(char)[0] == "C" or char in "\u2028\u2029"


def _sensitive_key(key):
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    suffixes = ("token", "privatekey", "apikey", "secret", "password", "credential")
    prefixes = ("secret", "password", "credential", "privatekey", "apikey")
    return normalized.endswith(suffixes) or normalized.startswith(prefixes)


def _check_source(text, raw):
    if len(raw) > 32 * 1024:
        raise ValueError("source is too large")
    if not raw.endswith(b"\n"):
        raise ValueError("source must end with LF")
    if b"\r" in raw.replace(b"\r\n", b""):
        raise ValueError("bare CR not allowed")
    try:
        data = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_nonfinite)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("invalid JSON or duplicate key") from None
    if type(data) is not dict:
        raise ValueError("JSON must be an object")
    for key, value in data.items():
        if not _KEY_RE.fullmatch(key):
            raise ValueError("invalid JSON key")
        if _sensitive_key(key):
            raise ValueError("sensitive JSON key")
        if type(value) is not str:
            raise ValueError("JSON values must be strings")
        if len(value) > 1200:
            raise ValueError("JSON value is too long")
        if any(_unsafe(char) for char in value):
            raise ValueError("unsafe JSON value")
        if _SECRET_RE.search(value):
            raise ValueError("sensitive JSON value")


def _check_license(text):
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("license must be UTF-8") from None
    if len(raw) > 4 * 1024:
        raise ValueError("license is too large")
    if any(_unsafe(char) and char not in "\n\r\t" for char in text):
        raise ValueError("unsafe license text")
    normalized = " ".join(text.split())
    phrases = (
        "Permission is hereby granted, free of charge",
        "without restriction",
        'THE SOFTWARE IS PROVIDED "AS IS"',
    )
    if "copyright" not in normalized.lower() or not all(phrase in normalized for phrase in phrases):
        raise ValueError("license is not a standard MIT notice")


def _decode(raw, label):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{label} must be UTF-8") from None


def _get(repo, revision, path, limit, missing_ok=False):
    connection = None
    try:
        connection = http.client.HTTPSConnection(_HOST, timeout=6)
        connection.request("GET", f"/{repo}/{revision}/{path}")
        response = connection.getresponse()
        if response.status == 404 and missing_ok:
            return None
        if response.status != 200:
            raise ValueError("remote file unavailable")
        length = response.getheader("Content-Length")
        if length is not None:
            try:
                size = int(length)
            except ValueError:
                raise ValueError("invalid remote response") from None
            if size < 0:
                raise ValueError("invalid remote response")
            if size > limit:
                raise ValueError("remote file too large")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("remote file too large")
        if length is not None and len(data) != size:
            raise ValueError("remote file length mismatch")
        return data
    except (OSError, http.client.HTTPException):
        raise ValueError("fetch failed") from None
    finally:
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass


def validate_source(source: dict) -> dict[str, str]:
    """Validate and return an independent flat source snapshot."""
    if type(source) is not dict or set(source) != _SOURCE_KEYS:
        raise ValueError("invalid source keys")
    if any(type(value) is not str for value in source.values()):
        raise ValueError("source values must be strings")
    _location(source["repo"], source["revision"], source["path"])
    if source["license_path"] not in _LICENSES:
        raise ValueError("invalid license path")
    try:
        raw = source["text"].encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("source must be UTF-8") from None
    _check_source(source["text"], raw)
    _check_license(source["license"])
    if not _SHA_RE.fullmatch(source["sha256"]) or source["sha256"] != hashlib.sha256(raw).hexdigest():
        raise ValueError("invalid source digest")
    mapping = json.loads(source["text"])
    if not mapping:
        raise ValueError("source mapping is empty")
    return mapping


def fetch_source(repo: str, revision: str, path: str) -> dict[str, str]:
    """Fetch one pinned source file and its root MIT license."""
    _location(repo, revision, path)
    raw = _get(repo, revision, path, 32 * 1024)
    text = _decode(raw, "source")
    _check_source(text, raw)
    for license_path in _LICENSES:
        license_raw = _get(repo, revision, license_path, 4 * 1024, True)
        if license_raw is not None:
            break
    else:
        raise ValueError("MIT license not found")
    source = {
        "repo": repo,
        "revision": revision,
        "path": path,
        "text": text,
        "license": _decode(license_raw, "license"),
        "license_path": license_path,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    validate_source(source)
    return source
