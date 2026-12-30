"""Private handoff fault injection. All candidates use recorded, synthetic fixtures."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_live_factory import client as client
from test_live_factory import dispatch, post, prepare, status
from test_live_factory import lane as lane
from test_live_factory import samples as samples

from server import live_factory as factory


def test_compatibility_file_is_never_authoritative(client, lane):
    first = status(client)
    proof = lane.root / "record.json"
    proof.write_text(json.dumps({"stage": "prepared", "run_id": first["run_id"]}))
    assert status(client)["stage"] == "review"
    post(client, lane, "dispatch", 409)
    proof.unlink()
    assert status(client)["run_id"] == first["run_id"]
    post(client, lane, "approve")
    assert factory.read(proof)["stage"] == "approved"
    assert not (lane.root / "job.json").exists()
    lane.generate.assert_not_called()


def test_attempt_intent_is_visible_before_model_and_handoff(client, lane, samples, monkeypatch):
    def generate(_):
        op = lane.journal.operations()[-1]
        assert op["kind"] == "model" and op["status"] == "running"
        assert op["params"]["digest"] == lane.data["digest"]
        assert op["params"]["attempt"] == 1
        return samples[op["params"]["branch"]]

    original = factory.atomic

    def publish(path, data):
        if path.name == "job.json":
            op = lane.journal.operations()[-1]
            assert op["kind"] == "dispatch" and op["status"] == "running"
            assert op["params"]["hashes"] == {k: c["sha256"] for k, c in data["candidates"].items()}
        original(path, data)

    lane.generate.side_effect = generate
    monkeypatch.setattr(factory, "atomic", publish)
    job = dispatch(client, lane)
    state = status(client)
    assert state["execution"]["run_id"] == job["run_id"]
    assert [op["status"] for op in state["operations"]] == ["succeeded", "succeeded", "running"]
    assert len({op["request_key"] for op in state["operations"]}) == 3


def test_lost_dispatch_reply_never_releases_second_job(client, lane, monkeypatch):
    prepare(client, lane)
    original = factory.atomic

    def ambiguous(path, data):
        original(path, data)
        if path.name == "job.json":
            raise TimeoutError("diagnostic must stay local")

    monkeypatch.setattr(factory, "atomic", ambiguous)
    post(client, lane, "dispatch", 409)
    state = status(client)
    assert state["stage"] == "held"
    assert state["operations"][-1]["status"] == "review"
    assert "diagnostic" not in json.dumps(state)
    (lane.root / "job.json").unlink()  # worker might already have consumed it
    post(client, lane, "dispatch", 409)
    assert not (lane.root / "job.json").exists()
    assert lane.generate.call_count == 2


def test_reconcile_never_adopts_or_reissues_a_stopped_handoff(client, lane):
    job = dispatch(client, lane)
    with pytest.raises(BlockingIOError):
        factory.reconcile_only(lane.root)
    assert status(client)["stage"] == "running"
    (lane.root / "job.json").unlink()
    lane.journal.close()
    result = factory.reconcile_only(lane.root)
    assert result["run_id"] == job["run_id"] and result["stage"] == "held"
    assert result["operations"][-1]["status"] == "review"
    assert factory.reconcile_only(lane.root) == result
    assert not (lane.root / "job.json").exists()
    assert not (lane.root / "session").exists()
    assert lane.generate.call_count == 2


def test_abrupt_loss_during_model_call_reconciles_offline(tmp_path):
    folder = tmp_path / "stopped"
    code = """
import os, sys
from pathlib import Path
from fastapi import BackgroundTasks
from server.live_factory import Lane, Command
lane = Lane(Path(sys.argv[1]), generate=lambda _: os._exit(42))
tasks = BackgroundTasks()
for action in ('approve', 'generate'):
    lane.act(Command(run_id=lane.data['run_id'], digest=lane.data['digest'], action=action), tasks)
lane.propose()
"""
    cwd = Path(__file__).resolve().parents[1]
    crashed = subprocess.run([sys.executable, "-c", code, str(folder)], cwd=cwd, timeout=15)
    assert crashed.returncode == 42
    offline = subprocess.check_output(
        [sys.executable, "-m", "server.live_factory", str(folder), "--reconcile-only"],
        cwd=cwd,
        timeout=15,
    )
    result = json.loads(offline)
    assert result["stage"] == "held"
    assert [op["status"] for op in result["operations"]] == ["review"]
    assert (folder / "reserved-A").exists() and not (folder / "reserved-B").exists()
    assert not (folder / "job.json").exists() and not (folder / "session").exists()
    with pytest.raises(FileExistsError):
        factory.Lane(folder, generate=Mock())


def test_recovery_does_not_upgrade_untrusted_record_only_folders(tmp_path):
    (tmp_path / "record.json").write_text('{"stage":"running"}')
    with pytest.raises((ValueError, OSError)):
        factory.reconcile_only(tmp_path)
    assert {x.name for x in tmp_path.iterdir()} == {"record.json"}


def test_revoked_during_dispatch_check_never_publishes(client, lane, monkeypatch):
    prepare(client, lane)
    check = factory.proof.check_job

    def withdraw(job):
        check(job)
        (lane.root / "revoked").touch()

    monkeypatch.setattr(factory.proof, "check_job", withdraw)
    post(client, lane, "dispatch", 409)
    assert not (lane.root / "job.json").exists()
    assert not (lane.root / "dispatch.claim").exists()
    assert len(lane.journal.operations()) == 2


def test_private_handoff_never_overwrites_an_existing_file(client, lane):
    prepare(client, lane)
    handoff = lane.root / "job.json"
    handoff.write_text("old")
    post(client, lane, "dispatch", 409)
    assert status(client)["stage"] == "held"
    assert handoff.read_text() == "old"
    post(client, lane, "dispatch", 409)


def test_journal_fences_wrong_spec_replay_and_partial_update(lane):
    import sqlite3

    journal = lane.journal
    first = journal.load()
    for field in ("digest", "run_id"):
        with pytest.raises(ValueError):
            journal.append(first | {field: "wrong"}, {"kind": "stale"})
    op = ("model", "model:A", {"digest": first["digest"], "attempt": 1, "branch": "A"})
    journal.append(first, {"kind": "reserved"}, intent=op)
    reserved = journal.load()
    with pytest.raises(ValueError):
        journal.append(first, {"kind": "stale"})
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        journal.append(reserved, {"kind": "duplicate"}, intent=op)
    with pytest.raises(ValueError):
        journal.append(reserved, {"kind": "absent"}, finish=("missing", "succeeded"))
    assert journal.load() == reserved
    assert len(journal.operations()) == 1
    assert journal.operations()[0]["status"] == "running"


def test_partial_auxiliary_files_cannot_block_generation(client, lane):
    (lane.root / "clean.json").write_text("{")
    (lane.root / "progress.jsonl").write_text('{"label":"bad","elapsed_ms":NaN}\n{')
    prepare(client, lane)
    s = status(client)
    assert s["terminated"] is False and s["progress"] == []
    assert lane.generate.call_count == 2


def test_expired_queued_generation_is_held_even_before_background_task(client, lane):
    from fastapi import BackgroundTasks

    post(client, lane, "approve")
    cmd = factory.Command(run_id=lane.data["run_id"], digest=lane.data["digest"], action="generate")
    lane.act(cmd, BackgroundTasks())
    lane.expires = 0
    assert status(client)["stage"] == "held"
    lane.propose()  # Late task must neither call the model nor duplicate the hold.
    assert [e["kind"] for e in status(client)["events"]].count("held") == 1
    assert not lane.journal.operations()
    lane.generate.assert_not_called()
