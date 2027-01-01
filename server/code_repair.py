"""Bounded corrections to the pinned parser. Database imports stay out of offline replay."""

import json
import re
import zipfile
from io import BytesIO

from . import catalog_checks
from . import repo_patch as patch

_BODY = {
    "kind",
    "max_attempts",
    "repo",
    "revision",
    "request",
    "examples",
    "pool_id",
    "pool_generation",
    "consent",
}
_ATTEMPT = {"source", "sha256", "base_sha256", "diff", "checks", "passed", "agent"}
_REQUEST = re.compile(r"[A-Za-z0-9 ,.\-]{20,200}", re.ASCII)
_INPUT = re.compile(r"-?[0-9]{1,3}(?:\.[0-9]{1,2})? ?(?:fortnights?|fn|ftn|fnt|fnite)", re.I | re.ASCII)


def _canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _same(a, b):
    return _canon(a) == _canon(b)


def _legacy(body):
    return {
        k: body[k]
        for k in ("repo", "revision", "request", "examples", "pool_id", "pool_generation", "consent")
    }


def _result(attempts, passed=False):
    return {"attempts": attempts, "passed": passed} if attempts else None


def validate(body) -> str | None:
    if type(body) is not dict:
        raise ValueError("body must be a plain dict")
    if set(body) != _BODY:
        raise ValueError("inexact body keys")
    if (
        type(body["kind"]) is not str
        or body["kind"] != "code"
        or type(body["max_attempts"]) is not int
        or not 1 <= body["max_attempts"] <= 3
    ):
        raise ValueError("invalid kind or attempt limit")
    for key in ("repo", "revision", "request", "pool_id"):
        if type(body[key]) is not str:
            raise ValueError("invalid body string")
    if body["repo"] != "vercel/ms" or body["revision"] != "1c6264b795492e8fdecbc82cb8802fcfbfc08d26":
        raise ValueError("wrong repository pin")
    request = body["request"]
    if not _REQUEST.fullmatch(request) or not re.search("fortnight", request, re.I):
        raise ValueError("invalid request")
    if not re.search(r"(?<![A-Za-z0-9])fn(?![A-Za-z0-9])", request, re.I):
        raise ValueError("request needs standalone fn")
    if any(len(word) > 18 for word in request.split()):
        raise ValueError("request word too long")
    if (
        body["pool_id"] not in ("linux", "cluster")
        or type(body["pool_generation"]) is not int
        or not 1 <= body["pool_generation"] < 2**31
        or body["consent"] is not True
    ):
        raise ValueError("invalid pool or consent")
    examples = body["examples"]
    if type(examples) is not list or not 2 <= len(examples) <= 5:
        raise ValueError("invalid examples")
    seen, extras = set(), set()
    for example in examples:
        if type(example) is not dict or set(example) != {"input", "expected"}:
            raise ValueError("inexact example")
        value, expected = example["input"], example["expected"]
        if type(value) is not str or not _INPUT.fullmatch(value):
            raise ValueError("invalid example input")
        if type(expected) is not int or abs(expected) > 2000000000000:
            raise ValueError("invalid example expectation")
        folded = value.casefold()
        if folded in seen:
            raise ValueError("duplicate example")
        seen.add(folded)
        unit = re.search(r"[a-z]+$", value, re.I).group(0).lower()
        if unit not in ("fortnight", "fortnights", "fn"):
            extras.add(unit)
    if len(extras) > 1:
        raise ValueError("too many aliases")
    return next(iter(extras)) if extras else None


def assess(body, source):
    alias = validate(body)
    if type(source) is not str:
        raise ValueError("source must be text")
    return patch.assess(_legacy(body), source, alias=alias)


def iterate(database, rid, body):
    from . import catalog_flow, repo_agent

    attempts = []
    try:
        validate(body)
        cap = body["max_attempts"]
        for number in range(1, cap + 1):
            held = catalog_flow._claim(database, rid, body, number, attempts)
            if held:
                return held
            previous = attempts[-1] if attempts else None
            generated = repo_agent.generate(body, previous)
            if type(generated) is not dict:
                raise ValueError("invalid generated attempt")
            catalog_checks._validate_agent(generated["agent"])
            recomputed = assess(body, generated["source"])
            candidate = {k: v for k, v in generated.items() if k != "agent"}
            if not _same(candidate, recomputed):
                raise ValueError("generated attempt does not reproduce")
            attempt = dict(generated)
            attempt["number"] = number
            if set(attempt) != _ATTEMPT | {"number"}:
                raise ValueError("inexact attempt")
            held = catalog_flow._persist(database, rid, body, number, attempt, attempts)
            if held:
                return held
            attempts.append(attempt)
            repeated = len({a["sha256"] for a in attempts}) != len(attempts)
            passed = attempt["passed"] is True and not repeated
            if repeated:
                return "rejected", _result(attempts), "Rejected: repeated patch SHA-256."
            if passed:
                return (
                    "verified",
                    _result(attempts, True),
                    f"Verified by local assessment on attempt {number}.",
                )
        return "rejected", _result(attempts), "Rejected: attempts exhausted with failing checks."
    except Exception:
        return (
            "held",
            _result(attempts),
            "Generation or verification could not be confirmed. No further calls will run.",
        )


def bundle(row) -> bytes:
    if type(row) is not dict or set(row) != {"id", "status", "body", "result"}:
        raise ValueError("inexact row")
    if type(row["id"]) is not str or not re.fullmatch(r"ra_[0-9a-f]{32}", row["id"]):
        raise ValueError("invalid row id")
    if type(row["status"]) is not str or row["status"] != "verified":
        raise ValueError("row is not verified")
    body, result = row["body"], row["result"]
    alias = validate(body)
    if type(result) is not dict or set(result) != {"attempts", "passed"} or result["passed"] is not True:
        raise ValueError("invalid current result")
    attempts = result["attempts"]
    if type(attempts) is not list:
        raise ValueError("invalid attempts")
    cap = body["max_attempts"]
    if not 1 <= len(attempts) <= cap:
        raise ValueError("invalid attempt count")
    for number, attempt in enumerate(attempts, 1):
        expected_keys = _ATTEMPT | {"number"}
        if type(attempt) is not dict or set(attempt) != expected_keys:
            raise ValueError("inexact attempt")
        if type(attempt["number"]) is not int or attempt["number"] != number:
            raise ValueError("invalid attempt number")
        agent = attempt["agent"]
        catalog_checks._validate_agent(agent)
        candidate = {k: v for k, v in attempt.items() if k not in ("agent", "number")}
        if not _same(candidate, assess(body, attempt["source"])):
            raise ValueError("attempt fails independent reproduction")
    if any(a["passed"] is not False for a in attempts[:-1]) or attempts[-1]["passed"] is not True:
        raise ValueError("only the final attempt may pass")
    if len({a["sha256"] for a in attempts}) != len(attempts):
        raise ValueError("repeated patch hash")

    final = attempts[-1]
    lines = [
        "# Add fortnight parsing to vercel/ms",
        f"- Base pin: {body['repo']}@{body['revision']}",
        f"- Goal: {body['request']}",
        f"- Optional alias: {alias or 'none'}",
        f"- Final index.js SHA-256: {final['sha256']}",
        f"- Attempt limit: {cap}; recorded attempts: {len(attempts)}",
        "The local controller ran acceptance in Node with a simulated grant. No GitHub writes.",
        "The first draft used the request without the examples. Corrections received failing cases.",
        "## Attempts",
    ]
    failed = []
    for number, attempt in enumerate(attempts, 1):
        agent, usage = attempt["agent"], attempt["agent"]["usage"]
        checks = attempt["checks"]
        passed = sum(c["passed"] is True for c in checks)
        lines.append(
            f"Attempt {attempt.get('number', number)}: SHA {attempt['sha256']}; checks {passed}/{len(checks)} passed; "
            f"model {agent['model']} {agent['version']}; steps {agent['steps']}; elapsed_ms {agent['elapsed_ms']}; "
            f"tokens input={usage['input_tokens']} output={usage['output_tokens']} "
            f"cached={usage['cached_input_tokens']} total={usage['total_tokens']}; cost_usd={agent['cost_usd']}."
        )
        failed.extend((number, c) for c in checks if not c["passed"])
    lines.append("## Failed expectations")
    lines.extend(
        f"Attempt {n} {c['group']}: input={_canon(c['input'])} expected={_canon(c['expected'])} "
        f"before={_canon(c['before'])} after={_canon(c['after'])}"
        for n, c in failed
    )
    if not failed:
        lines.append("None.")
    license_data = patch._fixture("license.md")
    if type(license_data) is not bytes:
        raise ValueError("license fixture is not bytes")
    files = [
        ("PR.md", ("\n".join(lines) + "\n").encode("utf-8")),
        ("evidence.json", json.dumps(row, sort_keys=True, indent=2, allow_nan=False).encode("utf-8")),
        ("change.patch", final["diff"].encode("utf-8")),
        ("index.js", final["source"].encode("utf-8")),
        ("license.md", license_data),
    ]
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in files:
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type, info.create_system = zipfile.ZIP_STORED, 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    return output.getvalue()
