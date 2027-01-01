import errno
import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from scripts import restart
from server import workload


@pytest.mark.parametrize(("strategy", "passed"), [("baseline", 3), ("quick", 6), ("robust", 8)])
def test_exported_artifact_reproduces_every_observation(tmp_path, strategy, passed):
    result = workload.execute(strategy)
    artifact = tmp_path / "duration.py"
    artifact.write_bytes(result["source"].encode())
    assert hashlib.sha256(artifact.read_bytes()).hexdigest() == result["sha256"]
    # Only fixture-generated code is executed here. The service never imports
    # user-provided artifacts or relies on prior claims about passing tests.
    parse = runpy.run_path(str(artifact))["duration_ms"]
    assert result["passed"] == passed
    assert result["total"] == len(result["tests"]) == 8
    assert bool(result["diff"]) == (strategy != "baseline")
    for case in result["tests"]:
        if case["actual"] == "ValueError":
            with pytest.raises(ValueError):
                parse(case["input"])
        else:
            assert parse(case["input"]) == case["actual"]
        assert case["passed"] == (case["actual"] == case["expected"])
    if strategy == "robust":
        assert parse("0s") == 0
        assert parse("2h12ms") == 7_200_012
        for malformed in ("", "1s!", "-3ms", "1.2s", "1s 2ms"):
            with pytest.raises(ValueError):
                parse(malformed)


def test_replay_branching_and_fresh_boot():
    original = workload.execute("baseline")
    quick = workload.execute("quick", original)
    robust = workload.execute("robust", original)
    assert original["progress"] == 1
    assert quick["progress"] == robust["progress"] == 2
    assert original["marker"] == quick["marker"] == robust["marker"]
    assert len({item["sha256"] for item in (original, quick, robust)}) == 3
    assert workload.execute("robust", robust) == robust
    assert workload.execute("quick", {**quick, "passed": 99, "source": "wrong"}) == quick
    assert workload.execute("baseline")["marker"] != original["marker"]
    with pytest.raises(ValueError, match="unknown strategy"):
        workload.execute("import os")


def test_partial_write_never_publishes_a_broken_artifact(tmp_path, monkeypatch):
    artifact = tmp_path / "duration.py"
    temporary = artifact.with_suffix(".tmp")
    write = Path.write_bytes

    def no_space(path, data):
        write(path, data[:10])
        raise OSError(errno.ENOSPC, "no space")

    with monkeypatch.context() as fault:
        fault.setattr(Path, "write_bytes", no_space)
        with pytest.raises(OSError, match="no space"):
            workload._boot(artifact)
    assert not artifact.exists() and not temporary.exists()

    temporary.write_bytes(b"abandoned after crash")
    start = workload._boot(artifact)
    assert artifact.read_text() == start["source"] and not temporary.exists()
    with monkeypatch.context() as fault:
        fault.setattr(Path, "write_bytes", no_space)
        assert workload._apply(artifact, start, "quick") == {"error": "artifact I/O failed"}
    assert not temporary.exists() and artifact.read_text() == start["source"]
    assert workload._apply(artifact, start, "quick") == workload.execute("quick", start)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a mode 000 file")
def test_permission_failures_leave_resident_and_revision_intact():
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        script = Path(directory) / "workload.py"
        shutil.copyfile(workload.__file__, script)
        command = [sys.executable, "-I", "-B", str(script)]
        artifact = script.parent / ".relay" / "duration.py"

        def refused(action):
            reply = subprocess.run([*command, action], capture_output=True, timeout=10)
            assert reply.returncode == workload.INVALID_ARTIFACT
            assert b"artifact I/O failed" in reply.stderr

        with subprocess.Popen([*command, "serve"]) as resident:
            try:
                original = subprocess.check_output([*command, "status"], timeout=10)
                artifact.chmod(0)
                refused("status")
                refused("quick")
                artifact.chmod(0o600)
                artifact.parent.chmod(0o500)
                refused("quick")
                assert resident.poll() is None
                assert subprocess.check_output([*command, "status"], timeout=10) == original
                assert artifact.read_text() == json.loads(original)["source"]
            finally:
                resident.terminate()
                artifact.parent.chmod(0o700)


def test_resident_via_standalone_cli():
    # AF_UNIX limits path lengths on macOS and Linux.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        script = Path(directory) / "workload.py"
        shutil.copyfile(workload.__file__, script)
        command = [sys.executable, "-I", "-B", str(script)]
        artifact = script.parent / ".relay" / "duration.py"

        def invoke(action):
            return json.loads(subprocess.check_output([*command, action], timeout=10))

        with subprocess.Popen([*command, "serve"]) as resident:
            try:
                start = invoke("status")
                assert start["strategy"] == "baseline"
                assert start["marker"] not in artifact.read_text()
                conflict = subprocess.run([*command, "serve"], capture_output=True, timeout=10)
                assert conflict.returncode != 0 and b"already running" in conflict.stderr
                assert invoke("status") == start
                current = start
                for strategy in ("quick", "robust", "baseline"):
                    current = workload.execute(strategy, current)
                    assert invoke(strategy) == invoke(strategy) == invoke("status") == current
                    assert hashlib.sha256(artifact.read_bytes()).hexdigest() == current["sha256"]
                artifact.write_text("unexpected content")
                result = subprocess.run([*command, "status"], capture_output=True, timeout=10)
                assert result.returncode == workload.INVALID_ARTIFACT and b"diverged" in result.stderr
                assert resident.poll() is None
            finally:
                resident.terminate()
        refuse = subprocess.run([*command, "serve"], capture_output=True, timeout=10)
        assert refuse.returncode != 0 and b"unrecognized artifact" in refuse.stderr


def test_disk_only_restart():
    result = restart.sample()
    assert all(result["checks"].values())
    steps = result["steps"]
    assert steps["restart"]["strategy"] == steps["regenerate"]["strategy"] == "quick"
    assert steps["restart"]["marker"] == steps["regenerate"]["marker"]
    assert steps["regenerate"]["progress"] == 3
