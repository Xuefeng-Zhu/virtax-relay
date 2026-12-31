import json

import pytest

from server import pages_code, pages_plan
from server import pages_code as code
from server import pages_loop as loop
from server.pages_loop import validate_judge
from server.pages_plan import JUDGE_RULE


def make_v():
    return {
        "brief": "Add a completed-tasks archive page with reopen support.",
        "examples": [
            {"input": "newestFirst", "expected": 1},
            {"input": "reopenAll", "expected": 0},
        ],
        "snapshot": {
            "repo": "todo-app",
            "revision": "abc123",
            "adapter": "next",
            "text": 'import TodoApp from "@/components/TodoApp";\n\nexport default function Page() {\n  return <TodoApp />;\n}\n',
        },
    }


def make_proposal():
    return {
        "select": "todos.filter(t => t.completed).sort((a, b) => b.createdAt - a.createdAt)",
        "reopen": "() => toggle(todo.id)",
        "link": '<a href="/completed/">Completed tasks</a>',
        "back": '<a href="/">Back to tasks</a>',
        "heading": "Completed tasks",
        "empty": "No completed tasks",
        "button": "Reopen",
    }


def make_probe():
    return {
        "titles": ["alpha", "beta", "gamma"],
        "steps": ["add:0", "add:1", "done:0", "add:2", "done:2", "open"],
    }


def test_files_valid_rendering():
    files = pages_code.files(make_v(), make_proposal())
    assert set(files) == {"app/completed/page.tsx", "app/page.tsx"}
    page = files["app/completed/page.tsx"]
    assert "{todo.title}" in page
    assert 'href="/completed/"' in files["app/page.tsx"]
    assert all(isinstance(p, str) and isinstance(t, str) for p, t in files.items())
    assert files["app/page.tsx"].startswith('import TodoApp from "@/components/TodoApp";')


def test_files_forbidden_markup():
    p = make_proposal()
    p["heading"] = "<script>alert(1)</script>"
    with pytest.raises(ValueError):
        pages_code.files(make_v(), p)


def test_files_disallowed_handler():
    p = make_proposal()
    p["reopen"] = "() => fetch('/api/delete', {method: 'POST'})"
    with pytest.raises(ValueError):
        pages_code.files(make_v(), p)


def test_files_extra_keys():
    p = make_proposal()
    p["unexpected"] = "x"
    with pytest.raises(ValueError):
        pages_code.files(make_v(), p)


def test_validate_plan_valid():
    assert pages_plan.validate_plan(make_probe()) is None


def test_validate_plan_invalid_data():
    bad = make_probe()
    bad["titles"] = ["alpha", "alpha", "gamma"]
    with pytest.raises(ValueError):
        pages_plan.validate_plan(bad)
    bad = make_probe()
    bad["titles"] = ["a" * 33, "beta", "gamma"]
    with pytest.raises(ValueError):
        pages_plan.validate_plan(bad)
    bad = make_probe()
    bad["steps"] = ["add:0", "done:9"]
    with pytest.raises(ValueError):
        pages_plan.validate_plan(bad)


def test_validate_follow_valid():
    follow = {"steps": ["reload", "reopen:0", "home", "open", "home", "reload"]}
    assert pages_plan.validate_follow(make_v(), make_probe(), follow) is None


def test_validate_follow_requires_two_distinct_reopens():
    follow = {"steps": ["reopen:0", "reopen:0"]}
    with pytest.raises(ValueError):
        pages_plan.validate_follow(make_v(), make_probe(), follow)


def test_validate_follow_missing_return_or_wrong_route():
    with pytest.raises(ValueError):
        pages_plan.validate_follow(make_v(), make_probe(), {"steps": ["reload"]})
    with pytest.raises(ValueError):
        pages_plan.validate_follow(make_v(), make_probe(), {"steps": ["reload", "bogus"]})


def test_archive_full_reopen():

    v = make_v()
    v["examples"][1]["expected"] = 1
    follow = ["reload", "reopen:1", "home", "open", "reopen:0", "home", "reload"]
    probe = make_probe()
    assert pages_plan.validate_follow(v, probe, {"steps": follow}) is None

    with pytest.raises(ValueError):
        pages_plan.validate_follow(make_v(), probe, {"steps": follow})

    second_reopen_row_one = ["reload", "reopen:1", "home", "open", "reopen:1", "home", "reload"]
    with pytest.raises(ValueError):
        pages_plan.validate_follow(v, make_probe(), {"steps": second_reopen_row_one})


def test_happy_586_chars_preserved():
    finding = ("The response looks correct and complete. " * 20)[:586]
    verdict = {"pass": True, "finding": finding}
    assert validate_judge(verdict) == verdict and len(verdict["finding"]) == 586


@pytest.mark.parametrize(
    "bad",
    [
        {"pass": True},
        {"pass": True, "finding": "abc", "extra": 0},
        "not a dict",
        {"pass": "yes", "finding": "abc"},
        {"pass": True, "finding": 42},
        {"pass": True, "finding": "ab"},
        {"pass": True, "finding": "x" * 1601},
        {"pass": True, "finding": "   "},
        {"pass": True, "finding": "a\nb"},
        {"pass": True, "finding": "a < b"},
        {"pass": True, "finding": "see https://x.co"},
        {"pass": True, "finding": "ctrl\x00char"},
    ],
)
def test_rejects_invalid(bad):
    with pytest.raises(ValueError):
        validate_judge(bad)


def test_judge_rule():
    assert "200" in JUDGE_RULE and "sentence" in JUDGE_RULE


def _reorder(o):
    return json.loads(json.dumps(o, sort_keys=True))


def _t(checks, frames):
    return dict(checks=checks, frames=frames)


def test_code_prompt_identical_under_dict_reorder():
    fb = {
        "pass": False,
        "finding": "Bad order",
        "differences": [{"passed": False, "input": "open", "actual": "A,B"}],
    }
    assert code.code_prompt(make_v(), make_proposal(), fb) == code.code_prompt(
        make_v(), _reorder(make_proposal()), _reorder(fb)
    )


def test_guard_baseline_accepts_then_rejects_first_failure():
    loop.guard_baseline(
        _t(
            [{"passed": True}, {"passed": False}],
            [{"issue": ""}, {"op": "open", "issue": "missing link /completed/"}],
        )
    )
    with pytest.raises(ValueError):
        loop.guard_baseline(
            _t(
                [{"passed": False}, {"passed": False}],
                [{"issue": ""}, {"op": "open", "issue": "missing link /completed/"}],
            )
        )


def test_guard_rejects_unexpected_timeout():
    with pytest.raises(ValueError):
        loop.guard_baseline(_t([{"passed": False}], [{"op": "open", "issue": "timeout"}]))


def test_bind_sources_hash_and_drift(tmp_path):
    (tmp_path / "a.ts").write_text("ok")
    out = loop.bind_sources(tmp_path, {"a.ts": "ok"}, {})
    assert out["targets_sha256"] == loop.sha(loop.canonical({"a.ts": "ok"}))
    (tmp_path / "a.ts").write_text("changed")
    with pytest.raises(ValueError):
        loop.bind_sources(tmp_path, {"a.ts": "ok"}, {})
