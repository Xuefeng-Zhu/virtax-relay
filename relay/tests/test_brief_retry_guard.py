import json

import pytest

from server import brief_diagnose as bd
from server import brief_scoped
from server import brief_evidence as ev


CRITERIA = [{'op': 'contains'}]
ROWS = [{'passed': False}]


def _patch_scoped(monkeypatch):
    def fake_prompt(v, frames):
        return json.dumps({'prompt': 'qa'})

    def fake_assess(v, issue, frames):
        return issue, CRITERIA, ROWS, issue['ok']

    monkeypatch.setattr(brief_scoped, 'prompt', fake_prompt)
    monkeypatch.setattr(brief_scoped, 'assess', fake_assess)


def _make_ask(issues, calls):
    remaining = iter(issues)

    def ask(tag, target, prompt):
        calls.append((tag, target, prompt))
        return next(remaining)

    return ask


def _tags(calls):
    return [tag for tag, _, _ in calls]


def test_first_success(monkeypatch):
    v = {'design': {'protocol': 'scoped-v3'}}
    _patch_scoped(monkeypatch)
    calls = []
    issue = {'ok': True, 'id': 'i1'}
    ask = _make_ask([issue], calls)

    result = bd.qualify(v, [], ask, [], modern=True)

    assert result == (issue, CRITERIA)
    assert _tags(calls) == ['diagnose']
    assert calls[0][1] == 'qa'
    assert json.loads(calls[0][2]) == {'prompt': 'qa'}
    assert 'coder' not in _tags(calls)


def test_retry_then_success(monkeypatch):
    v = {'design': {'protocol': 'scoped-v3'}}
    _patch_scoped(monkeypatch)
    calls = []
    first = {'ok': False, 'id': 'i1'}
    second = {'ok': True, 'id': 'i2'}
    ask = _make_ask([first, second], calls)

    result = bd.qualify(v, [], ask, [], modern=True)

    assert result == (second, CRITERIA)
    assert _tags(calls) == ['diagnose', 'rediagnose']
    assert all(target == 'qa' for _, target, _ in calls)
    assert 'coder' not in _tags(calls)


def test_retry_again_invalid(monkeypatch):
    v = {'design': {'protocol': 'scoped-v3'}}
    _patch_scoped(monkeypatch)
    calls = []
    ask = _make_ask([{'ok': False, 'id': 'i1'}, {'ok': False, 'id': 'i2'}], calls)

    with pytest.raises(ValueError):
        bd.qualify(v, [], ask, [], modern=True)

    assert _tags(calls) == ['diagnose', 'rediagnose']
    assert 'coder' not in _tags(calls)


def test_existing_replan1_prohibits_extra_retry(monkeypatch):
    v = {'design': {'protocol': 'scoped-v3'}}
    _patch_scoped(monkeypatch)
    calls = []
    ask = _make_ask([{'ok': False, 'id': 'i1'}], calls)

    with pytest.raises(ValueError):
        bd.qualify(v, [], ask, ['replan1'], modern=True)

    assert _tags(calls) == ['diagnose']
    assert 'coder' not in _tags(calls)


def test_can_repair_disallows_two_inconsistent_assessments():
    criteria = [{'op': 'contains', 'covers': [1, 2], 'frame': 2}]
    rows = [{'frame': 2, 'passed': False}]
    assessments = [
        {'id': 1, 'status': 'fail', 'frame': 2},
        {'id': 2, 'status': 'pass', 'frame': 2},
    ]

    assert ev.can_repair(criteria, rows, {"pass":False, "assessment":assessments}) is False
