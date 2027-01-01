"""Offline negative controls for the locally observed Intermission trial."""

import json

import pytest

from scripts.verify_intermission import DEFAULT, verify


def test_saved_trial():
    summary = verify(json.loads(DEFAULT.read_bytes()))
    assert summary["verified"] and summary["provider"] == "emulator"
    fifo, restart, resume = summary["cases"]
    assert fifo["completed_checks"] == resume["completed_checks"] == 18 * 256
    assert restart["completed_checks"] - resume["completed_checks"] == 3 * 256
    assert [case["repeated_batches"] for case in summary["cases"]] == [0, 3, 0]


@pytest.mark.parametrize(
    ("arm", "path", "bad"),
    [
        (0, "preemption", True),
        (0, "initial_capacity.slots", 2),
        (0, "requests.2.body.priority", "batch"),
        (0, "snapshots.full.jobs.batch.intermission.completed", 2),
        (1, "jobs.batch.job.status", "completed"),
        (1, "jobs.replacement.run.branches.0.state.progress", 3),
        (1, "requests.4.body.budget", 2),
        (2, "jobs.batch.run.provider", "virtax"),
        (2, "snapshots.urgent_running.jobs.urgent.intermission.peer_id", None),
        (2, "snapshots.continued.batch.branch.generation", 2),
        (2, "snapshots.urgent_running.batch.branch.worker_id", "local-01"),
        (2, "snapshots.urgent_running.batch.provider_objects", []),
        (2, "snapshots.continued.batch.policy.allowed", True),
        (2, "snapshots.continued.jobs.batch.intermission.digest", "e" * 64),
        (2, "jobs.batch.run.resources.0.destroyed", False),
        (2, "receiver_acceptances", 1),
        (2, "remaining_objects", 1),
    ],
)
def test_inconsistent_trace(arm, path, bad):
    report = json.loads(DEFAULT.read_bytes())
    node = report["cases"][arm]
    *fields, end = path.split(".")
    for field in fields:
        node = node[int(field) if field.isdigit() else field]
    assert node[end] != bad
    node[end] = bad
    with pytest.raises(ValueError):
        verify(report)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("marker", "f" * 32),
        ("sha256", "0" * 64),
        ("progress", 1),
        ("source", "wrong file"),
        ("policy_version", 1),
        ("allowed", True),
        ("receipt_count", 1),
        ("budget", {"limit": 1, "spent": 1, "held": 0}),
    ],
)
def test_wake_requires_original_state_and_current_authority(field, bad):
    report = json.loads(DEFAULT.read_bytes())
    ops = report["cases"][2]["jobs"]["batch"]["run"]["operations"]
    wake = next(op["result"] for op in ops if op["kind"] == "wake")
    target = wake if field in wake else wake["state"]
    assert target[field] != bad
    target[field] = bad
    with pytest.raises(ValueError):
        verify(report)


def test_urgent_cannot_reserve_while_batch_still_owns_capacity():
    report = json.loads(DEFAULT.read_bytes())
    events = report["cases"][2]["events"]
    suspended = next(e for e in events if e["kind"] == "intermission_suspended")
    acquired = next(
        e for e in events if e["kind"] == "intermission_reserved" and e["seq"] > suspended["seq"]
    )
    # Preserve event timestamps and sequence. Only the order of the two facts changes.
    for field in ("kind", "detail", "run_id"):
        suspended[field], acquired[field] = acquired[field], suspended[field]
    with pytest.raises(ValueError):
        verify(report)
