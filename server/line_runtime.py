"""Scoped local replay of recorded vercel/ms fortnight patches.

Python 3.12 stdlib plus the explicit sibling modules ``repo_patch``,
``code_repair`` and ``line_driver``. No API, no DB, no network and no
arbitrary command execution: the only files read are the pinned public
fixtures under ``examples/`` and the license fixture from ``repo_patch``.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import code_repair, repo_patch

_EXPECTED_PIN = "1c6264b795492e8fdecbc82cb8802fcfbfc08d26"
_REQUEST = "Parse fortnight, fortnights and fn as 14 days each. Preserve formatting and existing units."
_EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
_ARCHIVE_A = ("ms/draft.zip", "5a5cb0507b901c7613c62f040112596aa5140604b5c3963588a9b48ba5744ed6")
_ARCHIVE_B = ("ms-repair/draft.zip", "a591c5282b41f38a1d51f683a0771078b2f79a126796c373b23c784b498fcc5e")
_MODES = ("local-fork", "virtax")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canon(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _body(version) -> dict:
    """The exact assessment body shared by every candidate."""
    return {
        "kind": "code",
        "repo": "vercel/ms",
        "revision": repo_patch.PIN,
        "request": _REQUEST,
        "max_attempts": 2,
        "consent": True,
        "pool_id": version["pool_id"],
        "pool_generation": version["pool_generation"],
        "examples": version["examples"],
    }


def _open_pinned(rel: str, pin: str) -> zipfile.ZipFile:
    raw = (_EXAMPLES / rel).read_bytes()
    if _sha256(raw) != pin:
        raise ValueError("pinned archive hash mismatch")
    return zipfile.ZipFile(io.BytesIO(raw))


def _entry_source(entry) -> str:
    source = entry["source"]
    if not isinstance(source, str) or _sha256(source.encode("utf-8")) != entry["sha256"]:
        raise ValueError("archived candidate hash mismatch")
    return source


def _load_sources() -> dict[str, str]:
    """Verify the pinned archives, then return {'A1', 'B1', 'B2'} -> source."""
    sources: dict[str, str] = {}
    with _open_pinned(*_ARCHIVE_A) as zf:
        sources["A1"] = _entry_source(json.loads(zf.read("evidence.json"))["result"])
    with _open_pinned(*_ARCHIVE_B) as zf:
        attempts = json.loads(zf.read("evidence.json"))["result"]["attempts"]
        if len(attempts) != 2:
            raise ValueError("repair archive must hold exactly B1 and B2")
        sources["B1"] = _entry_source(attempts[0])
        sources["B2"] = _entry_source(attempts[1])
    for source in sources.values():
        repo_patch._validate_candidate(repo_patch.base(), source, alias="ftn")
    return sources


def _assess_attempt(body, source) -> dict:
    """Real independent assessment, reduced to the Attempt fields only."""
    result = code_repair.assess(body, source)
    return {
        "sha256": result["sha256"],
        "diff": result["diff"],
        "passed": bool(result["passed"]),
        "checks": [
            {
                "group": check.get("group"),
                "input": check.get("input"),
                "expected": check.get("expected"),
                "before": check.get("before"),
                "after": check.get("after"),
                "passed": bool(check.get("passed")),
            }
            for check in result.get("checks", [])
        ],
    }


def checkpoint_attempt(reserve, step, source, inputs, perform):
    """Reuse only the assessment. The current fork must still prove its own readbacks."""
    activity = getattr(reserve, "activity", None)
    if activity is None:
        return perform()
    candidate = _sha256(source.encode("utf-8"))
    result = activity(step, {**inputs, "source_sha256": candidate}, perform)
    if not isinstance(result, dict) or result.get("sha256") != candidate:
        raise ValueError("assessment does not match the current candidate")
    return result


def _failed_triples(attempt) -> list[str]:
    triples = [
        [check.get("input"), check.get("expected"), check.get("after")]
        for check in attempt.get("checks", [])
        if not check.get("passed")
    ]
    return sorted(json.dumps(triple, sort_keys=True) for triple in triples)


def _repair_eligible(version, attempt_b1) -> bool:
    """Bounded repair only when B1 failed on exactly the archived failure set."""
    if not version.get("repair") or attempt_b1.get("passed"):
        return False
    with _open_pinned(*_ARCHIVE_B) as zf:
        archived = json.loads(zf.read("evidence.json"))["result"]["attempts"][0]
    if archived["sha256"] != attempt_b1["sha256"]:
        return False
    if archived.get("passed"):
        return False
    return _failed_triples(attempt_b1) == _failed_triples(archived)


def validate_spec(v) -> None:
    """Require exactly the 'ftn' alias and the recorded '2ftn' example."""
    alias = code_repair.validate(_body(v))
    if alias != "ftn":
        raise ValueError("spec must yield exactly the ftn alias, got %r" % (alias,))
    examples = v.get("examples") or []
    if not any(e.get("input") == "2ftn" and e.get("expected") == 2419200000 for e in examples):
        raise ValueError("spec must include example '2ftn' with expected 2419200000")


def environment() -> dict:
    """Report local readiness; reasons never expose paths."""
    try:
        if sys.version_info[:2] < (3, 12):
            return {"ready": False, "reason": "python 3.12+ is required"}
        if not hasattr(os, "fork"):
            return {"ready": False, "reason": "a POSIX fork is required"}
        try:
            repo_patch._node_binary()
        except RuntimeError:
            return {"ready": False, "reason": "The fixed harness requires Node 24.x"}
        if shutil.which("git") is None:
            return {"ready": False, "reason": "git is required"}
        if repo_patch.PIN != _EXPECTED_PIN or not repo_patch.base():
            return {"ready": False, "reason": "pinned source is unavailable"}
        repo_patch._fixture("license.md")
        _load_sources()
    except Exception as exc:
        return {"ready": False, "reason": "check failed: %s" % type(exc).__name__}
    return {
        "ready": True,
        "reason": "Node 24.x · Git · POSIX fork · Source and proposal hashes verified",
    }


def execute(version, reserve, driver=None) -> dict:
    from .line_driver import LocalDriver, guest_text

    validate_spec(version)
    options = _load_sources()
    body = _body(version)

    def assess(step, source):
        return checkpoint_attempt(
            reserve, step, source, {"body": body}, lambda: _assess_attempt(body, source)
        )

    drv = driver if driver is not None else LocalDriver()
    attempts: dict[str, list] = {"A": [], "B": []}
    proof = None
    reason = ""
    mode = getattr(drv, "mode", "local-fork")
    try:
        drv.prepare(guest_text(repo_patch.base(), options))
        reserve("A", 1)
        reserve("B", 1)
        data = drv.apply({"A": (1, options["A1"]), "B": (1, options["B1"])})
        if (
            not isinstance(data, dict)
            or data.get("A") != options["A1"]
            or data.get("B") != options["B1"]
        ):
            raise ValueError("driver returned source differing from the recorded proposals")
        with ThreadPoolExecutor(max_workers=2) as pool:
            future_a = pool.submit(assess, "A1", data["A"])
            future_b = pool.submit(assess, "B1", data["B"])
            attempt_a = future_a.result()
            attempt_b1 = future_b.result()
        attempts["A"].append(attempt_a)
        attempts["B"].append(attempt_b1)
        notes = ["A passed" if attempt_a["passed"] else "A failed"]
        if attempt_b1["passed"]:
            notes.append("B1 passed without repair")
        elif _repair_eligible(version, attempt_b1):
            reserve("B", 2)
            corrected = drv.apply({"B": (2, options["B2"])})
            if not isinstance(corrected, dict) or corrected.get("B") != options["B2"]:
                raise ValueError("driver returned source differing from the recorded correction")
            attempt_b2 = assess("B2", corrected["B"])
            attempts["B"].append(attempt_b2)
            notes.append(
                "B1 failed on exactly the archived failure set; single bounded correction B2 "
                + ("passed" if attempt_b2["passed"] else "failed")
            )
        else:
            notes.append(
                "blocked: B1 failure set differs from the archived failures or repair is disabled"
            )
        proof = drv.finish()
        mode = getattr(drv, "mode", "local-fork")
        reason = "Recorded proposals · " + "; ".join(notes)
    finally:
        drv.close()
    return {
        "mode": mode,
        "branches": [
            {"name": "A", "attempts": attempts["A"]},
            {"name": "B", "attempts": attempts["B"]},
        ],
        "proof": proof,
        "reason": reason,
    }


def validate_report(version, report) -> None:
    """Recompute expected attempts from the pinned sources; require exact equality."""
    from .line_driver import validate_proof

    validate_spec(version)
    if not isinstance(report, dict):
        raise ValueError("report must be an object")
    sources = _load_sources()
    body = _body(version)
    attempt_a = _assess_attempt(body, sources["A1"])
    attempt_b1 = _assess_attempt(body, sources["B1"])
    expected = [
        {"name": "A", "attempts": [attempt_a]},
        {"name": "B", "attempts": [attempt_b1]},
    ]
    if _repair_eligible(version, attempt_b1):
        expected[1]["attempts"].append(_assess_attempt(body, sources["B2"]))
    if _canon(report.get("branches")) != _canon(expected):
        raise ValueError("report branches differ from the independently recomputed attempts")
    mode = report.get("mode")
    if mode not in _MODES:
        raise ValueError("unsupported report mode: %r" % (mode,))
    validate_proof(report.get("proof"), report.get("branches"), mode)


def _pr_markdown(stream_id, version, branch, sha) -> str:
    return "\n".join(
        [
            "# Parse fortnight durations",
            "",
            "Local PR draft · Previously generated Vibe 5 Flash proposals, tested independently.",
            "No publication or external CI write.",
            "",
            "- stream: %s" % stream_id,
            "- Version %s, spec %s" % (version["number"], version["digest"]),
            "- Run %s, reviewed by %s" % (version["run_id"], version["approved_by"]),
            "- %d/%d candidate evaluations reserved" % (version["spent"], version["budget"]),
            "- Checks passed %d/%d"
            % (
                sum(c["passed"] for c in version["report"]["branches"][1]["attempts"][-1]["checks"]),
                len(version["report"]["branches"][1]["attempts"][-1]["checks"]),
            ),
            "- baseline: vercel/ms@%s" % repo_patch.PIN,
            "- branch: %s" % branch,
            "- candidate sha256: %s" % sha,
            "",
            "## Summary",
            "",
            "Parse fortnight, fortnights, fn and ftn as 14 days each while",
            "preserving formatting and existing units.",
            "",
            "## Verification",
            "",
            "Replayed locally against the pinned baseline with independent checks.",
            "See change.patch for the diff and evidence.json for all failures.",
            "",
        ]
    )


def _zip(entries) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    return buf.getvalue()


def bundle(stream_id, version) -> bytes:
    """Deterministic local PR draft ZIP for a selected version."""
    if not isinstance(version, dict) or version.get("stage") != "selected":
        raise ValueError('bundle requires a version in stage "selected"')
    selection = version.get("selection") or {}
    branch = selection.get("branch")
    sha = selection.get("sha256")
    if branch not in ("A", "B") or not isinstance(sha, str) or not sha:
        raise ValueError("selection must record a branch and a sha256")
    report = version.get("report")
    if not isinstance(report, dict):
        raise ValueError("selected version carries no report")
    validate_report(version, report)

    sources = _load_sources()
    attempts = {b["name"]: b["attempts"] for b in report["branches"]}
    final = attempts[branch][-1]
    if final["sha256"] != sha or not final["passed"]:
        raise ValueError("recorded selection must be the final passing attempt of its branch")
    source = sources[branch + str(len(attempts[branch]))]
    repo_patch._validate_candidate(repo_patch.base(), source, alias="ftn")

    failures = [
        {
            "branch": name,
            "sha256": attempt["sha256"],
            "group": check.get("group"),
            "input": check.get("input"),
            "expected": check.get("expected"),
            "before": check.get("before"),
            "after": check.get("after"),
        }
        for name in ("A", "B")
        for attempt in attempts[name]
        for check in attempt["checks"]
        if not check.get("passed")
    ]
    evidence = {"id": stream_id, "version": version, "failures": failures}
    entries = [
        ("PR.md", _pr_markdown(stream_id, version, branch, sha).encode("utf-8")),
        ("change.patch", final["diff"].encode("utf-8")),
        ("index.js", source.encode("utf-8")),
        ("license.md", repo_patch._fixture("license.md")),
        ("evidence.json", _canon(evidence).encode("utf-8")),
    ]
    return _zip(entries)
