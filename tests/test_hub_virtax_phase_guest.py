"""Exercise the private OCI pair with local socket pairs and no network listener."""

import json
import re
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from scripts import hub_virtax_phase_guest as guest

BATCH = "da" * 16
ADDR = ("10.120.3.3", 8811)


def eventually(check):
    end = time.monotonic() + 5
    while not check():
        if time.monotonic() > end:
            pytest.fail("Timed out waiting for fixture")
        time.sleep(0.01)


@pytest.mark.parametrize(
    ("address", "batch"),
    [
        ("127.0.0.1", BATCH),
        ("169.254.169.254", BATCH),
        ("witness.local", BATCH),
        ("203.0.113.5", BATCH),
        ("10.120.3.3", "invalid\n"),
    ],
)
def test_fixed_private_endpoint(address, batch):
    with pytest.raises(ValueError):
        guest.endpoint(address, batch)
    assert guest.endpoint(ADDR[0], BATCH) == ADDR


@pytest.mark.parametrize(
    ("stage", "connected"), [("before", False), ("waiting", False), ("after", False), ("after", True)]
)
def test_stage(tmp_path, monkeypatch, stage, connected):
    monkeypatch.setattr(guest, "ROOT", tmp_path)
    receipts = tmp_path / "receipts"
    receipts.touch()
    calls = []
    channels = []
    isolated = threading.Event()
    release = threading.Event()

    def connect(addr, timeout):
        assert addr == ADDR
        calls.append(timeout)
        if isolated.is_set():
            raise TimeoutError
        client, peer = socket.socketpair()
        channels.append(peer)

        def handler():
            with peer:
                guest.Witness(peer, ADDR, SimpleNamespace(batch=BATCH))

        threading.Thread(target=handler, daemon=True).start()
        return client

    monkeypatch.setattr(socket, "create_connection", connect)
    errors = []

    def run():
        try:
            guest.source(ADDR, BATCH)
        except Exception as exc:
            errors.append(exc)
        finally:
            release.set()

    worker = threading.Thread(target=run, daemon=True)
    worker.start()

    def at(expected):
        path = tmp_path / "stage"
        return path.exists() and path.read_text() == expected

    def samples():
        return [json.loads(row)["sample"] for row in receipts.read_text().splitlines()]

    try:
        eventually(lambda: at("before"))
        nonce = (tmp_path / "nonce").read_text()
        assert re.fullmatch("[0-9a-f]{64}", nonce)
        assert samples() == []
        if stage != "before":
            (tmp_path / "send").touch()
            eventually(lambda: at("waiting") and samples() == ["request"])
        if stage == "after":
            (tmp_path / "permit").touch()
            eventually(lambda: at("after"))
        if not connected:
            isolated.set()
            channels[0].shutdown(socket.SHUT_RDWR)
        (tmp_path / "probe").touch()
        assert release.wait(5)
        assert not errors
        assert calls == [5, 1, 1]
        assert json.loads((tmp_path / "result").read_text()) == dict(
            stage=stage, nonce=nonce, connection=connected, retry=connected, cron=connected
        )
        expected = [] if stage == "before" else ["request"]
        if connected:
            expected.extend(["connection", "retry", "cron"])
        assert samples() == expected
    finally:
        (tmp_path / "probe").touch()
        worker.join(5)
