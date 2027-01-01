import hashlib
import json
from pathlib import Path

from . import flow_api, line_runtime
from .brief_cycle import execute
from .brief_events import event, reconcile
from .brief_report import validate_report
from .brief_spec import validate_spec
from .flow_api import environment

__all__ = [
    "environment",
    "execute",
    "validate_spec",
    "validate_report",
    "event",
    "reconcile",
    "pins",
    "bundle",
]


def pins():
    out = {**flow_api.pins()}
    for path in sorted(Path(__file__).parent.glob("brief_*.py")):
        out[f"server/{path.name}"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def bundle(stream_id, v, *, prior_pins=None):
    if prior_pins is not None:
        raise ValueError("prior_pins are not accepted")
    if v.get("stage") != "selected":
        raise ValueError("stage must be selected")
    if not v.get("approved_by"):
        raise ValueError("approved_by must be truthy")
    report = v["report"]
    if validate_report(v, report) is not True:
        raise ValueError("report failed validation")
    attempts = report["branches"][1]["attempts"]
    if not attempts or not attempts[-1].get("passed"):
        raise ValueError("last branch B attempt must have passed")
    attempt = attempts[-1]
    digest = attempt["sha256"]
    if v.get("selection") != {"branch": "B", "sha256": digest}:
        raise ValueError("selection must match the last branch B attempt")
    draft = report.get("draft")
    if draft is None:
        raise ValueError("report.draft must be nonnull")
    if draft.get("sha256") != digest:
        raise ValueError("draft sha256 is incorrect")
    snapshot = v["snapshot"]
    evidence = {
        "stream_id": stream_id,
        "digest": v["digest"],
        "artifact_sha256": digest,
        "repo": snapshot["repo"],
        "revision": snapshot["revision"],
        "brief": v["brief"],
        "plan": v["design"]["plan"],
        "decision": v["decision"],
        "amendment": v["amendment"],
        "report": report,
    }
    from . import brief_choice, brief_spec
    if brief_choice.modern(v):
        evidence.update(effective_scope=brief_spec.scope(v), excluded=v.get("excluded", []))
    entries = [
        ("PR.md", f"{draft['title']}\n\n{draft['body']}".encode("utf-8")),
        ("change.patch", attempt["diff"].encode("utf-8")),
        ("LICENSE", snapshot["license"].encode("utf-8")),
        ("evidence.json", json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode("utf-8")),
    ]
    return line_runtime._zip(entries)
