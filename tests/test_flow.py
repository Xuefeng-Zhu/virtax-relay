import copy
import json
import os
import re

import pytest

from server.flow_checks import checks
from server.flow_plan import actions
from server.flow_policy import validate_spec
from server.flow_source import validate as validate_source
from server.flow_verify import validate_report


def _tokens(path):
    tokens = []
    for part in path.split("."):
        m = re.match(r"^([^\[\]]+)((?:\[\d+\])*)$", part)
        if not m:
            raise KeyError(path)
        tokens.append(m.group(1))
        tokens.extend(int(i) for i in re.findall(r"\[(\d+)\]", m.group(2)))
    return tokens


def _tamper(obj, path, mutate):
    """Deep-copy obj and replace the value at path with mutate(old_value)."""
    tokens = _tokens(path)
    new = copy.deepcopy(obj)
    cur = new
    for t in tokens[:-1]:
        cur = cur[t]
    last = tokens[-1]
    cur[last] = mutate(cur[last])
    return new


def _corrupt(old):
    if isinstance(old, bool):
        return not old
    if isinstance(old, str):
        return old + "-tampered"
    if isinstance(old, int):
        return old + 1
    if isinstance(old, dict):
        new = copy.deepcopy(old)
        new["tampered"] = True
        return new
    if isinstance(old, list):
        return copy.deepcopy(old) + ["tampered"]
    return "tampered"


@pytest.fixture
def evidence():
    """Load the recorded run pointed at by RELAY_NEXT_EVIDENCE, or skip.

    The file must contain {\"v\": ..., \"report\": ...} captured from an actual
    run; nothing here simulates a model response.
    """
    path = os.environ.get("RELAY_NEXT_EVIDENCE")
    if not path:
        pytest.skip("RELAY_NEXT_EVIDENCE not set; no recorded run to verify")
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or "v" not in data or "report" not in data:
        pytest.skip('evidence file must be a JSON object with keys "v" and "report"')
    return data["v"], data["report"]


def test_validate_report_accepts_recorded_run(evidence):
    v, report = evidence
    assert validate_report(v, report) is True


@pytest.mark.parametrize(
    "path",
    [
        "after[1].text",
        "before[0].sha256",
        "branches[1].attempts[0].source",
        "turns.code.raw",
        "verdict.pass",
    ],
)
def test_validate_report_rejects_tampering(evidence, path):
    v, report = evidence
    try:
        tampered = _tamper(report, path, _corrupt)
    except (KeyError, IndexError, TypeError):
        pytest.skip(f"report has no path {path!r}")
    with pytest.raises(ValueError):
        validate_report(v, tampered)


def test_validate_report_rejects_removed_flow_result_event(evidence):
    v, report = evidence
    events = v.get("events") or []
    idx = next(
        (i for i, e in enumerate(events) if isinstance(e, dict) and e.get("kind") == "flow_result"),
        None,
    )
    if idx is None:
        pytest.skip("no entry with kind 'flow_result' in v['events']")
    v2 = copy.deepcopy(v)
    del v2["events"][idx]
    with pytest.raises(ValueError):
        validate_report(v2, report)


def test_validate_spec_accepts_recorded_spec(evidence):
    v, _ = evidence
    assert validate_spec(v) is True


SPEC_TAMPERS = {
    "source_ref": ["source_ref"],
    "field_id": ["field_id"],
    "repair": ["repair"],
    "brief_url": ["brief"],
    "pool_id": ["pool_id"],
}


@pytest.mark.parametrize("field", sorted(SPEC_TAMPERS))
def test_validate_spec_rejects_mutation(evidence, field):
    v, _ = evidence
    for path in SPEC_TAMPERS[field]:
        try:
            tampered = _tamper(
                v, path, (lambda s: s + " https://example.org") if field == "brief_url" else _corrupt
            )
        except (KeyError, IndexError, TypeError):
            continue
        with pytest.raises(ValueError):
            validate_spec(tampered)
        return
    pytest.skip(f"spec has none of the paths {SPEC_TAMPERS[field]!r}")


def test_flow_source_rejects_poisoned_editable_path(evidence):
    v, _ = evidence
    snapshot = copy.deepcopy(v["snapshot"])
    validate_source(snapshot)  # the recorded snapshot itself must be valid
    editable = snapshot.get("editable") or []
    if not editable:
        pytest.skip("snapshot has no editable entries")
    if isinstance(editable[0], dict):
        editable[0]["path"] = "../bad.ts"
    else:
        editable[0] = "../bad.ts"
    with pytest.raises(ValueError):
        validate_source(snapshot)


@pytest.mark.parametrize("op", ["shell", "link", "navigation"])
def test_actions_rejects_forbidden_operation(op):
    with pytest.raises(ValueError):
        actions({"reason": "text", "actions": [{"op": op}]})


FRAMES = [
    {"seq": 0, "text": "Old baseline", "controls": []},
    {"seq": 1, "text": "New then Old", "controls": []},
    {"seq": 2, "text": "Newest entry", "controls": []},
]


def _row(criteria):
    rows = checks(criteria, FRAMES)
    assert len(rows) == len(criteria)
    row = rows[0]
    assert {"input", "actual", "expected", "passed", "frame"} <= set(row)
    return row


def test_checks_before_ordering():
    row = _row([{"frame": 1, "label": "newest first", "op": "before", "value": "New", "other": "Old"}])
    assert row["passed"] is True
    assert row["frame"] == 1


def test_checks_before_ordering_reversed():
    row = _row([{"frame": 1, "label": "newest first", "op": "before", "value": "Old", "other": "New"}])
    assert row["passed"] is False


def test_checks_contains():
    assert _row([{"frame": 1, "label": "has new", "op": "contains", "value": "New"}])["passed"] is True
    assert (
        _row([{"frame": 1, "label": "has missing", "op": "contains", "value": "Missing"}])["passed"]
        is False
    )


def test_checks_absence():
    assert (
        _row([{"frame": 1, "label": "lacks missing", "op": "absent", "value": "Missing"}])["passed"]
        is True
    )
    assert _row([{"frame": 1, "label": "lacks new", "op": "absent", "value": "New"}])["passed"] is False
