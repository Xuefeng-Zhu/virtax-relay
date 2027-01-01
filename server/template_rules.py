"""Closed, deterministic inventory checks for the local workspace simulator.

The caller binds the normalized inputs, reviewed version and checkpoint digest to
the durable run. These functions have no authority to select or resume a run.
"""

import hashlib
import json
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{2,31}$")]
Generation = Annotated[int, Field(ge=1, lt=2**31)]
Quantity = Annotated[int, Field(ge=0, le=10_000)]


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Row(_Strict):
    sku: Literal["PAPER", "PENS", "FOLDERS", "LABELS", "TAPE", "BOXES", "CLIPS", "NOTES"]
    ordered: int = Field(ge=1, le=10_000)
    received: Quantity


class Check(_Strict):
    kind: Literal["max_shortage", "max_surplus", "max_mismatches"]
    limit: int = Field(ge=0, le=80_000)

    @model_validator(mode="after")
    def bound_count(self):
        if self.kind == "max_mismatches" and self.limit > 8:
            raise ValueError("Mismatch limit exceeds the maximum line count")
        return self


def _by_sku(rows: list[Row]) -> list[Row]:
    if len({r.sku for r in rows}) != len(rows):
        raise ValueError("Use each item once")
    return sorted(rows, key=lambda r: r.sku)


def _by_kind(checks: list[Check]) -> list[Check]:
    if len({c.kind for c in checks}) != len(checks):
        raise ValueError("Use each check once")
    return sorted(checks, key=lambda c: c.kind)


Rows = Annotated[list[Row], Field(min_length=2, max_length=8), AfterValidator(_by_sku)]
Checks = Annotated[list[Check], Field(min_length=1, max_length=3), AfterValidator(_by_kind)]
_rows = TypeAdapter(Rows)
_checks = TypeAdapter(Checks)


class Draft(_Strict):
    name: Name
    checks: Checks
    replace_draft: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class Activate(_Strict):
    name: Name
    version: int = Field(ge=1, le=10_000)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class Launch(Activate):
    pool_id: Literal["cluster", "linux"]
    pool_generation: Generation
    rows: Rows


class Action(_Strict):
    action: Literal["resume", "restore", "cancel"]
    generation: Generation
    pool_generation: Generation


def digest(obj) -> str:
    """SHA-256 of canonical UTF-8 JSON. Use normalized model_dump() values."""
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class _Line(Row):
    shortage: Quantity
    surplus: Quantity

    @model_validator(mode="after")
    def balanced(self):
        balanced = self.ordered + self.surplus == self.received + self.shortage
        if not balanced or (self.shortage and self.surplus):
            raise ValueError("Inconsistent line totals")
        return self

    def matches(self, item: Row) -> bool:
        return (self.sku, self.ordered, self.received) == (item.sku, item.ordered, item.received)


class _Checkpoint(_Strict):
    completed: int = Field(ge=1, le=4)
    rows: list[_Line] = Field(min_length=1, max_length=4)


def _line(row: Row) -> dict:
    delta = row.ordered - row.received
    return dict(**row.model_dump(), shortage=max(0, delta), surplus=max(0, -delta))


def checkpoint(rows: list[dict]) -> dict:
    """Compute the first half in normalized SKU order. The odd row stays pending."""
    items = _rows.validate_python(rows, strict=True)
    mid = len(items) // 2
    return dict(completed=mid, rows=[_line(r) for r in items[:mid]])


def finish(rows: list[dict], checks: list[dict], saved: dict) -> dict:
    """Continue from a validated prefix. The ledger must also check ownership and digest."""
    items = _rows.validate_python(rows, strict=True)
    rules = _checks.validate_python(checks, strict=True)
    state = _Checkpoint.model_validate(saved)
    n = state.completed
    if n != len(items) // 2 or n != len(state.rows):
        raise ValueError("Checkpoint progress mismatch")
    for line, original in zip(state.rows, items[:n], strict=True):
        if not line.matches(original):
            raise ValueError("Checkpoint item mismatch")
    lines = [line.model_dump() for line in state.rows] + [_line(r) for r in items[n:]]
    totals = {
        "max_shortage": sum(r["shortage"] for r in lines),
        "max_surplus": sum(r["surplus"] for r in lines),
        "max_mismatches": sum(r["ordered"] != r["received"] for r in lines),
    }
    results = [
        dict(**rule.model_dump(), actual=totals[rule.kind], passed=totals[rule.kind] <= rule.limit)
        for rule in rules
    ]
    return dict(passed=all(c["passed"] for c in results), checks=results, rows=lines)


class _Result(Check):
    actual: int = Field(ge=0, le=80_000)
    passed: bool


class _Report(_Strict):
    passed: bool
    rows: list[_Line] = Field(min_length=2, max_length=8)
    checks: list[_Result] = Field(min_length=1, max_length=3)


def verify(rows: list[dict], checks: list[dict], report: dict) -> bool:
    """Independently validate the artifact, including genuine failed business checks."""
    try:
        items = _rows.validate_python(rows, strict=True)
        rules = _checks.validate_python(checks, strict=True)
        data = _Report.model_validate(report)
    except ValidationError:
        return False
    if len(items) != len(data.rows) or len(rules) != len(data.checks):
        return False
    # _Line enforces both balance and a single direction of variance.
    for item, line in zip(items, data.rows, strict=True):
        if not line.matches(item):
            return False
    deltas = [r.received - r.ordered for r in items]
    expected = {
        "max_shortage": -sum(d for d in deltas if d < 0),
        "max_surplus": sum(d for d in deltas if d > 0),
        "max_mismatches": len(items) - deltas.count(0),
    }
    for rule, result in zip(rules, data.checks, strict=True):
        if (result.kind, result.limit) != (rule.kind, rule.limit):
            return False
        if result.actual != expected[rule.kind] or result.passed != (result.actual <= rule.limit):
            return False
    return data.passed == all(c.passed for c in data.checks)
