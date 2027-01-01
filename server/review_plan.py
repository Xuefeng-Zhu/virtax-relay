"""Synthetic order export review plan: guidance attach/authorize/preserve/evidence/proof."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, StrictBool, field_validator

from .controller import Conflict

QUESTION = "Which shipped orders should the CSV include?"
BASE_CRITERIA = {
    "export": ["filter", "pagination"],
    "format": ["format"],
    "empty": ["empty"],
    "access": ["access"],
    "list": ["list"],
}
CONSISTENCY_CRITERION = ["filter", "pagination"]
SAMPLE_KEYS = ("shipped", "second", "pending", "empty")
GUIDANCE_KEYS = {"question", "answer", "consistent", "note", "author", "criteria"}
BLUEPRINTS = ("orders",)


class Guidance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: Literal["matching", "page"] | None
    consistent: StrictBool
    note: str = ""

    @field_validator("note")
    @classmethod
    def _note(cls, value: str) -> str:
        if not isinstance(value, str) or not value.isprintable():
            raise ValueError("note must be single-line printable")
        value = value.strip()
        if len(value) > 200:
            raise ValueError("note must be 0..200 characters when trimmed")
        return value


def _stored(guidance: Guidance, author: str) -> dict[str, Any]:
    criteria = {k: list(inputs) for k, inputs in BASE_CRITERIA.items()}
    if guidance.consistent:
        criteria["consistency"] = list(CONSISTENCY_CRITERION)
    return {
        "question": QUESTION,
        "answer": guidance.answer,
        "consistent": guidance.consistent,
        "note": guidance.note,
        "author": author,
        "criteria": criteria,
    }


def _check_relation(v: dict, answer: Any, consistent: Any) -> None:
    if consistent and answer != "matching":
        raise ValueError("consistent guidance requires answer='matching'")
    if answer is None:
        if consistent:
            raise ValueError("unanswered guidance requires consistent=false")
    elif answer != v.get("scope"):
        raise ValueError("guidance.answer must exactly equal v['scope']")


def attach(v: dict, guidance: Guidance | None, author: str) -> None:
    if guidance is None:
        return
    if v.get("blueprint") not in BLUEPRINTS:
        raise ValueError("guidance is only allowed on orders blueprints")
    if not isinstance(author, str) or not author.strip():
        raise ValueError("a trusted author name is required")
    _check_relation(v, guidance.answer, guidance.consistent)
    v["guidance"] = _stored(guidance, author)


def _validate_stored(v: dict) -> None:
    g = v.get("guidance")
    if not isinstance(g, dict) or set(g) != GUIDANCE_KEYS:
        raise ValueError("malformed guidance fields")
    try:
        model = Guidance(answer=g["answer"], consistent=g["consistent"], note=g["note"])
    except Exception as exc:
        raise ValueError(f"invalid guidance values: {exc}") from exc
    if g["question"] != QUESTION:
        raise ValueError("invalid guidance question")
    if not isinstance(g["author"], str) or not g["author"].strip():
        raise ValueError("invalid guidance author")
    if g != _stored(model, g["author"]):
        raise ValueError("guidance criteria do not match answer/consistent")
    _check_relation(v, model.answer, model.consistent)


def authorize(v: dict) -> None:
    if "guidance" not in v:
        return None
    try:
        _validate_stored(v)
    except ValueError as exc:
        raise Conflict(str(exc)) from exc
    if v["guidance"]["answer"] is None:
        raise Conflict("guided version is pending: an answer is required before approval")
    return None


def preserve(latest: dict, guidance: Guidance | None) -> None:
    if "guidance" in latest and guidance is None:
        raise Conflict("a guided version cannot be revised without its guidance")
    return None


def _csv_bytes(value: Any, key: str) -> bytes:
    if isinstance(value, str):
        data = value.encode("utf-8")
    elif isinstance(value, (bytes, bytearray)):
        data = bytes(value)
    else:
        raise ValueError(f"sample {key!r} is missing or unreadable")
    if not data:
        raise ValueError(f"sample {key!r} is empty")
    return data


def evidence(v: dict, attempt: dict) -> dict[str, bytes] | None:
    if "guidance" not in v:
        return None
    authorize(v)
    g = v["guidance"]
    required = sorted({i for inputs in g["criteria"].values() for i in inputs})
    checks = attempt.get("checks")
    if not isinstance(checks, list):
        raise ValueError("attempt['checks'] must be a list")
    for name in required:
        rows = [c for c in checks if isinstance(c, dict) and c.get("input") == name]
        if len(rows) != 1:
            raise ValueError(f"required check {name!r} must appear exactly once")
        if rows[0].get("passed") is not True:
            raise ValueError(f"required check {name!r} did not pass")
    samples = attempt.get("samples")
    if not isinstance(samples, dict):
        raise ValueError("attempt['samples'] is missing")
    out = {k: _csv_bytes(samples.get(k), k) for k in SAMPLE_KEYS}
    if g["consistent"] and out["shipped"] != out["second"]:
        raise ValueError("consistent guidance requires shipped == second bytewise")
    return out


def proof(v: dict, attempt: dict) -> bytes:
    samples = evidence(v, attempt)
    if samples is None:
        raise Conflict("unguided versions produce no review proof")
    source = attempt.get("sha256")
    if not isinstance(source, str) or not source:
        raise ValueError("attempt['sha256'] branch source is required")
    doc = {
        "file": "review.json",
        "guidance": v["guidance"],
        "number": v["number"],
        "digest": v["digest"],
        "source": source,
        "files": {k: hashlib.sha256(data).hexdigest() for k, data in samples.items()},
    }
    return (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")


def reject_unchanged(latest: dict, proposed: dict) -> None:
    """Raise Conflict when a proposed revision changes nothing semantic."""
    before, after = latest.get("guidance"), proposed.get("guidance")
    if before is None or after is None:
        return  # legacy orders carry no guidance
    same_guidance = all(
        (before.get(k) or "").strip() == (after.get(k) or "").strip()
        if k == "note"
        else before.get(k) == after.get(k)
        for k in ("answer", "consistent", "note")
    )
    fields = ("scope", "pool_id", "pool_generation", "examples", "repair", "requirement")
    if same_guidance and all(latest.get(f) == proposed.get(f) for f in fields):
        raise Conflict("Change the answer, checks, note or compute grant before saving another version.")
