"""Replay local assessments through independent per-attempt checkpoints."""

import json

import pytest

from server import line_runtime, order_runtime

MS = {
    "examples": [
        {"input": "2 fortnights", "expected": 2419200000},
        {"input": "-0.5fn", "expected": -604800000},
        {"input": "2ftn", "expected": 2419200000},
    ],
    "repair": True,
    "pool_id": "linux",
    "pool_generation": 1,
}
ORDERS = {"blueprint": "orders", "scope": "matching", "examples": [], "repair": False}


class Checkpoints:
    """A fresh callback per worker. Concurrent A1/B1 attempts use different files."""

    def __init__(self, folder, interrupt=None):
        self.folder = folder
        self.interrupt = interrupt
        self.reserved = []
        self.executed = []

    def __call__(self, branch, number):
        self.reserved.append(branch + str(number))

    def activity(self, step, inputs, perform):
        assert step in self.reserved
        path = self.folder / step
        if path.exists():
            record = json.loads(path.read_text())
            if record["inputs"] != inputs:
                raise ValueError("inputs changed")
            return record["output"]
        if step == self.interrupt:
            raise InterruptedError(step)
        self.executed.append(step)
        output = perform()
        path.write_text(json.dumps({"inputs": inputs, "output": output}))
        return output


@pytest.mark.parametrize(
    "runtime,version,interrupt,remaining",
    [
        (line_runtime, MS, "B1", ["B1", "B2"]),
        (line_runtime, MS, "B2", ["B2"]),
        (order_runtime, ORDERS, "B1", ["B1"]),
    ],
)
def test_restart_only_runs_unfinished_assessments(tmp_path, runtime, version, interrupt, remaining):
    first = Checkpoints(tmp_path, interrupt)
    with pytest.raises(InterruptedError, match=interrupt):
        runtime.execute(version, first)
    steps = ["A1", "B1", "B2"] if version["repair"] else ["A1", "B1"]
    assert sorted(first.executed) == steps[: steps.index(interrupt)]
    second = Checkpoints(tmp_path)
    report = runtime.execute(version, second)
    assert second.reserved == steps
    assert second.executed == remaining
    runtime.validate_report(version, report)

    third = Checkpoints(tmp_path)
    repeated = runtime.execute(version, third)
    assert not third.executed
    assert repeated["branches"] == report["branches"]
    assert repeated["proof"]["marker"] != report["proof"]["marker"]
    runtime.validate_report(version, repeated)

    changed = {"pool_generation": 2} if version["repair"] else {"scope": "page"}
    with pytest.raises(ValueError, match="inputs changed"):
        runtime.execute(version | changed, Checkpoints(tmp_path))


def test_cached_attempt_must_match_current_candidate(tmp_path):
    pins = order_runtime.pins()
    record = {
        "inputs": {"scope": "matching", "pins": pins, "source_sha256": pins["page_only.py"]},
        "output": {"sha256": "0" * 64, "passed": True},
    }
    (tmp_path / "A1").write_text(json.dumps(record))
    with pytest.raises(ValueError, match="current candidate"):
        order_runtime.execute(ORDERS, Checkpoints(tmp_path))
