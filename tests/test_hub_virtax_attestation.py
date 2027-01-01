import hashlib

import pytest

from scripts import hub_virtax as cli
from scripts import hub_virtax_guest as guest
from server.hub.identity import Problem
from server.hub.virtax import Runtime
from server.provider import Pending, ReviewRequired


def test_identity_evidence_does_not_require_healthy_orders(monkeypatch):
    memory = b"X" * 32
    marks = {k: hashlib.sha256(k.encode()).hexdigest() for k in guest.ROOTS}
    observations = []

    def hardware(*, data_only=False):
        observations.append(data_only)
        if not data_only:
            raise ValueError("Unhealthy web container")

    def pg(command):
        assert command == "SHOW synchronous_standby_names"
        return "relaywal"

    def console(client, machine, key, arg):
        assert client == "sdk" and machine == "copy" and key == "attest"
        return guest.handle(memory, key, arg)

    monkeypatch.setattr(guest, "hardware", hardware)
    monkeypatch.setattr(guest, "sql", pg)
    monkeypatch.setattr(guest, "markers", lambda: marks)
    monkeypatch.setattr(cli, "console", console)
    runtime = Runtime(None, state={}, guard=None, journal=None, guest=cli.runtime_guest("sdk"))
    for nonce in ("a" * 64, "b" * 64):
        row = runtime._observe_guest("copy", nonce)
        assert row == dict(
            memory=hashlib.sha256(memory + bytes.fromhex(nonce)).hexdigest(), markers=marks, sync=True
        )
    with pytest.raises(ValueError, match="Unhealthy"):
        guest.handle(memory, "health", "")
    with pytest.raises(ValueError, match="Unhealthy"):
        guest.handle(memory, "read", "a" * 64)
    marks["redis"] = marks["boot"]
    with pytest.raises(Problem):
        runtime._observe_guest("copy", "c" * 64)
    assert observations == [True, True, False, False, True]


def test_runtime_adapter_rejects_writes_and_never_falls_back(monkeypatch):
    keys = []

    def console(client, machine, key, arg):
        keys.append(key)
        raise Pending("No such action on this legacy image")

    monkeypatch.setattr(cli, "console", console)
    observe = cli.runtime_guest("client")
    for key, arg in (
        ("read", "bad"),
        ("write", "a"),
        ("advance", ""),
        ("detach", "unexpected"),
        ("seed", ""),
    ):
        with pytest.raises(ReviewRequired):
            observe("copy", key, arg)
    with pytest.raises(Pending):
        observe("copy", "read", "a" * 64)
    assert keys == ["attest"]
