"""Offline only. Mutations apply to fresh in-memory copies of the published log."""

import json
import subprocess
import sys

import pytest

from scripts import verify_races as races


@pytest.fixture
def report():
    return json.loads(races.DEFAULT.read_bytes())


def test_isolated_cli_on_recorded_races():
    result = json.loads(subprocess.check_output([sys.executable, "-I", "-S", "-B", races.__file__]))
    assert result == dict(consistent=True, cases=4, posts=5, accepted=2, spent=2, held=2)


def test_checks_event_order_without_pinning_delays_or_generated_id_sort_order(report):
    for case in report["cases"].values():
        for i, event in enumerate(case["events"]):
            event["ns"] = i
    report["cases"]["head"]["final"]["reservations"].reverse()
    assert races.verify(report)["consistent"]


@pytest.mark.parametrize(
    "path,value",
    [
        ("temporary_stores_removed", False),
        ("cases.head.events.2.revision", "0" * 64),
        ("cases.head.events.3.status", 201),
        ("cases.head.refused.budget.held", 1),
        ("cases.head.refused.reservations.0.status", "spent"),
        ("cases.head.operations.2.params.base_revision", races.BASE),
        ("cases.head.operations.3.result.lookup", True),
        ("cases.head.final.head", races.BASE),
        ("cases.head.final.receipts.0.version", True),
        ("cases.late.events.0.policy_version", 2),
        ("cases.late.events.1.payload.operation_id", "other"),
        ("cases.late.events.3.path", "/effects/other"),
        ("cases.late.events.5.status", 200),
        ("cases.late.events.6.attempts", 1),
        ("cases.late.events.8.ns", 0),
        ("cases.late.replayed_id", "other"),
        ("cases.late.timeout.budget.spent", 1),
        ("cases.late.review.accepted", []),
        ("cases.late.before_lookup.generation", 1),
        ("cases.late.before_lookup.policy.allowed", True),
        ("cases.late.operations.1.attempts", 3),
        ("cases.late.operations.2.params.approval_id", "other"),
        ("cases.late.operations.3.params.generation", 2),
        ("cases.late.operations.3.params.publication_id", "other"),
        ("cases.late.final.accepted.0.payload.effect_id", "0" * 64),
        ("cases.late.final.receipts.0.created_at", "2026-01-01T00:00:00Z"),
        ("cases.late.final.receipts.0.operation_id", "other"),
        ("cases.revoked.events.2.policy.allowed", True),
        ("cases.revoked.events.5.status", 201),
        ("cases.revoked.review.policy.version", 1),
        ("cases.revoked.final.reservations.0.status", "released"),
        ("cases.fenced.operations.1.status", "succeeded"),
        ("cases.fenced.final.budget.held", 0),
        ("cases.fenced.final.receipts", [{}]),
        ("cases.fenced.events.7.status", 200),
    ],
)
def test_altered_evidence(report, path, value):
    *prefix, key = path.split(".")
    target = report
    for part in prefix:
        target = target[int(part) if part.isdecimal() else part]
    target[key] = value
    with pytest.raises(ValueError):
        races.verify(report)


@pytest.mark.parametrize("name", races.CASES)
def test_duplicate_post_cannot_be_hidden_by_a_single_receipt(report, name):
    events = report["cases"][name]["events"]
    events.insert(2, events[1].copy())
    with pytest.raises(ValueError):
        races.verify(report)


def test_fenced_requires_delivery_after_review_even_with_monotone_times(report):
    events = report["cases"]["fenced"]["events"]
    events[5], events[6] = events[6], events[5]
    events[5]["ns"], events[6]["ns"] = events[6]["ns"], events[5]["ns"]
    with pytest.raises(ValueError):
        races.verify(report)


def test_run_and_approval_ids_must_not_alias_other_cases(report):
    late = report["cases"]["late"]
    other = report["cases"]["head"]["operations"][0]["id"]
    current = late["operations"][0]["id"]
    # Rewrite every matching field, so the case remains internally consistent.
    report["cases"]["late"] = json.loads(json.dumps(late).replace(current, other))
    with pytest.raises(ValueError, match="reused ID"):
        races.verify(report)
