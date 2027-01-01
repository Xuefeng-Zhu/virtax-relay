"""Receiver evidence, resident continuity and independent ledger regression cases."""

import json
import subprocess
import sys

import pytest

from scripts import verify_invoice as verifier

EXPECTED = {
    "lost_ack": dict(stale="denied", accepted=1, receipts=1, spent=1, held=0),
    "unknown": dict(stale="denied", accepted=1, receipts=0, spent=0, held=1),
}


@pytest.fixture
def report():
    return json.loads(verifier.DEFAULT.read_bytes())


def test_recorded_trial_without_installed_packages():
    output = subprocess.check_output([sys.executable, "-I", "-S", "-B", verifier.__file__])
    assert json.loads(output) == EXPECTED


def test_fresh_local_invoice_cases(monkeypatch):
    from scripts.invoice_trial import run

    monkeypatch.setenv("RELAY_OPERATORS_FILE", "/nonexistent/ignored")
    monkeypatch.setenv("RELAY_DATABASE_URL", "unused")
    assert verifier.verify(run()) == EXPECTED


@pytest.mark.parametrize(
    "path,value",
    [
        ("commitment", "0" * 64),
        ("steps.2.operations.0.result.state.witness.seq", 1),
        ("steps.4.operations.0.result.state.witness.pid", 0),
        ("steps.4.operations.0.result.state.witness.context_sha256", "0" * 64),
        ("steps.4.operations.0.result.state.witness.proof", "1" * 64),
        ("steps.4.operations.0.result.state.result.variance", 2500),
        ("steps.4.operations.0.result.budget.spent", 1),
        ("steps.3.live.revision", "f" * 64),
        ("steps.3.live.alive", False),
        ("steps.3.transport.0.reply", 409),
        ("steps.4.events.3.kind", "running"),
        ("steps.5.http", 403),
        ("steps.5.request.artifact_sha256", "0" * 64),
        ("steps.5.operations.0.status", "succeeded"),
        ("steps.5.budget.held", 1),
        ("steps.5.accepted", ["premature"]),
        ("steps.6.operations.0.result.policy_version", 2),
        ("steps.7.operations.0.attempts", 1),
        ("steps.7.transport.0.reply", 201),
        ("steps.7.transport.1.reply", 200),
        ("steps.8.transport.0.method", "POST"),
        ("steps.8.operations.0.params.publication_id", "another"),
        ("steps.9.reservations.0.status", "released"),
        ("steps.9.budget.held", 0),
        ("steps.9.live.alive", True),
        ("exceptions.0.record.document.version", 1),
        ("audit.0.payload.effect_key", "ci/publish"),
        ("audit.0.payload.approval_id", "another"),
        ("audit.0.revision", "0" * 64),
        ("released.0.destroyed", False),
        ("temporary_stores_removed", False),
    ],
)
def test_reject_tampered_unknown_case(report, path, value):
    *keys, final = path.split(".")
    target = report["cases"]["unknown"]
    for key in keys:
        target = target[int(key) if key.isdigit() else key]
    target[final] = value
    with pytest.raises(ValueError):
        verifier.verify(report)


@pytest.mark.parametrize("field", ["audit", "exceptions", "transport", "receipts"])
def test_duplicate_writes_or_receipts(report, field):
    case = report["cases"]["lost_ack"]
    target = (case if field in ("audit", "exceptions") else case["steps"][7])[field]
    target.insert(0, target[0])
    with pytest.raises(ValueError):
        verifier.verify(report)


def test_reject_receipt_without_lookup(report):
    report["cases"]["lost_ack"]["steps"][7]["operations"][0]["result"]["lookup"] = False
    with pytest.raises(ValueError):
        verifier.verify(report)


def test_reject_same_run_under_two_labels(report):
    cases = report["cases"]
    cases["unknown"] = json.loads(
        json.dumps(cases["unknown"]).replace(cases["unknown"]["id"], cases["lost_ack"]["id"])
    )
    with pytest.raises(ValueError, match="reused ID"):
        verifier.verify(report)
