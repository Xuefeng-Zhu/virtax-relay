"""Flow policy: spec validation, event sequencing, report reconciliation.

Supplied public contracts (sibling modules):
  flow_source.validate(snapshot)  -> truthy or raises on invalid snapshot
  catalog_source.digest(snapshot) -> source_ref string
  catalog_source._SECRET_RE       -> compiled secret pattern
  shop_seal.seal(report)          -> report seal string

Every flow event is a triple (kind, tag, step); step binds the event to its
current reservation. A call tag is a flow_intent + flow_result
pair; both carry tag and role ("coding" for code/correct, else "qa").
flow_intent.sha256 is the hex sha256 of the UTF-8 prompt; flow_result.meta
.prompt_sha256 must equal it and flow_result.answer must be a str.
All cost fields must be zero.
"""

import hashlib
import re

from . import flow_source, shop_seal
from .catalog_source import _SECRET_RE, digest

__all__ = ["validate_spec", "event", "reconcile"]

_PHASE, _INTENT, _RESULT = "flow_phase", "flow_intent", "flow_result"
_CALLS = frozenset({"explore1", "explore2", "diagnose", "code", "correct", "judge"})
_CODING = frozenset({"code", "correct"})
_PHASES = frozenset(
    {"baseline", "explore", "diagnose", "repair", "guard", "recheck", "rebuild", "retest", "verify"}
)

# Canonical sequences as (kind, tag) pairs; steps match the reservation.
_A1 = [
    (_PHASE, "baseline"),
    (_PHASE, "explore"),
    (_INTENT, "explore1"),
    (_RESULT, "explore1"),
    (_INTENT, "explore2"),
    (_RESULT, "explore2"),
    (_PHASE, "diagnose"),
    (_INTENT, "diagnose"),
    (_RESULT, "diagnose"),
]
_B1_HEAD = [(_PHASE, "repair"), (_INTENT, "code"), (_RESULT, "code"), (_PHASE, "guard")]
_B1_CORRECT = [(_INTENT, "correct"), (_RESULT, "correct"), (_PHASE, "recheck")]
_B1_TAIL = [
    (_PHASE, "rebuild"),
    (_PHASE, "retest"),
    (_INTENT, "judge"),
    (_RESULT, "judge"),
    (_PHASE, "verify"),
]
_SEQUENCES = (
    _A1 + _B1_HEAD + _B1_TAIL,  # without correct
    _A1 + _B1_HEAD + _B1_CORRECT + _B1_TAIL,
)  # with correct

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_URL_RE = re.compile(r"(?:https?|ftp)://|www\.", re.IGNORECASE)
_CRED_RE = re.compile(
    r"password|passwd|api[_-]?key|access[_-]?key"
    r"|private[_-]?key|token|bearer|credential",
    re.IGNORECASE,
)
_TURN_KEYS = frozenset({"role", "prompt", "raw", "meta"})


def _flow_events(v):
    """Events of v filtered to kinds starting with 'flow_'."""
    return [
        e
        for e in (v.get("events") or [])
        if isinstance(e, dict) and str(e.get("kind", "")).startswith("flow_")
    ]


def _triples(events):
    return [(e.get("kind"), e.get("tag"), e.get("step")) for e in events]


def _is_prefix(triples, seq):
    """True if triples exactly match the head of seq, steps included."""
    return len(triples) <= len(seq) and all(
        (k, t) == seq[i] and s == ("A1" if i < len(_A1) else "B1") for i, (k, t, s) in enumerate(triples)
    )


def validate_spec(v):
    """Validate spec mapping v; raise ValueError on any violation."""
    if not isinstance(v, dict):
        raise ValueError("spec must be a mapping")
    if v.get("blueprint") != "github_app":
        raise ValueError("blueprint must be 'github_app'")
    if v.get("field_id") != "publicNext":
        raise ValueError("field_id must be 'publicNext'")
    if v.get("pool_id") != "linux":
        raise ValueError("pool_id must be 'linux'")
    if v.get("repair") is not False:
        raise ValueError("repair must be False")
    if v.get("examples") != []:
        raise ValueError("examples must be []")
    snapshot = v.get("snapshot")
    try:
        ok = flow_source.validate(snapshot)
    except Exception as exc:
        raise ValueError("snapshot failed flow_source.validate") from exc
    if ok is False:
        raise ValueError("snapshot failed flow_source.validate")
    if v.get("source_ref") != digest(snapshot):
        raise ValueError("source_ref != digest(snapshot)")
    if "journey" in v or "guidance" in v:
        raise ValueError("journey/guidance are not allowed")
    brief = v.get("brief")
    if not isinstance(brief, str):
        raise ValueError("brief must be a string")
    brief = brief.strip()
    if not 16 <= len(brief) <= 600:
        raise ValueError("brief trimmed length must be within 16..600")
    if not any(ch.isalpha() for ch in brief):
        raise ValueError("brief must be natural language")
    if _SECRET_RE.search(brief):
        raise ValueError("brief contains a secret")
    if _URL_RE.search(brief):
        raise ValueError("brief contains a URL")
    if _CRED_RE.search(brief):
        raise ValueError("brief contains credentials")
    if any(ord(c) < 32 or ord(c) == 127 for c in brief):
        raise ValueError("brief contains control characters")
    return True


def event(kind, detail, v):
    """Validate proposed event (kind, detail) against v's flow history.

    Previous flow_* events plus {"kind": kind, **detail} must form an exact
    prefix of a canonical sequence. Returns the new event record.
    """
    if not isinstance(v, dict):
        raise ValueError("v must be a mapping")
    if kind not in (_PHASE, _INTENT, _RESULT):
        raise ValueError(f"invalid flow kind: {kind!r}")
    if not isinstance(detail, dict) or "kind" in detail:
        raise ValueError("detail must be a mapping without 'kind'")
    new = {"kind": kind, **detail}
    if new.get("cost", 0) != 0:
        raise ValueError("cost must be zero")
    prev = _flow_events(v)
    triples = _triples(prev) + [(new.get("kind"), new.get("tag"), new.get("step"))]
    if not any(_is_prefix(triples, seq) for seq in _SEQUENCES):
        raise ValueError("event breaks the canonical sequence")
    tag = new.get("tag")
    if kind == _PHASE:
        if tag not in _PHASES:
            raise ValueError(f"invalid phase tag: {tag!r}")
        return new
    if tag not in _CALLS:
        raise ValueError(f"invalid call tag: {tag!r}")
    role = "coding" if tag in _CODING else "qa"
    if new.get("role") != role:
        raise ValueError(f"role must be {role!r} for call {tag!r}")
    if kind == _INTENT:
        sha = new.get("sha256")
        if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
            raise ValueError("flow_intent requires a sha256 hex digest")
        return new
    meta = new.get("meta")
    if not isinstance(meta, dict) or meta.get("cost_usd") != 0:
        raise ValueError("flow_result requires a zero-cost meta mapping")
    if not isinstance(new.get("answer"), str):
        raise ValueError("flow_result requires a str answer")
    intent = prev[-1] if prev else {}
    if intent.get("kind") != _INTENT or intent.get("tag") != tag:
        raise ValueError("flow_result must directly follow its flow_intent")
    if intent.get("sha256") != meta.get("prompt_sha256"):
        raise ValueError("meta.prompt_sha256 != intent sha256")
    return new


def reconcile(v, report):
    """Verify completed spec v against report; raise ValueError on mismatch."""
    if not isinstance(v, dict) or not isinstance(report, dict):
        raise ValueError("v and report must be mappings")
    run_id = v.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("v.run_id is required")
    events = _flow_events(v)
    history = []
    for e in events:  # order check via event()
        event(e.get("kind"), {k: val for k, val in e.items() if k != "kind"}, {"events": history})
        history.append(e)
    triples = _triples(events)
    if not any(len(triples) == len(seq) and _is_prefix(triples, seq) for seq in _SEQUENCES):
        raise ValueError("flow events are not an exact complete sequence")
    last = events[-1]
    if (last.get("kind"), last.get("tag")) != (_PHASE, "verify"):
        raise ValueError("last flow event must be the verify phase")
    if last.get("report_sha256") != shop_seal.seal(report):
        raise ValueError("verify report_sha256 != shop_seal.seal(report)")
    turns = report.get("turns")
    if not isinstance(turns, dict):
        raise ValueError("report.turns must be a mapping")
    intents = {e.get("tag"): e for e in events if e.get("kind") == _INTENT}
    results = {e.get("tag"): e for e in events if e.get("kind") == _RESULT}
    if set(turns) != set(intents) or set(turns) != set(results):
        raise ValueError("report.turns tags != stored call tags")
    for tag, turn in turns.items():
        if not isinstance(turn, dict) or set(turn) != _TURN_KEYS:
            raise ValueError(f"turn {tag!r} must have exactly role/prompt/raw/meta")
        intent, result = intents[tag], results[tag]
        if turn["role"] != intent.get("role") or turn["role"] != result.get("role"):
            raise ValueError(f"role mismatch for turn {tag!r}")
        prompt = turn["prompt"]
        if not isinstance(prompt, str) or hashlib.sha256(
            prompt.encode("utf-8")
        ).hexdigest() != intent.get("sha256"):
            raise ValueError(f"prompt sha256 mismatch for turn {tag!r}")
        if turn["meta"] != result.get("meta"):
            raise ValueError(f"meta mismatch for turn {tag!r}")
        if turn["raw"] != result.get("answer"):
            raise ValueError(f"raw/answer mismatch for turn {tag!r}")
    return True
