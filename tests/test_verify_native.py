"""Tamper with copies only. Even coordinated edits to both snapshots must fail."""

import pytest

from scripts.verify_native import DEFAULT, Mismatch, load, verify


def test_native_record():
    verify(*load(DEFAULT))


def test_changed_run_after_restart():
    trial, run, after = load(DEFAULT)
    after["budget"]["held"] = 0
    with pytest.raises(Mismatch, match="restart"):
        verify(trial, run, after)


@pytest.mark.parametrize(
    "path,value",
    [
        ("trial.provider", "emulator"),
        ("trial.run_id", "other"),
        ("trial.checks.14.passed", False),
        ("trial.steps.0.operation_id", "other"),
        ("run.operations.1.run_id", "other"),
        ("run.checkpoints.1.state.progress", 1),
        ("trial.checkpoints.0.point_id", "other"),
        ("trial.steps.10.state.sha256", "changed"),  # Sibling after first edit
        ("trial.steps.13.state.marker", "changed"),  # Sibling after second edit
        ("trial.steps.24.state.progress", 1),  # Sibling after restore
        ("trial.steps.28.state.marker", "changed"),  # Parent at the end
        ("run.operations.16.result.worker_id", "still-placed"),
        ("run.operations.19.result.machine_id", "changed"),
        ("run.operations.19.result.state.marker", "reset"),
        ("run.operations.22.result.allowed", True),
        ("run.operations.26.result.machine_id", "reused"),
        ("run.operations.15.result.reused", False),
        ("trial.steps.25.status", "succeeded"),
        ("trial.steps.30.budget.held", 0),
        ("run.selected.source", "different bytes"),
        ("trial.download_sha256", "unverified"),
        ("run.resources.0.destroyed", False),
    ],
)
def test_inconsistent_evidence(path, value):
    trial, run, _ = load(DEFAULT)
    target = {"trial": trial, "run": run}
    *keys, field = path.split(".")
    for key in keys:
        target = target[int(key)] if isinstance(target, list) else target[key]
    target[field] = value
    with pytest.raises(Mismatch):
        verify(trial, run, run)
