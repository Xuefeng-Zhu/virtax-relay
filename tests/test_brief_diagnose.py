import pytest

from server import brief_diagnose as d


def _patch(monkeypatch):
    monkeypatch.setattr(d.brief_qa, "diagnosis", lambda v, f: '{"prompt":"qa"}')
    monkeypatch.setattr(d.brief_qa, "scoped_prompt", lambda prompt, *a, **k: prompt)
    monkeypatch.setattr(d.brief_qa, "rules", lambda v, i, f: i["criteria"])
    monkeypatch.setattr(d.brief_observations, "checks", lambda c, f: c)


def _make_ask(calls, fail_first=False):
    def ask(tag, role, prompt):
        calls.append(tag)
        if fail_first:
            raise RuntimeError("boom")
        return {
            "criteria": [
                {"op": "contains", "passed": True},
                {"op": "contains", "passed": tag == "diagnose"},
            ]
        }

    return ask


def test_diagnose_then_rediagnose_returns_second_issue(monkeypatch):
    _patch(monkeypatch)
    calls = []
    issues = d.qualify({}, [], _make_ask(calls), {})
    assert calls == ["diagnose", "rediagnose"]
    assert issues[0]["criteria"] == issues[1] and issues[1][-1]["passed"] is False


def test_existing_replan_turn_raises_after_diagnose(monkeypatch):
    _patch(monkeypatch)
    calls = []
    with pytest.raises(ValueError):
        d.qualify({}, [], _make_ask(calls), {"replan1": {}})
    assert calls == ["diagnose"]


def test_ask_runtime_error_propagates_on_first_call(monkeypatch):
    _patch(monkeypatch)
    calls = []
    with pytest.raises(RuntimeError):
        d.qualify({}, [], _make_ask(calls, fail_first=True), {})
    assert calls == ["diagnose"]
