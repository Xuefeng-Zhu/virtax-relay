import hashlib
import json
import runpy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from server import workload

SOLUTION = "min(1000, 125 * ((minutes + 14) // 30))"


def test_fee_artifact_and_exhaustive_verification(tmp_path):
    start = workload.execute(workload.INITIAL_FEE)
    assert start["strategy"] == "fee:0" and start["passed"] == 2 and not start["diff"]
    # This candidate fits every displayed example and misses exactly one other input.
    overfit = workload.execute("fee:0 if minutes == 877 else " + SOLUTION, start)
    assert overfit["passed"] == 8 < overfit["total"] == 9
    assert all(case["passed"] for case in overfit["tests"][:-1])
    assert "1 failed. First at 877 min expected 1000, got 0" in overfit["tests"][-1]["actual"]

    candidate = workload.execute("fee:" + SOLUTION, start)
    assert candidate["strategy"] == "fee:" + SOLUTION
    assert candidate["progress"] == overfit["progress"] == 2
    assert candidate["marker"] == start["marker"] == overfit["marker"]
    assert candidate == workload.execute(candidate["strategy"], candidate)
    assert candidate["passed"] == candidate["total"] == 9
    assert candidate["tests"][-1]["actual"] == 1441
    assert "+++ b/fee.py" in candidate["diff"]
    assert candidate["source"] == f"def fee(minutes: int) -> int:\n    return {SOLUTION}\n"
    artifact = tmp_path / "fee.py"
    artifact.write_bytes(candidate["source"].encode())
    assert hashlib.sha256(artifact.read_bytes()).hexdigest() == candidate["sha256"]
    # Only the exact, trusted test fixture above runs as Python in this test.
    exported = runpy.run_path(str(artifact))["fee"]
    for minutes in range(1441):
        blocks, extra = divmod(max(0, minutes - 15), 30)
        assert exported(minutes) == min(1000, 125 * (blocks + bool(extra)))
    for row in candidate["tests"][:-1]:
        assert exported(int(row["input"])) == row["expected"] == row["actual"]


def test_python_semantics_and_arithmetic_errors():
    expression = "0 if minutes <= 15 else min(1000, max(0, -((15-minutes) // 30)) * 125)"
    workload.validate_fee(expression)
    assert workload.execute("fee:" + expression)["passed"] == 9
    branch = workload.execute("fee:0 if minutes == 0 else +125 % minutes")
    assert [case["actual"] for case in branch["tests"][:3]] == [0, 5, 13]
    for expr, reason in [
        ("1 // minutes", "ZeroDivisionError"),
        ("1000000 * 1000000 - 1000000 * 1000000", "OverflowError"),
    ]:
        result = workload.execute("fee:" + expr)
        assert result["passed"] < result["total"]
        assert reason in result["tests"][-1]["actual"]


@pytest.mark.parametrize(
    "expression",
    [
        None,
        "",
        " minutes",
        "minutes\nreturn 0",
        "mіnutes",  # Cyrillic і
        "minutes; import os",
        "0 if minutes >= 0 else open(1)",
        "minutes.__class__",
        "__import__('os')",
        "lambda x: x",
        "min(minutes for minutes in minutes)",
        "min(1)",
        "max(1,2,3,4,5)",
        "min(1,2,key=minutes)",
        "max(*(1,2))",
        "0 if 1 < minutes < 10 else 1",
        "minutes < 0",
        "minutes**3",
        "minutes / 30",
        "minutes << 10",
        "0xff",
        "1000001",
        "9" * 161,
        "-" * 12 + "1",
        "+".join(["(1+1+1+1+1+1)"] * 6),
    ],
)
def test_invalid_expressions_are_rejected(expression):
    with pytest.raises(ValueError):
        workload.validate_fee(expression)
    if isinstance(expression, str):
        with pytest.raises(ValueError):
            workload.execute("fee:" + expression)


def test_fee_standalone_resident_and_cold_boot():
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        script = Path(directory) / "workload.py"
        shutil.copyfile(workload.__file__, script)
        command = [sys.executable, "-I", "-B", str(script)]
        serve = [*command, "serve", "--task", "fee"]
        artifact = script.parent / ".relay" / "fee.py"

        def invoke(action):
            return json.loads(subprocess.check_output([*command, action], timeout=10))

        with subprocess.Popen(serve) as resident:
            try:
                start = invoke("status")
                assert start["strategy"] == workload.INITIAL_FEE
                strategy = "fee:" + SOLUTION
                fixed = invoke(strategy)
                assert fixed == invoke(strategy) == workload.execute(strategy, start)
                for invalid in ("baseline", "fee:open(1)", "fee:0\nstatus", "fee:" + "1" * 161):
                    result = subprocess.run([*command, invalid], capture_output=True, timeout=10)
                    assert result.returncode == workload.INVALID_ARTIFACT
                assert invoke("status") == fixed
                assert list(artifact.parent.glob("*.py")) == [artifact]
                assert artifact.read_text() == fixed["source"]
            finally:
                resident.terminate()
        with subprocess.Popen(serve) as restarted:
            try:
                cold = invoke("status")
                assert cold["marker"] != fixed["marker"]
                assert cold == {**fixed, "marker": cold["marker"], "progress": 1}
                artifact.write_text(fixed["source"] + "print(1)\n")
                result = subprocess.run([*command, "status"], capture_output=True, timeout=10)
                assert result.returncode == workload.INVALID_ARTIFACT and b"diverged" in result.stderr
            finally:
                restarted.terminate()
        result = subprocess.run(serve, timeout=10, capture_output=True)
        assert result.returncode and b"unrecognized artifact" in result.stderr
