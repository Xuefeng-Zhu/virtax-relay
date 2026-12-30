"""Deterministic, local-only catalog JSON string checks."""

import difflib
import hashlib
import io
import json
import math
import re
import zipfile

from .catalog_source import digest, validate_source

_BODY_KEYS = (
    "kind",
    "repo",
    "revision",
    "path",
    "sha256",
    "field",
    "request",
    "rules",
    "max_attempts",
    "pool_id",
    "pool_generation",
    "consent",
    "source",
)
_RESULT_KEYS = ("source", "sha256", "base_sha256", "diff", "proposal", "checks", "passed")
_AGENT_KEYS = ("model", "version", "elapsed_ms", "cost_usd", "steps", "usage")
_ATTEMPT_KEYS = frozenset(_RESULT_KEYS + ("agent", "number"))
_ROW_KEYS = ("id", "status", "body", "result")
_STATUSES = frozenset(("awaiting_agent", "running", "held", "verified", "rejected"))
_POOLS = frozenset(("linux", "cluster"))
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"ra_[0-9a-f]{32}")
_SAFE = re.compile(r"[A-Za-z0-9 .,!?:;()/'-]+")
_REQUEST = re.compile(r"[A-Za-z0-9 ,.-]{20,200}")
_RULE = re.compile(r"[A-Za-z0-9 .-]+")


def _reject_constant(value):
    raise ValueError("non-finite JSON number: " + value)


_DECODER = json.JSONDecoder(parse_constant=_reject_constant)


def _loads(text):
    return json.loads(text, parse_constant=_reject_constant)


def _text_sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _exact(obj, keys, label):
    if type(obj) is not dict or set(obj) != set(keys):
        raise ValueError(label + " must be a plain dict with exact keys")


def _rule(value, label):
    if type(value) is not str or not 1 <= len(value) <= 36 or not _RULE.fullmatch(value):
        raise ValueError(label + " has invalid characters or length")
    normalized = value.strip()
    if not normalized or not re.search(r"[A-Za-z]", normalized):
        raise ValueError(label + " must contain a letter")
    return normalized


def _safe_text(value, label):
    if type(value) is not str or not 1 <= len(value) <= 320 or not _SAFE.fullmatch(value):
        raise ValueError(label + " must be one safe printable ASCII line of 1-320 characters")
    return value


def _ws(text, pos):
    while pos < len(text) and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _decode_at(text, pos):
    try:
        return _DECODER.raw_decode(text, pos)
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid source JSON") from exc


def _locate(text, field):
    """Return (decoded value, value-literal start, value-literal end)."""
    if type(field) is not str:
        raise ValueError("field must be a string")
    pos = _ws(text, 0)
    if pos >= len(text) or text[pos] != "{":
        raise ValueError("source must be a JSON object")
    pos = _ws(text, pos + 1)
    found = []
    if pos < len(text) and text[pos] == "}":
        pos += 1
    else:
        while True:
            pos = _ws(text, pos)
            key, key_end = _decode_at(text, pos)
            if type(key) is not str:
                raise ValueError("source object key is not a string")
            pos = _ws(text, key_end)
            if pos >= len(text) or text[pos] != ":":
                raise ValueError("invalid source object")
            start = _ws(text, pos + 1)
            value, value_end = _decode_at(text, start)
            if key == field:
                found.append((value, start, value_end))
            pos = _ws(text, value_end)
            if pos < len(text) and text[pos] == ",":
                pos += 1
                continue
            if pos < len(text) and text[pos] == "}":
                pos += 1
                break
            raise ValueError("invalid source object")
    if _ws(text, pos) != len(text):
        raise ValueError("trailing data after source JSON")
    if len(found) != 1:
        raise ValueError("field must identify exactly one existing key")
    value, start, end = found[0]
    if type(value) is not str:
        raise ValueError("field value must be a JSON string")
    return value, start, end


def validate(body):
    _exact(body, _BODY_KEYS, "body")
    for key in ("kind", "repo", "revision", "path", "sha256", "field", "request", "pool_id"):
        if type(body[key]) is not str:
            raise ValueError(key + " must be a string")
    if body["kind"] != "catalog":
        raise ValueError("kind must be catalog")
    validate_source(body["source"])
    source = body["source"]
    for key in ("repo", "revision", "path", "sha256"):
        if body[key] != source[key]:
            raise ValueError("provenance mismatch: " + key)
    if not _REQUEST.fullmatch(body["request"]) or not any(c.isalpha() for c in body["request"]):
        raise ValueError("request must contain a letter and match allowed characters and length")
    rules = body["rules"]
    _exact(rules, ("required", "forbidden", "limit"), "rules")
    required = _rule(rules["required"], "required")
    forbidden = _rule(rules["forbidden"], "forbidden")
    if forbidden.casefold() in required.casefold():
        raise ValueError("required cannot contain forbidden")
    limit = rules["limit"]
    if type(limit) is not int or not 10 <= limit <= 180 or limit < len(required):
        raise ValueError("invalid character limit")
    if type(body["max_attempts"]) is not int or body["max_attempts"] not in (1, 2):
        raise ValueError("max_attempts must be 1 or 2")
    if body["pool_id"] not in _POOLS:
        raise ValueError("unsupported pool")
    if type(body["pool_generation"]) is not int or body["pool_generation"] <= 0:
        raise ValueError("pool_generation must be a positive integer")
    if body["consent"] is not True:
        raise ValueError("consent must be true")
    try:
        body["field"].encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("field must be UTF-8") from exc
    if len(body["field"]) > 64:
        raise ValueError("field key too long")
    original, _, _ = _locate(source["text"], body["field"])
    if not any(c.isascii() and c.isalpha() for c in original):
        raise ValueError("original field text must contain an ASCII letter")
    _safe_text(original, "original field text")


def _diff(before, after, path):
    lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile="a/" + path,
        tofile="b/" + path,
    )
    output = []
    for index, line in enumerate(lines):
        if line.endswith(("\n", "\r")):
            output.append(line)
            continue
        output.append(line + "\n")
        if index >= 2 and line.startswith((" ", "+", "-")):
            output.append("\\ No newline at end of file\n")
    return "".join(output)


def assess(body, proposal):
    validate(body)
    _safe_text(proposal, "proposal")
    if not any(c.isalpha() for c in proposal):
        raise ValueError("proposal must contain a letter")
    source = body["source"]
    text = source["text"]
    field = body["field"]
    original, start, end = _locate(text, field)
    if proposal == original:
        patched = text
    else:
        replacement = json.dumps(proposal, ensure_ascii=False)
        patched = text[:start] + replacement + text[end:]

    before = _loads(text)
    after = _loads(patched)
    if type(before) is not dict or type(after) is not dict:
        raise ValueError("source must contain a JSON object")
    expected = dict(before)
    expected[field] = proposal
    if after != expected:
        raise ValueError("replacement changed data outside the requested field")

    required = body["rules"]["required"].strip()
    forbidden = body["rules"]["forbidden"].strip()
    limit = body["rules"]["limit"]
    folded = proposal.casefold()
    checks = [
        {
            "name": "changed",
            "passed": proposal != original,
            "detail": "replacement equals original"
            if proposal == original
            else "replacement differs from original",
        },
        {
            "name": "required",
            "passed": required.casefold() in folded,
            "detail": "literal case-insensitive required text: " + required,
        },
        {
            "name": "forbidden",
            "passed": forbidden.casefold() not in folded,
            "detail": "literal case-insensitive forbidden text: " + forbidden,
        },
        {
            "name": "limit",
            "passed": len(proposal) <= limit,
            "detail": str(len(proposal)) + " characters; limit " + str(limit),
        },
    ]
    return {
        "source": patched,
        "sha256": _text_sha256(patched),
        "base_sha256": source["sha256"],
        "diff": _diff(text, patched, body["path"]),
        "proposal": proposal,
        "checks": checks,
        "passed": all(check["passed"] for check in checks),
    }


def _nonnegative_number(value):
    if type(value) is int:
        return value >= 0
    return type(value) is float and math.isfinite(value) and value >= 0


def _validate_agent(agent):
    _exact(agent, _AGENT_KEYS, "agent")
    for key in ("model", "version"):
        if type(agent[key]) is not str:
            raise ValueError("agent " + key + " must be a string")
    if agent["model"] != "mistral-5-0-flash":
        raise ValueError("unsupported agent model")
    if not re.fullmatch(r"\d+\.\d+\.\d+", agent["version"]):
        raise ValueError("agent version must be semver (X.Y.Z)")
    if type(agent["elapsed_ms"]) is not int or agent["elapsed_ms"] < 0:
        raise ValueError("agent elapsed_ms must be a nonnegative integer")
    if type(agent["steps"]) is not int or agent["steps"] < 1:
        raise ValueError("agent steps must be at least 1")
    if not _nonnegative_number(agent["cost_usd"]) or agent["cost_usd"] != 0:
        raise ValueError("agent cost_usd must be zero")
    usage = agent["usage"]
    if type(usage) is not dict:
        raise ValueError("agent usage must be a dict")
    _exact(
        usage, ("input_tokens", "output_tokens", "total_tokens", "cached_input_tokens"), "agent usage"
    )
    for value in usage.values():
        if type(value) is not int or value < 0:
            raise ValueError("agent usage must contain nonnegative integer token counts")


def _validate_attempt(attempt):
    _exact(attempt, _ATTEMPT_KEYS, "attempt")
    for key in ("source", "sha256", "base_sha256", "diff", "proposal"):
        if type(attempt[key]) is not str:
            raise ValueError("attempt " + key + " must be a string")
    if type(attempt["passed"]) is not bool or type(attempt["checks"]) is not list:
        raise ValueError("invalid attempt outcome")
    for check in attempt["checks"]:
        _exact(check, ("name", "passed", "detail"), "check")
        if (
            type(check["name"]) is not str
            or type(check["detail"]) is not str
            or type(check["passed"]) is not bool
        ):
            raise ValueError("invalid check types")
    _validate_agent(attempt["agent"])
    if type(attempt["number"]) is not int:
        raise ValueError("attempt number must be an integer")


def verify(row):
    _exact(row, _ROW_KEYS, "row")
    if type(row["id"]) is not str or not _ID.fullmatch(row["id"]):
        raise ValueError("invalid run id")
    if type(row["status"]) is not str or row["status"] not in _STATUSES:
        raise ValueError("invalid run status")
    if row["status"] != "verified":
        raise ValueError("run is not verified")
    validate(row["body"])
    result = row["result"]
    _exact(result, ("attempts", "passed"), "result")
    if type(result["attempts"]) is not list or type(result["passed"]) is not bool:
        raise ValueError("invalid result types")
    attempts = result["attempts"]
    if not 1 <= len(attempts) <= row["body"]["max_attempts"]:
        raise ValueError("invalid attempt count")

    for number, attempt in enumerate(attempts, 1):
        _validate_attempt(attempt)
        if attempt["number"] != number:
            raise ValueError("attempt numbers must be consecutive and 1-based")
        expected = assess(row["body"], attempt["proposal"])
        expected["agent"] = attempt["agent"]
        expected["number"] = number
        try:
            matches = digest(expected) == digest(attempt)
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("attempt is not valid canonical JSON") from exc
        if not matches:
            raise ValueError("attempt does not match recomputed assessment")
    if any(attempt["passed"] for attempt in attempts[:-1]) or not attempts[-1]["passed"]:
        raise ValueError("only the last attempt may pass")
    if result["passed"] is not True or result["passed"] != attempts[-1]["passed"]:
        raise ValueError("final outcome mismatch")


def _pr_markdown(row):
    body = row["body"]
    source = body["source"]
    attempts = row["result"]["attempts"]
    last = attempts[-1]
    before, _, _ = _locate(source["text"], body["field"])
    required = body["rules"]["required"].strip()
    forbidden = body["rules"]["forbidden"].strip()
    lines = [
        "# Catalog configuration update",
        "",
        "Local summary: verified one JSON string value without reserializing other content.",
        "Public source pin: https://github.com/"
        + body["repo"]
        + "/blob/"
        + body["revision"]
        + "/"
        + body["path"],
        "Request: " + body["request"],
        "Field: " + body["field"],
        "",
        "Before:",
        before,
        "",
        "After:",
        last["proposal"],
        "",
        "Criteria:",
        "- Changed from the original value.",
        "- Contains required literal case-insensitively: " + required,
        "- Excludes forbidden literal case-insensitively: " + forbidden,
        "- Maximum characters: " + str(body["rules"]["limit"]),
        "",
        "Observations:",
    ]
    for attempt in attempts:
        lines.append("Attempt " + str(attempt["number"]) + ":")
        for check in attempt["checks"]:
            outcome = "passed" if check["passed"] else "failed"
            lines.append("- " + check["name"] + ": " + outcome + "; " + check["detail"])
    lines.extend(("", "Model usage:"))
    for attempt in attempts:
        agent = attempt["agent"]
        usage = json.dumps(agent["usage"], sort_keys=True, separators=(",", ":"), allow_nan=False)
        lines.append(
            "- Attempt "
            + str(attempt["number"])
            + ": "
            + agent["model"]
            + " "
            + agent["version"]
            + "; elapsed_ms="
            + str(agent["elapsed_ms"])
            + "; cost_usd="
            + str(agent["cost_usd"])
            + "; steps="
            + str(agent["steps"])
            + "; usage="
            + usage
        )
    lines.extend(
        (
            "",
            "Limitations: Cloud model, local checks only; simulated pool "
            + body["pool_id"]
            + " generation "
            + str(body["pool_generation"])
            + "; no GitHub writes.",
            "",
        )
    )
    return "\n".join(lines)


def bundle(row):
    verify(row)
    body = row["body"]
    last = row["result"]["attempts"][-1]
    evidence_base = {key: row[key] for key in ("id", "status", "body", "result")}
    evidence = dict(evidence_base)
    evidence["fingerprint"] = digest(evidence_base)
    evidence_bytes = (
        json.dumps(evidence, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")
    files = (
        ("PR.md", _pr_markdown(row).encode("utf-8")),
        ("evidence.json", evidence_bytes),
        ("change.patch", last["diff"].encode("utf-8")),
        ("updated.json", last["source"].encode("utf-8")),
        ("LICENSE.txt", body["source"]["license"].encode("utf-8")),
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in files:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    return output.getvalue()
