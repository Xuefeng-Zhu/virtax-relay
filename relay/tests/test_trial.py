"""Safety properties of the HTTP evidence collector."""

import json
import sys
from unittest.mock import patch

import pytest

from scripts.evidence import Experiment, main


def test_partial_trial_preserves_recovery_handles(tmp_path):
    output = tmp_path / "evidence.json"
    test = Experiment(0, "virtax", output)
    op = {"id": "o", "run_id": "r", "kind": "start"}
    run = {
        "provider": "virtax",
        "id": "r",
        "receipts": [],
        "resources": [],
        "reservations": [],
        "operations": [{**op, "status": "pending", "attempts": 1, "allocation": {"disk_id": "d"}}],
    }
    with patch.object(test, "request", side_effect=[op, run, KeyboardInterrupt]) as req:
        with pytest.raises(KeyboardInterrupt):
            test.operate("start")
    report = json.loads(output.read_text())
    assert not report["passed"] and report["run_id"] == "r"
    (step,) = report["steps"]
    assert step["idempotency_key"] == req.call_args_list[0].args[2]
    assert step["operation_id"] == "o" and step["allocation"] == {"disk_id": "d"}


def test_fresh_output_required_before_start(tmp_path, monkeypatch):
    prior = tmp_path / "prior.json"
    prior.write_text("existing")
    monkeypatch.setattr(sys, "argv", ["evidence.py", "--native", "--output", str(prior)])
    with patch.object(Experiment, "request") as req:
        assert main() == 1
        req.assert_not_called()
    assert prior.read_text() == "existing"


def test_cleanup_refuses_an_interleaved_operation():
    trial = Experiment(0, "virtax")
    trial.report["run_id"] = "r"
    run = {"id": "r", "provider": "virtax", "operations": [{"id": "unexpected"}]}
    with patch.object(trial, "request", return_value=run) as req:
        with pytest.raises(RuntimeError, match="outside"):
            trial.cleanup()
        req.assert_called_once_with("/api/runs/r")
