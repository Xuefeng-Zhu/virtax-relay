"""Replay recorded evidence offline and exercise the isolated fleet entry point."""

import json
import subprocess
import sys

import pytest

from scripts import verify_fleet as fleet


@pytest.fixture
def report():
    return json.loads(fleet.DEFAULT.read_bytes())


def test_offline_entry_point(report):
    summary = json.loads(subprocess.check_output([sys.executable, "-I", "-S", "-B", fleet.__file__]))
    assert summary == fleet.verify(report)
    assert [b["peak_busy_slots"] for b in summary["batches"]] == [1, 2]


def test_fresh_local_batches(monkeypatch):
    from scripts.fleet_trial import run

    monkeypatch.setenv("RELAY_OPERATORS_FILE", "/nonexistent/ignored")
    monkeypatch.setenv("RELAY_DATABASE_URL", "unused")
    summaries = fleet.verify(run())["batches"]
    for slots, batch in enumerate(summaries, 1):
        assert 1 <= batch["peak_busy_slots"] <= slots
        assert batch["jobs"] == 4
        assert batch["fixture_checks"] == 34
        assert batch["resources_released"] == 24


def test_no_assumption_that_two_slots_finish_first(report):
    one, two = report["batches"]
    slower = max(one["review_ms"], two["review_ms"]) + 100
    two["review_ms"] = two["samples"][-1]["ms"] = slower
    two["cancelled_ms"] += slower
    assert fleet.verify(report)["two_minus_one_ms"] > 0


@pytest.mark.parametrize(
    "path,value",
    [
        ("provider", "virtax"),
        ("model", "recorded"),
        ("batches.0.initial_capacity.tenant_slots", 1),
        ("batches.1.requests.0.input.task", "fee"),
        ("batches.1.requests.2.input.deadline_seconds", 600),
        ("batches.0.requests.3.ack_ms", 0),
        ("batches.1.samples.0.capacity.used", 3),
        ("batches.1.samples.0.jobs", {}),
        ("batches.0.review_ms", 0),
        ("batches.0.cancelled_ms", float("nan")),
        ("batches.0.jobs.0.operations.2.params.branch_id", "other"),
        ("batches.1.jobs.1.operations.7.params.expression", "0"),
        ("batches.1.jobs.1.checkpoints.2.simulated", False),
        ("batches.1.jobs.2.branches.2.state.tests.0.passed", False),
        ("batches.0.jobs.3.branches.2.state.source", "return 0"),
        ("batches.1.jobs.3.branches.2.state.sha256", "0" * 64),
        ("batches.0.jobs.0.events.2.kind", "dispatch"),
        ("batches.0.jobs.1.events.3.detail", "start · succeeded"),
        ("batches.0.jobs.0.events.1.detail", "Slot 2 · start"),
        ("batches.0.jobs.1.cleanup.job.status", "cleaning"),
        ("batches.0.jobs.1.cleanup.budget.held", 1),
        ("batches.1.jobs.1.cleanup.resources.2.destroyed", False),
        ("batches.1.receiver_acceptances", 1),
        ("batches.1.remaining_emulator_objects", 1),
        ("batches.0.temporary_stores_removed", False),
    ],
)
def test_altered_evidence(report, path, value):
    *prefix, key = path.split(".")
    current = report
    for part in prefix:
        current = current[int(part) if part.isdecimal() else part]
    current[key] = value
    with pytest.raises(ValueError):
        fleet.verify(report)


def test_shared_run_identity_across_batches_rejected_even_if_all_references_match(report):
    one, two = report["batches"]
    old, reused = two["jobs"][0]["id"], one["jobs"][0]["id"]
    report["batches"][1] = json.loads(json.dumps(two).replace(old, reused))
    with pytest.raises(ValueError, match="reused"):
        fleet.verify(report)


def test_overlapping_same_slot_rejected_even_if_dispatch_and_release_match(report):
    for job in report["batches"][1]["jobs"]:
        for event in job["events"]:
            event["detail"] = event["detail"].replace("Slot 2", "Slot 1")
    with pytest.raises(ValueError, match="Overlapping"):
        fleet.verify(report)
