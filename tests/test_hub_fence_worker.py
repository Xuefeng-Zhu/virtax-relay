"""The lab bridge must not dispatch stale, foreign or unapproved actions."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import hub_fence_peer, hub_fence_worker
from server.hub_host import HostIntent
from server.hub_recovery import RecoveryError


@pytest.fixture
def peer(monkeypatch):
    trial = Mock()
    trial.name = "local"
    trial.call.return_value = dict(trial="local", value=True)
    monkeypatch.setattr(hub_fence_worker, "image", lambda *_: "pinned")
    return hub_fence_worker.Peer(
        SimpleNamespace(trial=trial, hub=SimpleNamespace(pid="p", eid="e"), rid="r", image="pinned"),
        {"trial": "proof"},
    )


@pytest.mark.parametrize("change", ["revision", "host", "image", "project", "environment", "stale"])
def test_only_approved_writer_and_pinned_revision_can_activate(peer, change):
    if change == "image":
        peer.image = "other"
    op = HostIntent(
        "id",
        "x" if change == "project" else "p",
        "y" if change == "environment" else "e",
        2 if change == "stale" else 1,
        "actor",
        "test",
    )
    with pytest.raises(RecoveryError):
        peer.activate(op, "a" if change == "host" else "b", "other" if change == "revision" else "r")
    peer.trial.call.assert_not_called()


def test_current_host_needs_unanimous_fences_and_scoped_replies(peer):
    def call(_, __, body):
        value = None
        if body["action"] == "witness":
            value = dict(channel=body["channel"], old_host="a", target="b", generation=1, blocked=True)
            if body["channel"] == "external":
                value["target"] = "other"
        return dict(trial="local", value=value)

    peer.trial.call.side_effect = call
    with pytest.raises(RecoveryError, match="predecessor"):
        peer.current_host()
    peer.trial.call.side_effect = None
    peer.trial.call.return_value = dict(trial="foreign", value=[2, "b"])
    with pytest.raises(RecoveryError, match="Cross-trial"):
        peer.writer()


def test_control_verifies_proof_at_the_destination(monkeypatch, tmp_path):
    backend = Mock(scope=("local", "production"))
    monkeypatch.setenv("PROTECTION", "live")
    monkeypatch.setattr(hub_fence_peer, "ROOT", tmp_path)
    proof = dict(stale=True)
    verify = Mock(side_effect=RecoveryError("stale data"))
    monkeypatch.setattr(hub_fence_peer, "verify_current", verify)
    body = dict(action="activate", trial="local", proof=proof)
    with pytest.raises(RecoveryError, match="Unbound"):
        hub_fence_peer.hub_command(backend, body)
    (tmp_path / "promoted").touch()
    with pytest.raises(RecoveryError, match="Unbound"):
        hub_fence_peer.hub_command(backend, dict(body, trial="other"))
    with pytest.raises(RecoveryError, match="stale data"):
        hub_fence_peer.hub_command(backend, body)
    verify.assert_called_once_with(backend.channels, proof)
    backend.activate.assert_not_called()
