"""The operator's read-back command can settle only the original CI reservation."""

from unittest.mock import patch
from uuid import uuid4

import pytest
from test_publish import Run

from server import publish, receiver
from server.actions import Denied

pytest_plugins = ("test_publish",)


def ledger(run):
    state = run.read()
    return state["budget"], state["reservations"], state["receipts"], receiver.audit(run.folder)


def unresolved(run):
    pending = run.step("publish", "pending", simulate="lost_ack")
    # SQLite accepted the payload, but the first automatic lookup is unavailable.
    with patch.object(receiver, "request", side_effect=TimeoutError) as lookup:
        original = run.reconcile(pending, "review")
        lookup.assert_called_once_with(run.folder, "GET", "/effects/" + publish.effect_id(run.rid))
    assert run.read()["budget"] == dict(limit=2, spent=0, held=1)
    return original


def test_wrong_binding_and_cross_run_lookup_never_reach_transport(run):
    cp = run.step("checkpoint")["result"]["checkpoint_id"]
    sibling = run.step("fork", name="same-bytes", checkpoint_id=cp)["result"]["branch_id"]
    original = unresolved(run)
    other = Run(run.client, run.folder, run.db)
    before = ledger(run), ledger(other)
    with patch.object(receiver, "request") as transport:
        run.step("reconcile_ci", "denied", publication_id=original["id"], branch_id=sibling)
        run.step("reconcile_ci", "denied", publication_id=original["id"], generation=2)
        # Supply the correct original branch and generation under a different run URL.
        other.step("reconcile_ci", "denied", publication_id=original["id"], branch_id=run.main)
        transport.assert_not_called()
    assert (ledger(run), ledger(other)) == before


def test_unknown_nonpublication_and_completed_intents_fail_closed(run):
    report = run.step("effect", "review", effect_key="other", simulate="unknown")
    completed = run.step("publish")
    before = ledger(run)
    with patch.object(receiver, "request") as transport:
        for oid in ("op_" + uuid4().hex, run.approval, report["id"], completed["id"]):
            run.step("reconcile_ci", "denied", publication_id=oid)
        transport.assert_not_called()
    assert ledger(run) == before


def test_active_sent_intent_cannot_be_reconciled_by_operator(run):
    active = run.step("publish", "pending", simulate="lost_ack")
    lookup = run.queue("reconcile_ci", publication_id=active["id"])
    before = ledger(run)
    # The worker normally serializes these commands. Exercise the service gate
    # directly while the original is still pending, with its real sent marker.
    with run.db.connect() as db, patch.object(receiver, "request") as transport:
        with pytest.raises(Denied):
            publish.perform(db, lookup, run.folder)
        transport.assert_not_called()
    assert ledger(run) == before


@pytest.mark.parametrize("fault", ["malformed", "other_operation", "wrong_revision", "refusal"])
def test_contradictory_get_cannot_release_or_spend(run, monkeypatch, fault):
    original = unresolved(run)
    before = ledger(run)
    [accepted] = receiver.audit(run.folder)
    assert accepted["payload"] == publish.payload(original)
    send = receiver.request
    calls = []

    def corrupt(folder, method, path, body=None):
        calls.append((method, path, body))
        code, receipt = send(folder, method, path, body)
        assert code == 200 and receipt == accepted
        if fault == "malformed":
            return code, [receipt]
        if fault == "other_operation":
            receipt["payload"]["operation_id"] = run.approval
        elif fault == "wrong_revision":
            receipt["revision"] = "0" * 64
        else:
            return 409, {}
        return code, receipt

    monkeypatch.setattr(receiver, "request", corrupt)
    run.step("reconcile_ci", "review", publication_id=original["id"])
    assert calls == [("GET", "/effects/" + publish.effect_id(run.rid), None)]
    assert run.operation(original["id"]) == original
    assert ledger(run) == before


def test_conflicting_receipt_id_cannot_replace_a_prior_import(run):
    original = unresolved(run)
    run.step("reconcile_ci", publication_id=original["id"])
    before = ledger(run)
    [accepted] = receiver.audit(run.folder)
    conflict = dict(accepted, receipt_id="ci_" + uuid4().hex)
    with patch.object(receiver, "request", return_value=(200, conflict)) as transport:
        run.step("reconcile_ci", "review", publication_id=original["id"])
        transport.assert_called_once_with(run.folder, "GET", "/effects/" + publish.effect_id(run.rid))
    assert before[0] == dict(limit=2, spent=1, held=0)
    assert ledger(run) == before
