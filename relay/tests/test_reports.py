"""Failure evidence for the disposable local experiments."""

import json
import subprocess
import sys
import time
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock

from scripts import interruption, restart
from server.db import DB


def test_interruption_uses_post_kill_snapshot_on_racing_retry(monkeypatch, capsys):
    original = interruption.controller

    @contextmanager
    def pause_retry(url):
        with original(url) as (child, api), DB(url).connect() as db, db.transaction():
            operate = api.operate

            def before_kill(kind, *args, **kwargs):
                result = operate(kind, *args, **kwargs)
                if kind == "policy":
                    # The worker commits its claim, then waits for this run lock
                    # before it can import the receipt. The last HTTP view is stale.
                    db.execute("SELECT id FROM runs FOR UPDATE")
                    with DB(url).connect() as other:
                        other.execute("UPDATE operations SET next_attempt=now() WHERE kind='effect'")
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            op = other.execute(
                                "SELECT status, attempts FROM operations WHERE kind='effect'"
                            ).fetchone()
                            if op == {"status": "running", "attempts": 2}:
                                return result
                            time.sleep(0.025)
                        raise TimeoutError("Worker did not reach second attempt")
                return result

            api.operate = before_kill
            yield child, api

    monkeypatch.setattr(interruption, "controller", pause_retry)
    assert interruption.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["failure"] == "Revoked before reconciliation"
    assert report["checks"][report["failure"]] is False
    state = report["interrupted"]
    assert state["policy"]["run_id"] == report["run_id"]
    assert state["status"] == "running" and state["attempts"] == 2
    assert state["reservations"][0]["status"] == "sent"
    assert state["deliveries"][0]["receipt_id"] is None and not state["receipt_ids"]


def child_script(monkeypatch, code):
    popen = subprocess.Popen

    def launch(_args, **kwargs):
        return popen([sys.executable, "-c", code], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)


def test_stderr_keeps_draining_after_readiness(monkeypatch):
    child_script(
        monkeypatch,
        """
import sys, time
sys.stderr.write('x' * 250_000)
print('Uvicorn running on http://127.0.0.1:12345 (Press CTRL+C to quit)', file=sys.stderr)
time.sleep(0.15)
sys.stderr.write('x' * 2_000_000)
""",
    )
    with interruption.controller("unused") as (child, api):
        assert api.port == 12345
        assert child.wait(timeout=5) == 0


def test_startup_failure_has_redacted_diagnostic(monkeypatch, capsys):
    monkeypatch.setattr(interruption, "postgres", lambda _: nullcontext("unused"))
    child_script(
        monkeypatch,
        """
import sys
print('password=confidential', file=sys.stderr)
sys.exit('synthetic startup failure')
""",
    )
    assert interruption.main() == 1
    raw = capsys.readouterr().out
    assert "synthetic startup failure" in json.loads(raw)["failure"]
    assert "confidential" not in raw


def test_late_restart_failure_keeps_earlier_samples(monkeypatch, capsys):
    passed = {"checks": {"disk_preserved": True}, "steps": {}}
    monkeypatch.setattr(restart, "sample", Mock(side_effect=[passed, passed, OSError("private")]))
    assert restart.main(["--samples", "4"]) == 1
    raw = capsys.readouterr().out
    report = json.loads(raw)
    assert report["samples"] == [passed, passed, {"error": "OSError"}]
    assert report["failure"] == "Sample 3 failed" and "private" not in raw
