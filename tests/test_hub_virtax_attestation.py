import hashlib
import io
import json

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
        ("prepare-base", {}),
    ):
        with pytest.raises(ReviewRequired):
            observe("copy", key, arg)
    with pytest.raises(Pending):
        observe("copy", "read", "a" * 64)
    assert keys == ["attest"]


def test_explicit_disk_failure_cannot_be_reconciled_as_a_lost_reply(monkeypatch):
    def fail(*args):
        raise OSError("failed to flush last directory")

    monkeypatch.setattr(guest, "handle", fail)
    req = {"nonce": "a" * 32, "action": "prepare-base", "arg": {}}
    request = guest.PREFIX + json.dumps(req).encode() + b"\n"
    serial = io.BytesIO(request)
    guest.serve(serial)
    reply = json.loads(serial.getvalue()[len(request) + len(guest.PREFIX) :])
    assert reply == {"nonce": req["nonce"], "data": {"ok": False}}
    monkeypatch.setattr(cli, "console", lambda *_: reply["data"])
    with pytest.raises(ReviewRequired):
        cli.initialize_base_disks("sdk", "vm", {})


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "partial",
        "link",
        "duplicate",
        "extra",
        "orders",
        "queue",
        "ticks",
        "sync",
        "sender",
        "standby",
        "replica",
        "follower",
        "offline",
        "torn",
    ],
)
def test_base_disks_are_exclusive_and_independent_of_order_seeding(tmp_path, monkeypatch, fault):
    roots = {role: tmp_path / role for role in guest.ROOTS}
    for folder in roots.values():
        folder.mkdir()
    monkeypatch.setattr(guest, "ROOTS", roots)
    checks = []
    monkeypatch.setattr(guest, "hardware", lambda *, data_only=False: checks.append(data_only))
    pg = {
        "SHOW synchronous_standby_names": "peer" if fault == "sync" else "",
        "SELECT count(*) FROM pg_stat_replication": "1" if fault == "sender" else "0",
        "SELECT pg_is_in_recovery()": "t" if fault == "standby" else "f",
        "SELECT count(*) FROM orders": "1" if fault == "orders" else "0",
    }
    cache = {
        ("PING",): "" if fault == "offline" else "PONG",
        ("INFO", "replication"): ("role:slave" if fault == "replica" else "role:master")
        + ("\r\nconnected_slaves:1" if fault == "follower" else "\r\nconnected_slaves:0"),
        ("DBSIZE",): "2" if fault == "queue" else "1",
        ("GET", "ticks"): "" if fault == "ticks" else "12",
    }
    monkeypatch.setattr(guest, "sql", pg.__getitem__)
    monkeypatch.setattr(guest, "redis", lambda *args: cache[args])
    marks = {k: hashlib.sha256(k.encode()).hexdigest() for k in roots}
    last = roots["redis"] / "relay-marker"
    if fault == "partial":
        last.write_text("prior")
    if fault == "link":
        last.symlink_to(tmp_path / "missing")
    if fault == "duplicate":
        marks["boot"] = marks["redis"]
    if fault == "extra":
        marks["unknown"] = "b" * 64
    if fault == "torn":
        persist = guest.persist

        def interrupt(path, value, **kwargs):
            if path == last:
                raise OSError("disk full")
            persist(path, value, **kwargs)

        monkeypatch.setattr(guest, "persist", interrupt)
        with pytest.raises(OSError):
            guest.handle(b"ram", "prepare-base", marks)
        assert not last.exists()
    if fault == "none":
        assert guest.handle(b"ram", "prepare-base", marks) == {"ok": True}
        proof = guest.handle(b"ram", "attest", "a" * 64)
        assert proof["markers"] == marks and proof["sync"] is False
        assert checks == [False, True]
        marks = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in marks.items()}
    with pytest.raises(ValueError):
        guest.handle(b"ram", "prepare-base", marks)
    if fault == "none":
        assert guest.markers() == proof["markers"]
    elif fault == "torn":
        assert not last.exists()
    else:
        assert not list(roots["boot"].iterdir()) and not list(roots["postgres"].iterdir())
        if fault == "partial":
            assert last.read_text() == "prior"
        if fault == "link":
            assert last.is_symlink() and not last.exists()
