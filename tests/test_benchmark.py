"""Offline archive verification and bounded local measurement."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import benchmark


def test_command_runs_real_restart_and_checks_both_archives(tmp_path):
    path = tmp_path / "measurements.json"
    command = [sys.executable, "-B", benchmark.__file__, "--samples", "1", "--output", path]
    subprocess.run(command, timeout=40, check=True)
    raw = path.read_bytes()
    assert len(raw) <= benchmark.MAX_OUTPUT
    report = json.loads(raw)
    vm = report["recorded_virtax"]
    assert vm["operations"]["start"]["count"] == 1
    assert vm["operations"]["fork"]["count"] == vm["operations"]["restore"]["count"] == 2
    assert all(item["exact_state"] for item in vm["from_point_comparisons"])
    assert vm["resources"]["snapshot_bytes"] is None
    assert len(report["recorded_sources"]) == 5
    resident = report["recorded_resident"]
    assert resident["live"] and resident["tokens"] is None
    assert sum(resident["model_calls"].values()) == resident["model_request_to_result"]["count"]
    assert resident["completion_ms"] <= resident["elapsed_including_cleanup_ms"]
    (sample,) = report["measured_python"]["samples"]
    assert all(sample["checks"].values())
    patch, reboot = sample["steps"]["patch"], sample["steps"]["restart"]
    assert patch["sha256"] == reboot["sha256"] == vm["artifacts"]["quick"]["sha256"]
    assert patch["marker"] != reboot["marker"] and reboot["progress"] == 1
    assert benchmark.main(["--output", str(path)]) != 0
    assert path.read_bytes() == raw


def test_second_runner_refused_before_execution(monkeypatch):
    monkeypatch.setattr(benchmark, "report", lambda *_: pytest.fail("Admission bypassed"))
    with benchmark.admission(10):
        assert benchmark.main([]) != 0


def test_timeout_releases_lock():
    with pytest.raises(TimeoutError), benchmark.admission(1):
        time.sleep(2)
    with benchmark.admission(1):
        pass


def test_bounded_samples_and_wall_time():
    for n in (0, benchmark.MAX_SAMPLES + 1):
        with pytest.raises(SystemExit) as exc:
            benchmark.main(["--samples", str(n)])
        assert exc.value.code == 2
    for n in (0, benchmark.MAX_SECONDS + 1):
        assert benchmark.main(["--seconds", str(n)]) != 0


def test_no_oversize_output(monkeypatch, tmp_path):
    path = tmp_path / "measurements.json"
    monkeypatch.setattr(benchmark, "report", lambda *_: "x" * benchmark.MAX_OUTPUT)
    assert benchmark.main(["--output", str(path)]) != 0
    assert not path.exists()


def test_reject_inconsistent_recorded_timing():
    directory = Path(benchmark.ROOT, "results", "aws")
    trial, run, after = benchmark.verify_native.load(directory)
    for source in (trial["steps"], run["operations"], after["operations"]):
        source[0]["elapsed_ms"] += 50
    with pytest.raises(ValueError, match="Ledger timing"):
        benchmark.native(trial, run, after, {})
