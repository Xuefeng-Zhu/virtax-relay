"""Run a local Python fixture as the operator program. No network or credentials."""

import sys
import time
import traceback

import pytest

from server.hub import workspace
from server.hub.model import CHECKS, LIMIT, Model, ModelError

BEFORE = {"app/a.py": b"old", "app/remove": b"old", "private": b"\xff"}
PATHS = {"app/a.py", "app/remove", "app/add"}


def fixture(program, **options):
    config = dict(allowed_paths=PATHS, in_scope=lambda text: text == "hint")
    return Model((sys.executable, "-I", "-B", "-c", program), **(config | options))


def test_exact_scope_private_process_and_editor_compatibility(monkeypatch):
    monkeypatch.setenv("MODEL_TEST_TOKEN", "must-not-cross")
    driver = fixture("""
import json, os, resource, sys
assert not os.listdir() and os.path.samefile(os.getcwd(), os.environ['HOME'])
assert not os.environ.get("MODEL_TEST_TOKEN")
assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
assert resource.getrlimit(resource.RLIMIT_NOFILE) == (64, 64)
assert os.getsid(0) == os.getpid()
assert json.load(sys.stdin) == {
    "instructions": ["hint"], "plan": "改进",
    "files": {"app/a.py": "old", "app/remove": "old", "app/add": None},
}
print(json.dumps({"changes":{"app/a.py":"新", "app/remove":None, "app/add":"new"}}))
""")
    assert driver.in_scope("hint") and not driver.in_scope("another repository")
    result = driver.propose("改进", BEFORE, ["hint"])
    assert result == {"app/a.py": "新".encode(), "app/remove": None, "app/add": b"new"}
    after = workspace.propose(
        BEFORE,
        result,
        repo="app",
        authorized_repo="app",
        root="app",
        plan_approved=True,
        remaining=1,
        expected=workspace.tree_digest(BEFORE),
    )
    assert after == {"app/a.py": "新".encode(), "private": b"\xff", "app/add": b"new"}


def test_retry_only_includes_consistent_failed_check_names():
    driver = fixture("""
import sys,json
feedback=json.load(sys.stdin)['feedback']
assert feedback['failed_tests']==['postgres'] and feedback['postgres'] is False
print('{"changes":{"app/a.py":"fix"}}')
""")
    feedback = dict.fromkeys(CHECKS, True) | {"postgres": False, "failed_tests": ["postgres"]}
    assert driver.propose_retry("plan", BEFORE, [], feedback) == {"app/a.py": b"fix"}
    for bad in ({"log": "raw output"}, {"failed_tests": ["secret"]}, {"postgres": 0}):
        with pytest.raises(ModelError):
            driver.propose_retry("plan", BEFORE, [], feedback | bad)


@pytest.mark.parametrize(
    "raw",
    [
        '{"changes":{"private":"overwrite"}}',
        '{"changes":{"app/../a.py":null}}',
        '{"changes":{"app/a.py":1}}',
        '{"changes":{"app/a.py":null,"app/a.py":"x"}}',
        '{"changes":{},"changes":{"app/a.py":"x"}}',
        '{"changes":{"app/a.py":"x"},"extra":true}',
        '{"changes":{"app/a.py":"x"}} {}',
        "[]",
        '{"changes":{}}',
    ],
)
def test_invalid_or_out_of_scope_response(raw):
    with pytest.raises(ModelError):
        fixture(f"print({raw!r})").propose("plan", BEFORE, [])


def test_fail_closed_on_process_errors_timeout_and_size():
    plan = "private plan"
    for program in (
        "import sys; print('private stderr',file=sys.stderr);sys.exit(1)",
        "print('private output')",
        f"print(' ' * {LIMIT} + '{{\"changes\":{{\"app/a.py\":null}}}}')",
    ):
        with pytest.raises(ModelError) as caught:
            fixture(program).propose(plan, BEFORE, [])
        assert "private" not in "".join(traceback.format_exception(caught.value))
        assert caught.value.__context__ is None
    started = time.monotonic()
    with pytest.raises(ModelError):
        fixture("import time; time.sleep(20)", timeout=0.1).propose("plan", BEFORE, [])
    assert time.monotonic() - started < 5


def test_reject_configuration_and_unauthorized_steering():
    with pytest.raises(ModelError):
        Model(("relative",), allowed_paths=PATHS, in_scope=bool)
    for path in (".env", "../app/a.py", ".github/workflows/x", ".git/config"):
        with pytest.raises(ValueError):
            fixture("", allowed_paths={path})
    driver = fixture("""print('{"changes":{"app/a.py":null}}')""")
    with pytest.raises(ModelError):
        driver.propose("plan", BEFORE, ["outside"])
    with pytest.raises(ModelError):
        driver.propose("plan", {"app/a.py": b"x" * LIMIT}, [])
