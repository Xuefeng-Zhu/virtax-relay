import copy
import json
import os

import pytest

from server import (
    brief_api,
    brief_events,
    brief_plan,
    brief_report,
    brief_spec,
    workstreams,
)


def _plan():
    return {
        "goal": "Ship relay brief",
        "checks": ["Brief summary is visible"],
        "out_of_scope": ["Rewrite all modules"],
        "question": {
            "ask": "Pick a backend",
            "options": [
                {"answer": "SQLite", "tradeoff": "Simple, less scale", "check": "Data persists restart"},
                {"answer": "Postgres", "tradeoff": "Scale, more ops", "check": "Concurrent writes ok"},
            ],
            "recommend": 0,
        },
    }


def test_contract_appends_selected_check():
    plan = _plan()
    out = brief_plan.contract(plan, 0, None)
    assert out["checks"] == plan["checks"] + [plan["question"]["options"][0]["check"]]


def test_contract_decision_reverses_outcome():
    plan = _plan()
    a = brief_plan.contract(plan, 0, None)
    b = brief_plan.contract(plan, 1, None)
    assert a["checks"][-1] == plan["question"]["options"][0]["check"]
    assert b["checks"][-1] == plan["question"]["options"][1]["check"]
    assert a["checks"][-1] != b["checks"][-1]


def test_contract_amendment_appended():
    plan = _plan()
    out = brief_plan.contract(plan, 0, "Add audit logging")
    assert out["amendment"] == out["checks"][-1] == "Add audit logging"


def test_contract_no_question_accepts_none_only():
    plan = _plan()
    plan["question"] = None
    assert brief_plan.contract(plan, None, None)["checks"] == plan["checks"]
    with pytest.raises(ValueError):
        brief_plan.contract(plan, 0, None)


@pytest.mark.parametrize("bad", [2, True])
def test_contract_rejects_invalid_decision(bad):
    with pytest.raises(ValueError):
        brief_plan.contract(_plan(), bad, None)


def test_contract_rejects_invalid_plan_shape():
    plan = _plan()
    del plan["goal"]
    with pytest.raises(ValueError):
        brief_plan.contract(plan, 0, None)


def test_contract_rejects_url_in_brief():
    plan = _plan()
    plan["goal"] = "See https://example.com for details"
    with pytest.raises(ValueError):
        brief_plan.contract(plan, 0, None)


@pytest.fixture
def proof():
    path = os.environ.get("RELAY_BRIEF_PROOF")
    if not path:
        pytest.skip("RELAY_BRIEF_PROOF not set")
    with open(path) as f:
        data = json.load(f)
    return data["v"], data["report"]


def test_report_valid(proof):
    v, report = proof
    assert brief_report.validate_report(v, report) is True


def _tamper_after_text(r):
    r["after"][1]["text"] = "tampered"


def _tamper_verdict_status(r):
    r["verdict"]["assessment"][0]["status"] = "untested"


def _tamper_draft_sha(r):
    r["draft"]["sha256"] = "0" * 64


def _tamper_criteria_covers(r):
    r["issue"]["criteria"][0]["covers"] = not r["issue"]["criteria"][0]["covers"]


def _tamper_branch_source(r):
    r["branches"][1]["attempts"][-1]["source"] = "tampered"


def _tamper_turns_code_raw(r):
    r["turns"]["code"]["raw"] = "tampered"


@pytest.mark.parametrize(
    "tamper",
    [
        _tamper_after_text,
        _tamper_verdict_status,
        _tamper_draft_sha,
        _tamper_criteria_covers,
        _tamper_branch_source,
        _tamper_turns_code_raw,
    ],
)
def test_report_tamper_rejected(proof, tamper):
    v, report = proof
    r = copy.deepcopy(report)
    tamper(r)
    with pytest.raises(ValueError):
        brief_report.validate_report(v, r)


def test_spec_goal_tamper_rejected(proof):
    v, _ = proof
    bad = copy.deepcopy(v)
    bad["design"]["plan"]["goal"] = "tampered goal"
    with pytest.raises(ValueError):
        brief_spec.validate_spec(bad)


def test_digest_changes_with_amendment_or_decision(proof):
    v, _ = proof
    plan = v
    base = workstreams.digest(plan)
    amended = copy.deepcopy(plan)
    amended["amendment"] = "extra amendment"
    assert workstreams.digest(amended) != base
    decided = copy.deepcopy(plan)
    decided["decision"] = 1 if decided.get("decision") == 0 else 0
    assert workstreams.digest(decided) != base


def test_unapproved_export_rejected(proof):
    v, report = proof
    streamid = v.get("streamid") or v.get("id") or "stream"
    with pytest.raises(ValueError):
        brief_api.bundle(streamid, {**v, "report": report})


def test_role_split_tags_and_total_calls(proof):
    v, report = proof
    events = report.get("events") or v.get("events") or []
    tags = [e for e in events if e["kind"] == "flow_intent"]
    assert 5 <= len(tags) <= 9
    assert {e["tag"] for e in tags} == set(report["turns"])
    assert all(e["role"] == brief_events._role_for(e["tag"]) for e in tags)
    assert {e["role"] for e in tags} == {"coding", "qa"}
