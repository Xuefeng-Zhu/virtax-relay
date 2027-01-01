"""No model or provider access. Exercise the recorded proposals through a fresh controller."""

import json
import subprocess
import sys
from hashlib import sha256

import pytest

from scripts import sybil
from server.local import ROOT


@pytest.mark.parametrize("flags", [[], [None], [False], [1], ["true"], [True, True]])
def test_unverified_free_route_is_rejected(flags):
    with pytest.raises(RuntimeError):
        sybil.require_free(
            {"data": [dict(id=sybil.MODEL, unbilled=value) for value in flags]}, sybil.END - 3600
        )


def test_free_window_is_bounded():
    data = {"data": [dict(id=sybil.MODEL, unbilled=True)]}
    sybil.require_free(data, sybil.END - 3600)
    with pytest.raises(RuntimeError):
        sybil.require_free(data, sybil.END - 240)


def test_agent_replay(tmp_path):
    out = tmp_path / "evidence"
    subprocess.run(
        [sys.executable, "-m", "scripts.agent", "--output", str(out)],
        cwd=ROOT,
        check=True,
        timeout=50,
    )
    fixture = ROOT / "results/agent"
    actual = json.loads((out / "trial.json").read_text())
    live = json.loads((fixture / "trial.json").read_text())
    assert actual["passed"] and live["passed"]
    assert actual["model_mode"] == "offline-replay" and live["model_mode"] == "live-free"
    assert live["run_id"] != actual["run_id"]
    assert len(actual["proposals"]) == len(live["proposals"]) == 2
    for a, b in zip(actual["proposals"], live["proposals"], strict=True):
        assert a["replay"] and b["unbilled"] and b["model"] == sybil.ROUTE
        assert a["expression"] == b["expression"]
    payload = (fixture / "fee.py").read_bytes()
    assert (out / "fee.py").read_bytes() == payload
    for directory, report in [(out, actual), (fixture, live)]:
        ledger = json.loads((directory / "ledger.json").read_text())
        assert ledger["id"] == report["run_id"]
        assert ledger["provider"] == "emulator" and ledger["task"] == "fee"
        assert {b["name"]: b["state"]["passed"] for b in ledger["branches"]} == {"main": 7, "capped": 9}
        assert ledger["selected"]["source"].encode() == payload
        assert report["selected_sha256"] == ledger["selected"]["sha256"] == sha256(payload).hexdigest()
        assert all(op["status"] == "succeeded" for op in ledger["operations"])
        assert [o["id"] for o in ledger["operations"]] == [s["operation_id"] for s in report["steps"]]
        assert not ledger["receipts"] and not ledger["reservations"]
