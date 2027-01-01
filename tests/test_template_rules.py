"""Pure inventory contract tests. All inputs are synthetic."""

import hashlib
import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from server import template_rules as rules

ROWS = [
    dict(sku="PENS", ordered=6, received=8),
    dict(sku="BOXES", ordered=5, received=3),
    dict(sku="NOTES", ordered=1, received=1),
]
CHECKS = [
    dict(kind="max_surplus", limit=2),
    dict(kind="max_mismatches", limit=2),
    dict(kind="max_shortage", limit=2),
]
VERSION = dict(name="office-1", version=1, digest="a" * 64)
LAUNCH = dict(**VERSION, pool_id="cluster", pool_generation=1, rows=ROWS)


def test_normalized_hash_and_json_roundtrip():
    draft = rules.Draft(name="office-1", checks=CHECKS)
    launch = rules.Launch.model_validate(LAUNCH)
    assert [c.kind for c in draft.checks] == sorted(c["kind"] for c in CHECKS)
    assert [r.sku for r in launch.rows] == ["BOXES", "NOTES", "PENS"]
    other = rules.Launch.model_validate_json(json.dumps(LAUNCH | {"rows": ROWS[::-1]}))
    assert launch == other
    assert draft == rules.Draft(name="office-1", checks=CHECKS[::-1])
    assert rules.digest(launch.model_dump()) == rules.digest(other.model_dump())
    assert rules.digest({"b": 1, "a": 2}) == hashlib.sha256(b'{"a":2,"b":1}').hexdigest()
    with pytest.raises(ValueError):
        rules.digest(float("nan"))


@pytest.mark.parametrize(
    "patch",
    [
        dict(name="ab"),
        dict(name="x" * 33),
        dict(name="invoice\n"),
        dict(name="a/b"),
        dict(name="Public"),
        dict(version=True),
        dict(version=10_001),
        dict(digest="A" * 64),
        dict(digest="0" * 63),
        dict(pool_id="native"),
        dict(pool_generation=0),
        dict(pool_generation=2**31),
        dict(tenant="cedar"),
        dict(path="items.json"),
        dict(url="https://example.invalid"),
        dict(rows=ROWS[:1]),
        dict(rows=ROWS * 3),
        dict(rows=[ROWS[0], ROWS[0] | {"ordered": 42}]),
    ],
)
def test_launch_is_closed(patch):
    with pytest.raises(ValidationError):
        rules.Launch.model_validate(LAUNCH | patch)


@pytest.mark.parametrize(
    "patch",
    [
        dict(sku="CUSTOM"),
        dict(sku="=3+4"),
        dict(ordered=0),
        dict(ordered=10_001),
        dict(received=-1),
        dict(received=10_001),
        dict(received=True),
        dict(received="1"),
        dict(received=1.0),
        dict(script="text"),
    ],
)
def test_bad_rows_rejected_at_submission_and_replay(patch):
    rows = [ROWS[0] | patch, *ROWS[1:]]
    with pytest.raises(ValidationError):
        rules.Launch.model_validate(LAUNCH | dict(rows=rows))
    with pytest.raises(ValidationError):
        rules.checkpoint(rows)


@pytest.mark.parametrize(
    "checks",
    [
        [],
        CHECKS * 2,
        [CHECKS[0], CHECKS[0] | {"limit": 8}],
        [dict(kind="max_surplus", limit=False)],
        [dict(kind="max_surplus", limit=80_001)],
        [dict(kind="max_mismatches", limit=9)],
        [dict(kind="max_shortage", limit=-1)],
        [dict(kind="custom", limit=1)],
        [dict(kind="max_shortage", limit=3, expression="a + b")],
    ],
)
def test_only_reviewable_limits(checks):
    with pytest.raises(ValidationError):
        rules.Draft(name="office-1", checks=checks)
    with pytest.raises(ValidationError):
        rules.finish(ROWS, checks, rules.checkpoint(ROWS))


def test_version_and_action_require_specific_targets():
    assert rules.Activate(**VERSION).model_dump() == VERSION
    with pytest.raises(ValidationError):
        rules.Activate(**VERSION, checks=CHECKS)
    action = dict(action="resume", generation=1, pool_generation=1)
    for kind in ("resume", "restore", "cancel"):
        assert rules.Action.model_validate(action | dict(action=kind)).action == kind
    for patch in (
        dict(action="publish"),
        dict(generation=0),
        dict(pool_generation=True),
        dict(owner=True),
    ):
        with pytest.raises(ValidationError):
            rules.Action.model_validate(action | patch)


def test_continue_uses_saved_rows_and_only_computes_remainder(monkeypatch):
    saved = json.loads(json.dumps(rules.checkpoint(ROWS)))
    assert saved == {"completed": 1, "rows": [ROWS[1] | dict(shortage=2, surplus=0)]}
    observed = []
    line = rules._line

    def trace(item):
        observed.append(item.sku)
        return line(item)

    monkeypatch.setattr(rules, "_line", trace)
    report = rules.finish(ROWS, CHECKS, saved)
    assert observed == ["NOTES", "PENS"]
    assert report["passed"] is True
    assert [c["actual"] for c in report["checks"]] == [2, 2, 2]
    assert report["rows"][0] == saved["rows"][0]
    assert rules.verify(ROWS, CHECKS, report)
    assert rules.finish(ROWS[::-1], CHECKS, saved) == report
    report["rows"][0]["received"] = 0
    assert saved == rules.checkpoint(ROWS)


def test_changed_row_and_changed_threshold_each_change_report():
    changed = [ROWS[0] | dict(received=9), *ROWS[1:]]
    strict = [CHECKS[0] | dict(limit=1)]
    first = rules.finish(ROWS, CHECKS, rules.checkpoint(ROWS))
    second = rules.finish(changed, CHECKS, rules.checkpoint(changed))
    third = rules.finish(ROWS, strict, rules.checkpoint(ROWS))
    assert first["passed"] and not second["passed"] and not third["passed"]
    assert len({rules.digest(r) for r in (first, second, third)}) == 3
    assert rules.verify(changed, CHECKS, second) and rules.verify(ROWS, strict, third)
    assert not rules.verify(ROWS, CHECKS, second)
    assert not rules.verify(ROWS, CHECKS, third)


def test_maximum_size_limits_and_deterministic_evidence():
    items = "PAPER PENS FOLDERS LABELS TAPE BOXES CLIPS NOTES".split()
    rows = [dict(sku=sku, ordered=10_000, received=0) for sku in items]
    checks = [dict(kind="max_shortage", limit=80_000), dict(kind="max_mismatches", limit=8)]
    saved = rules.checkpoint(rows)
    report = rules.finish(rows, checks, saved)
    assert saved["completed"] == 4
    assert report["passed"] and rules.verify(rows, checks, report)
    assert [c["actual"] for c in report["checks"]] == [8, 80_000]
    assert len(json.dumps(report)) < 2048


def test_checkpoint_tampering_rejected():
    good = rules.checkpoint(ROWS)
    for patch in [
        dict(ordered=4, shortage=1),
        dict(sku="PENS"),
        dict(shortage=1),
        dict(shortage=3, surplus=1),
        dict(surplus=False),
        dict(extra=1),
    ]:
        with pytest.raises(ValueError):
            rules.finish(ROWS, CHECKS, good | dict(rows=[good["rows"][0] | patch]))
    for patch in [dict(completed=2), dict(completed=True), dict(rows=[]), dict(rows=good["rows"] * 2)]:
        with pytest.raises(ValueError):
            rules.finish(ROWS, CHECKS, good | patch)


def test_verify_checks_types_and_every_result_field():
    good = rules.finish(ROWS, CHECKS, rules.checkpoint(ROWS))
    for invalid in (
        None,
        {},
        good | {"passed": 1},
        good | {"passed": False},
        good | {"extra": 1},
        good | {"rows": []},
        good | {"checks": good["checks"][::-1]},
    ):
        assert not rules.verify(ROWS, CHECKS, invalid)
    for key, patch in [
        ("rows", dict(shortage=3)),
        ("rows", dict(ordered=6, shortage=3)),
        ("rows", dict(sku="TAPE")),
        ("checks", dict(limit=4)),
        ("checks", dict(actual=0)),
        ("checks", dict(passed=1)),
        ("checks", dict(passed=False)),
    ]:
        changed = deepcopy(good)
        changed[key][0].update(patch)
        assert not rules.verify(ROWS, CHECKS, changed)
