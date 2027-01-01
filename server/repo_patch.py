"""Local, pinned-source patch assessment for the synthetic Software Factory."""

from __future__ import annotations

import difflib
import hashlib
import io
import json
import math
import re
import shutil
import subprocess
import tempfile
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO = "vercel/ms"
PIN = "1c6264b795492e8fdecbc82cb8802fcfbfc08d26"
MODEL = "mistral-5-0-flash"
STATUSES = frozenset({"awaiting_agent", "running", "held", "verified", "rejected"})

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "ms"
_HASHES = {
    "index.js": "e5f0b6a946a9b2b356a28557728410717df54ea2f599edb619f9839df6b7b0e9",
    "license.md": "1662fae9b5314d11cf51284e2dcd1f006a354f7343f08712a730fcff9a359801",
    "package.json": "1a6b4d9739790c0b94ab96c8cc0507e281c164c311ff4fbf5e57fb8d26290b40",
}
_ASSESS_KEYS = frozenset({"source", "sha256", "base_sha256", "diff", "checks", "passed"})
_UNIT_GROUP = "milliseconds?|msecs?|ms|seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|w|years?|yrs?|y"
_REGEX_PREFIX = "  var match = /^(-?(?:\\d+)?\\.?\\d+) *("
_REGEX_SUFFIX = ")?$/i.exec("
_SWITCH_LINE = "  switch (type) {\n"
_BASE_GROUP = re.compile(r"(?:    case '[a-z]+':\n)+      return [^\n]+;\n")
_NEW_GROUP = re.compile(r"((?:    case '[a-z]+':\n)+)(      return [^\n]+;\n)")
_NEW_RETURN = re.compile(
    r"      return n \* (?:[1-9][0-9]{0,9} \* [smhdwy]|[smhdwy] \* [1-9][0-9]{0,9}|[1-9][0-9]{0,9});\n"
)
_RUNNER = r"""'use strict';
const fs = require('node:fs');
const ms = require(process.argv[2]);
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
const results = cases.map((test) => {
  try {
    const value = test.kind === 'format'
      ? ms(Number(test.input), {long: test.long === true})
      : ms(test.input);
    if (value === undefined) return null;
    if (typeof value === 'number' && !Number.isInteger(value)) return String(value);
    return value;
  } catch (error) {
    return 'error: ' + (error instanceof Error ? error.message : String(error));
  }
});
process.stdout.write(JSON.stringify(results));
"""


def _fixture(name: str) -> bytes:
    data = (_FIXTURES / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != _HASHES[name]:
        raise RuntimeError(f"Pinned fixture hash mismatch: {name}")
    return data


def base() -> str:
    """Return the authentic pinned index.js after verifying every fixture."""
    fixtures = {name: _fixture(name) for name in _HASHES}
    return fixtures["index.js"].decode("utf-8")


def _validate_body(body: Any) -> None:
    keys = {"repo", "revision", "request", "examples", "pool_id", "pool_generation", "consent"}
    if type(body) is not dict or set(body) != keys:
        raise ValueError("Invalid body envelope")
    if body["repo"] != REPO or body["revision"] != PIN or body["consent"] is not True:
        raise ValueError("Repository, revision, or consent mismatch")
    request = body["request"]
    if type(request) is not str or not request.strip() or len(request) > 500:
        raise ValueError("request must be short, non-empty text")
    if any(c in request for c in "\r\n\x00"):
        raise ValueError("request must be a single line")
    if type(body["pool_id"]) is not str or not body["pool_id"]:
        raise ValueError("Invalid pool_id")
    if type(body["pool_generation"]) is not int or body["pool_generation"] < 0:
        raise ValueError("Invalid pool_generation")
    examples = body["examples"]
    if type(examples) is not list or not 2 <= len(examples) <= 5:
        raise ValueError("examples must contain 2-5 items")
    for example in examples:
        if type(example) is not dict or set(example) != {"input", "expected"}:
            raise ValueError("Invalid example")
        if type(example["input"]) is not str or not example["input"]:
            raise ValueError("Example input must be non-empty text")
        if type(example["expected"]) is not int:
            raise ValueError("Example expected value must be an integer")


def _without_one_final_newline(text: str) -> str:
    return text[:-1] if text.endswith("\n") else text


def _new_names(token: str, alias: str | None = None) -> set[str]:
    if re.fullmatch(r"[a-z]+\??", token) is None:
        raise ValueError("Invalid regular-expression alternative")
    if token.endswith("?"):
        stem = token[:-1]
        if len(stem) < 2:
            raise ValueError("Invalid optional plural")
        names = {stem[:-1], stem}
    else:
        names = {token}
    supported = {"fortnight", "fortnights", "fn"}
    extras = {"ftn", "fnt", "fnite"}
    if alias is not None:
        if alias not in extras:
            raise ValueError(f"unsupported alias: {alias!r}")
        supported = supported | {alias}
    if not names <= supported:
        raise ValueError(f"unexpected names: {sorted(names - supported)}")
    return names


def _validate_candidate(base_text: str, source: str, alias: str | None = None) -> None:
    if type(source) is not str:
        raise ValueError("Candidate source must be text")
    if len(source) > 8192:
        raise ValueError("Candidate source too large")
    if source.endswith("\n") != base_text.endswith("\n"):
        raise ValueError("Candidate must preserve final newline")
    original = _without_one_final_newline(base_text)
    candidate = _without_one_final_newline(source)

    base_regex_at = original.find(_REGEX_PREFIX)
    regex_at = candidate.find(_REGEX_PREFIX)
    if base_regex_at < 0:
        raise RuntimeError("Pinned source has an unexpected regex")
    if regex_at != base_regex_at or candidate.find(_REGEX_PREFIX, regex_at + 1) >= 0:
        raise ValueError("The unit regex must be the only regex edit")
    group_at = regex_at + len(_REGEX_PREFIX)
    regex_end = candidate.find(_REGEX_SUFFIX, group_at)
    if regex_end < 0 or "\n" in candidate[group_at:regex_end]:
        raise ValueError("Malformed unit regex")
    candidate_group = candidate[group_at:regex_end]

    old_parts = _UNIT_GROUP.split("|")
    new_parts = candidate_group.split("|")
    if len(new_parts) > len(old_parts) + 3 + (1 if alias is not None else 0):
        raise ValueError("Too many regex alternatives")
    if len(new_parts) != len(set(new_parts)):
        raise ValueError("Duplicate regex alternatives")
    removals = [
        (start, stop)
        for start in range(len(new_parts))
        for stop in range(start + 1, len(new_parts) + 1)
        if new_parts[:start] + new_parts[stop:] == old_parts
    ]
    if len(removals) != 1:
        raise ValueError("Regex edit must be one consecutive alternative block")
    start, stop = removals[0]
    added_names: set[str] = set()
    for token in new_parts[start:stop]:
        added_names.update(_new_names(token, alias))
    if not added_names:
        raise ValueError("No new alternatives")

    normalized = candidate[:group_at] + _UNIT_GROUP + candidate[regex_end:]
    delta = len(normalized) - len(original)
    if delta <= 0:
        raise ValueError("A switch group is required")
    parse_at = original.find("function parse(str) {")
    switch_at = original.find(_SWITCH_LINE, parse_at)
    if parse_at < 0 or switch_at < 0:
        raise RuntimeError("Pinned source has an unexpected parse function")
    region_start = switch_at + len(_SWITCH_LINE)
    region_end = original.find("    default:\n", region_start)
    if region_end < 0:
        raise RuntimeError("Pinned source has an unexpected switch")
    region = original[region_start:region_end]
    groups = list(_BASE_GROUP.finditer(region))
    if not groups or "".join(match.group(0) for match in groups) != region:
        raise RuntimeError("Pinned source has unexpected switch groups")
    boundaries = {region_start, region_end}
    for match in groups:
        boundaries.add(region_start + match.start())
        boundaries.add(region_start + match.end())
    valid = [
        at
        for at in boundaries
        if normalized[:at] == original[:at] and normalized[at + delta :] == original[at:]
    ]
    if len(valid) != 1:
        raise ValueError("Candidate contains edits outside the two approved insertions")
    inserted = normalized[valid[0] : valid[0] + delta]

    group_match = _NEW_GROUP.fullmatch(inserted)
    if group_match is None or _NEW_RETURN.fullmatch(group_match.group(2)) is None:
        raise ValueError("Invalid inserted switch group")
    labels = re.findall(r"    case '([a-z]+)':\n", group_match.group(1))
    if len(labels) != len(set(labels)) or not set(labels) <= added_names:
        raise ValueError("Case labels must be a distinct subset of the new names")


def _unified_diff(before: str, after: str) -> str:
    generated = list(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile="a/index.js",
            tofile="b/index.js",
            lineterm="",
        )
    )
    if not generated:
        return ""
    output = ["diff --git a/index.js b/index.js"]
    for item in generated:
        output.append(item[:-1] if item.endswith("\n") else item)
    return "\n".join(output) + "\n"


@lru_cache(maxsize=1)
def _node_binary() -> str:
    executable = shutil.which("node")
    if executable is None:
        raise RuntimeError("Node 24 is required")
    try:
        version = subprocess.run(
            [executable, "--version"],
            env={},
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("Unable to run Node 24") from error
    if version.returncode != 0 or re.fullmatch(r"v24\.\d+\.\d+\s*", version.stdout) is None:
        raise RuntimeError("The fixed harness requires Node 24")
    return executable


def _execute(source: str, tests: list[dict[str, Any]]) -> list[int | str | None]:
    executable = _node_binary()
    cases = [{"input": test["input"], "kind": test["kind"], "long": test["long"]} for test in tests]
    with tempfile.TemporaryDirectory(prefix="repo-patch-") as directory:
        root = Path(directory).resolve()
        index = root / "index.js"
        runner = root / "runner.cjs"
        index.write_bytes(source.encode("utf-8"))
        runner.write_text(_RUNNER, encoding="utf-8")
        command = [
            executable,
            "--permission",
            "--no-addons",
            "--disallow-code-generation-from-strings",
            f"--allow-fs-read={index}",
            str(runner),
            str(index),
        ]
        try:
            completed = subprocess.run(
                command,
                input=json.dumps(cases, separators=(",", ":")),
                cwd=directory,
                env={},
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeError("Node harness failed or timed out") from error
    if completed.returncode != 0:
        raise RuntimeError(f"Node harness exited {completed.returncode}: {completed.stderr.strip()}")
    try:
        values = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("Node harness returned invalid JSON") from error
    if type(values) is not list or len(values) != len(tests):
        raise RuntimeError("Node harness returned the wrong result count")
    for value in values:
        if value is not None and type(value) not in (int, str):
            raise RuntimeError("Node harness returned an unsupported value")
    return values


def _test_suite(body: dict[str, Any], alias: str | None = None) -> list[dict[str, Any]]:
    tests: list[dict[str, Any]] = []

    def add(
        group: str, value: str, expected: int | str | None, kind: str = "parse", long: bool = False
    ) -> None:
        tests.append({"group": group, "input": value, "expected": expected, "kind": kind, "long": long})

    for example in body["examples"]:
        add("Requested", example["input"], example["expected"])
    for value, expected in [
        ("1 fortnight", 1209600000),
        ("2 fortnights", 2419200000),
        ("3 fn", 3628800000),
        ("-2 fortnights", -2419200000),
        ("0.5 fortnight", 604800000),
        ("1.5 fn", 1814400000),
        ("2 FORTNIGHTS", 2419200000),
        ("2 Fn", 2419200000),
        ("1 fortnigh", None),
        ("1 fortnightss", None),
        ("1 fns", None),
        ("1 f", None),
        ("1 fortnight extra", None),
        ("fn", None),
    ]:
        add("Independent", value, expected)
    for value, expected in [
        ("2 weeks", 1209600000),
        ("3 days", 259200000),
        ("1.5 hours", 5400000),
        ("-30 seconds", -30000),
        ("250 ms", 250),
        ("2 MINUTES", 120000),
        ("1 yr", 31557600000),
        ("1", 1),
        ("abc", None),
        ("1 weekx", None),
        ("1 mss", None),
        ("1e3 ms", None),
    ]:
        add("Regression", value, expected)
    for value, short, long_text in [
        (0, "0ms", "0 ms"),
        (500, "500ms", "500 ms"),
        (1000, "1s", "1 second"),
        (-1000, "-1s", "-1 second"),
        (60000, "1m", "1 minute"),
        (86400000, "1d", "1 day"),
        (1209600000, "14d", "14 days"),
    ]:
        add("Regression", str(value), short, "format")
        add("Regression", str(value), long_text, "format", True)
    if alias is not None:
        if alias not in {"ftn", "fnt", "fnite"}:
            raise ValueError(f"unsupported alias: {alias!r}")
        unit_ms = 1209600000
        mixed = "".join(ch.upper() if i % 2 else ch.lower() for i, ch in enumerate(alias))
        add("Independent", "1 " + alias, unit_ms)
        add("Independent", "1" + mixed, unit_ms)
        add("Independent", "1 " + alias.upper(), unit_ms)
        add("Independent", "1.5" + alias, 1814400000)
        add("Independent", "-1.5" + alias, -1814400000)
        add("Independent", "-2" + alias, -2419200000)
        add("Independent", "0" + alias, 0)
        add("Independent", "1" + alias + "s", None)
        for other in sorted({"ftn", "fnt", "fnite"} - {alias}):
            add("Independent", "1" + other, None)
        add("Independent", "1fk", None)
        add("Independent", alias, None)
        add("Independent", "1.5" + alias + "junk", None)
    return tests


def assess(body: dict[str, Any], source: str, *, alias: str | None = None) -> dict[str, Any]:
    """Validate and independently execute a candidate against the pinned base."""
    _validate_body(body)
    base_text = base()
    _validate_candidate(base_text, source, alias)
    tests = _test_suite(body, alias)
    before_values = _execute(base_text, tests)
    after_values = _execute(source, tests)
    checks = []
    for test, before, after in zip(tests, before_values, after_values, strict=True):
        expected = test["expected"]
        if test["group"] == "Regression":
            passed = before == expected and after == expected
        elif test["group"] == "Independent" and expected is None:
            passed = before is None and after is None
        else:
            passed = after == expected
        display = test["input"]
        if test["kind"] == "format":
            display = f"{'long' if test['long'] else 'format'}({test['input']})"
        checks.append(
            {
                "group": test["group"],
                "input": display,
                "expected": expected,
                "before": before,
                "after": after,
                "passed": passed,
            }
        )
    improvement = any(
        check["group"] == "Requested" and check["passed"] and check["before"] != check["expected"]
        for check in checks
    )
    passed = len(checks) >= 15 and all(check["passed"] for check in checks) and improvement
    return {
        "source": source,
        "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "base_sha256": hashlib.sha256(base_text.encode("utf-8")).hexdigest(),
        "diff": _unified_diff(base_text, source),
        "checks": checks,
        "passed": passed,
    }


def _validate_agent(agent: Any) -> None:
    keys = {"model", "version", "cost_usd", "usage", "elapsed_ms", "steps"}
    if type(agent) is not dict or set(agent) != keys:
        raise ValueError("Invalid agent provenance")
    if agent["model"] != MODEL or type(agent["version"]) is not str or not agent["version"]:
        raise ValueError("Invalid agent model or version")
    cost = agent["cost_usd"]
    if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
        raise ValueError("Invalid agent cost")
    if type(agent["usage"]) is not dict:
        raise ValueError("Invalid agent usage")
    if type(agent["elapsed_ms"]) is not int or agent["elapsed_ms"] < 0:
        raise ValueError("Invalid elapsed_ms")
    if type(agent["steps"]) is not int or agent["steps"] < 0:
        raise ValueError("Invalid steps")


def _markdown(value: Any) -> str:
    text = (
        json.dumps(value, ensure_ascii=False)
        if value is None or type(value) in (int, str)
        else str(value)
    )
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _pr_markdown(row: dict[str, Any], result: dict[str, Any]) -> str:
    agent = result["agent"]
    lines = [
        f"# Local review draft: {REPO} fortnight/fn support",
        "",
        f"- Repository: [{REPO}](https://github.com/{REPO})",
        f"- Base: [{PIN}](https://github.com/{REPO}/commit/{PIN})",
        f"- Base SHA-256: `{result['base_sha256']}`",
        f"- Candidate SHA-256: `{result['sha256']}`",
        f"- Agent: `{agent['model']}` version `{agent['version']}`",
        "",
        "## Request",
        "",
        row["body"]["request"],
        "",
        "## Change",
        "",
        "Adds only validated fortnight-family/fn regex alternatives and one adjacent parse-switch group. See `change.patch`; existing units and both formatters are regression-checked.",
        "",
        "## Tests and provenance",
        "",
        f"Recomputed assessment: {len(result['checks'])} checks, passed={str(result['passed']).lower()}. Execution used a fresh temporary directory, empty environment, Node 24, permission restrictions, disabled add-ons and string code generation, and a 10-second timeout.",
        "",
        f"Cost USD: {agent['cost_usd']}; elapsed ms: {agent['elapsed_ms']}; steps: {agent['steps']}; usage: `{json.dumps(agent['usage'], sort_keys=True, ensure_ascii=False)}`",
        "",
        "| Group | Input | Expected | Before | After | Passed |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for check in result["checks"]:
        lines.append(
            "| "
            + " | ".join(
                _markdown(check[key])
                for key in ("group", "input", "expected", "before", "after", "passed")
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "## Limits",
            "",
            "Cloud agent generated this patch; independent local checks were recomputed. No GitHub write, no native VM. Vibe CLI reported cost; billing not verified. Local synthetic review material only. Approval still requires human review of the patch and evidence.",
            "",
        ]
    )
    return "\n".join(lines)


def bundle(row: dict[str, Any]) -> bytes:
    """Recompute a verified row and return its local review artifact zip."""
    if type(row) is not dict or set(row) != {"id", "status", "body", "result"}:
        raise ValueError("Invalid bundle row")
    if type(row["id"]) is not str or not row["id"]:
        raise ValueError("Invalid row id")
    if row["status"] not in STATUSES:
        raise ValueError("Invalid status")
    if row["status"] != "verified":
        raise ValueError("Only verified rows can be bundled")
    result = row["result"]
    if type(result) is not dict or set(result) != _ASSESS_KEYS | {"agent"}:
        raise ValueError("Invalid assessment result")
    _validate_agent(result["agent"])
    if result["passed"] is not True:
        raise ValueError("Only passing assessments can be bundled")
    recomputed = assess(row["body"], result["source"])
    if any(result[key] != recomputed[key] for key in _ASSESS_KEYS) or not recomputed["passed"]:
        raise ValueError("Stored assessment does not match recomputation")
    try:
        evidence = (
            json.dumps(
                {"id": row["id"], "status": row["status"], "body": row["body"], "result": result},
                ensure_ascii=False,
                allow_nan=False,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
        pr = _pr_markdown(row, result).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("Row is not JSON serializable") from error
    entries = {
        "PR.md": pr,
        "evidence.json": evidence,
        "change.patch": result["diff"].encode("utf-8"),
        "index.js": result["source"].encode("utf-8"),
        "license.md": _fixture("license.md"),
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    return output.getvalue()
