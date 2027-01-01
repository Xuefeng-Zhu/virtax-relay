"""Public Next runtime API."""

from __future__ import annotations

import hashlib
import json
import platform
import shutil
from pathlib import Path

from .flow_policy import event, reconcile, validate_spec
from .flow_runtime import execute
from .flow_verify import validate_report
from .line_runtime import _zip

__all__ = [
    "pins",
    "environment",
    "bundle",
    "validate_spec",
    "event",
    "reconcile",
    "validate_report",
    "execute",
]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def pins() -> dict:
    root = Path(__file__).resolve().parents[1]
    out: dict[str, str] = {}
    for p in sorted((root / "server").glob("flow_*.py")):
        out[p.relative_to(root).as_posix()] = _sha256_file(p)
    kit = root / "server" / "flow_kit"
    if kit.is_dir():
        for p in sorted(kit.rglob("*")):
            if p.is_file():
                out[p.relative_to(root).as_posix()] = _sha256_file(p)
    for rel in (
        "server/shop_seal.py",
        "server/shop_build.py",
        "server/app_build.sb",
        "web/package-lock.json",
        "scripts/flow-browser.cjs",
        "scripts/flow-check.cjs",
    ):
        p = root / rel
        if p.is_file():
            out[rel] = _sha256_file(p)
    return out


def environment() -> dict:
    root = Path(__file__).resolve().parents[1]
    if platform.system() != "Darwin":
        return {"ready": False, "reason": "requires macOS"}
    for tool in ("sandbox-exec", "node", "npm", "git"):
        if shutil.which(tool) is None:
            return {"ready": False, "reason": f"missing tool: {tool}"}
    for rel in ("web/node_modules/relay-ts-ast", ".local/shop-cache/_cacache"):
        if not (root / rel).exists():
            return {"ready": False, "reason": f"missing: {rel}"}
    return {"ready": True, "reason": "ok"}


def _ind(text) -> str:
    return "\n".join("    " + ln if ln.strip() else "" for ln in str(text).splitlines())


def bundle(stream_id, v, *, prior_pins=None):
    if prior_pins:
        raise ValueError("prior_pins not accepted")
    report = v["report"]
    if not validate_report(v, report):
        raise ValueError("report validation failed")
    if v.get("stage") != "selected":
        raise ValueError("stage must be 'selected'")
    if not v.get("approved_by"):
        raise ValueError("approved_by required")
    final = report["branches"][1]["attempts"][-1]
    if v.get("selection") != {"branch": "B", "sha256": final["sha256"]}:
        raise ValueError("selection mismatch")
    if final.get("passed") is not True:
        raise ValueError("final attempt did not pass")

    snap = v.get("snapshot") or {}
    issue = report.get("issue") or {}
    verdict = report.get("verdict") or {}

    pr = "\n".join(
        [
            f"# PR {stream_id}",
            "",
            "## Snapshot",
            _ind(f"repo: {snap.get('repo', '')}"),
            _ind(f"revision: {snap.get('revision', '')}"),
            "",
            "## Brief",
            _ind(v.get("brief", "")),
            "",
            "## Identifiers",
            _ind(f"task: {v.get('task', '')}"),
            _ind(f"run_id: {v.get('run_id', '')}"),
            _ind(f"digest: {v.get('digest', '')}"),
            "",
            "## Issue finding",
            _ind(issue.get("finding", "")),
            "",
            "## Verdict finding",
            _ind(verdict.get("finding", "")),
            "",
            "## Checks",
            _ind(json.dumps(final.get("checks", []), indent=2)),
            "",
            "## Candidate",
            _ind(f"path: {report.get('path', '')}"),
            _ind(f"sha256: {final.get('sha256', '')}"),
            "",
            "## Caveats",
            _ind("no external write"),
            _ind("local normalized build"),
            "",
        ]
    ).encode("utf-8")

    patch = final["diff"]
    if isinstance(patch, str):
        patch = patch.encode("utf-8")

    lic = snap.get("license", "")
    if isinstance(lic, str):
        lic = lic.encode("utf-8")

    evidence = json.dumps(
        {
            "task": stream_id,
            "v": {k: val for k, val in v.items() if k != "report"},
            "report": report,
        },
        indent=2,
        sort_keys=True,
    ).encode("utf-8")

    return _zip(
        [
            ("PR.md", pr),
            ("change.patch", patch),
            ("LICENSE", lic),
            ("evidence.json", evidence),
        ]
    )
