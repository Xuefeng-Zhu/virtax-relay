"""A diagnostics worker has no dispatch privileges. It checks each side of the read."""

import json
from threading import Event
from types import SimpleNamespace

import pytest
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_telemetry import read
from test_hub_telemetry import records as records

from server.hub import collect
from server.hub.identity import Problem


def options(h):
    return collect.parser().parse_args(
        [
            "--actor",
            h.owner,
            "--project",
            h.pid,
            "--environment",
            h.eid,
            "--generation",
            "1",
            "--once",
            "gateway",
            "--name",
            "relay-h-" + "a" * 16,
        ]
    )


@pytest.mark.parametrize("drift", ["actor", "generation", "environment"])
def test_start_rejected_before_provider_setup(hub, records, drift):
    args = options(hub)
    setattr(args, drift, {"actor": hub.user, "generation": 2, "environment": "another"}[drift])
    with pytest.raises(Problem):
        collect.provider(hub.database, args)


@pytest.mark.parametrize("case", ["good", "revoked", "old_writer", "error", "idle"])
def test_one_batch(hub, records, case, monkeypatch, capsys):
    h = hub

    def evidence(pid):
        assert pid == h.pid
        if case == "error":
            raise RuntimeError("provider private diagnostics")
        if case == "idle":
            return []
        with h.database.connect() as db, db.transaction():
            if case == "revoked":
                db.execute("UPDATE hub_actor SET version=version+1 WHERE id=%s", (h.owner,))
            if case == "old_writer":
                db.execute("UPDATE hub_environment SET generation=2 WHERE id=%s", (h.eid,))
        return records

    monkeypatch.setattr(collect, "provider", lambda *_: SimpleNamespace(evidence=evidence))
    code = collect.run(h.database, options(h), Event())
    assert code == int(case not in ("good", "idle"))
    out = json.loads(capsys.readouterr().out)
    assert out == {
        "feed": "gateway",
        "state": "observed" if case == "good" else "idle" if case == "idle" else "unavailable",
        "batch_size": len(records) if case == "good" else 0,
    }
    assert read(h, sid=h.sid)["logs"] == int(case == "good")
    with h.database.connect() as db:
        assert not db.execute("SELECT 1 FROM hub_capture WHERE environment_id=%s", (h.eid,)).fetchone()


def test_continuous_mode_recovers_without_replaying_an_old_batch(hub, records, monkeypatch, capsys):
    calls = []
    stop = Event()

    def evidence(pid):
        calls.append(pid)
        if len(calls) == 1:
            raise OSError("private backup path")
        if len(calls) == 3:
            stop.set()
        return records

    monkeypatch.setattr(collect, "provider", lambda *_: SimpleNamespace(evidence=evidence))
    args = options(hub)
    args.once = False
    assert collect.run(hub.database, args, stop) == 0
    assert calls == [hub.pid] * 3
    assert read(hub, sid=hub.sid)["logs"] == 1
    assert [json.loads(line)["state"] for line in capsys.readouterr().out.splitlines()] == [
        "unavailable",
        "observed",
    ]
