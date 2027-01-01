"""Operator loss trials against the HTTP entry point and a private PostgreSQL cluster."""

from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_controller import Run, WorkerDied, post

from server import actions
from server.access import Access
from server.app import application
from server.controller import Command, Worker
from server.provider import Emulator

pytest_plugins = ("test_controller",)


def test_fence_then_restore_latest_verified_point(client, database):
    run = Run(client)
    first = run.step("checkpoint")
    run.step("mutate", strategy="quick")
    latest = run.step("checkpoint")
    before = run.read()["branches"][0]
    assert latest["simulated"] and latest["shared_ready"]
    run.step("mutate", strategy="robust")
    edit = run.read()["operations"][-1]
    run.step("mutate", strategy="robust")
    run.queue("effect", effect_key="waiting")
    op = run.queue("worker_loss", key="lose-worker")
    assert run.queue("worker_loss", key="lose-worker")["id"] == op["id"]
    during = run.read()
    assert during["branches"][0]["phase"] == "uncertain"
    assert during["branches"][0]["worker_id"] is None
    assert all(r["destroyed"] for r in during["resources"] if r["kind"] == "machine")
    with database.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM fake_objects WHERE id=%s", (before["machine_id"],)
        ).fetchone()
    run.queue("worker_loss", http=409)
    assert run.worker.tick()
    assert run.read()["operations"][-2]["status"] == "denied"
    assert run.worker.tick()
    after = run.read()
    current = after["branches"][0]
    loss = after["operations"][-1]
    assert loss["status"] == "succeeded" and loss["elapsed_ms"] > 0, loss
    result = loss["result"]
    assert result["simulated"] and result["shared_ready"] and result["safe_to_drain"] is False
    assert result["checkpoint_id"] == latest["checkpoint_id"] != first["checkpoint_id"]
    assert result["point_id"] == latest["point_id"]
    assert result["checkpoint_generation"] == result["previous_generation"] == 1
    assert result["generation"] == current["generation"] == 2
    assert result["previous_sha256"] == edit["result"]["state"]["sha256"]
    assert result["previous_worker_id"] == before["worker_id"] != current["worker_id"]
    assert result["previous_machine_id"] == before["machine_id"] != current["machine_id"]
    assert result["worker_id"] == current["worker_id"]
    assert result["machine_id"] == current["machine_id"]
    assert result["state"] == current["state"] == before["state"]
    assert result["replay_gap"] == 1
    assert result["lost_work"] == [
        dict(
            operation_id=edit["id"],
            generation=1,
            strategy="robust",
            progress=3,
            sha256=edit["result"]["state"]["sha256"],
        )
    ]
    assert run.queue("worker_loss", key="lose-worker")["id"] == op["id"]
    run.queue("worker_loss", http=409)
    run.step("effect", effect_key="stale", expected="denied")
    assert run.step("inspect", generation=2)["state"] == before["state"]
    second = run.step("worker_loss", generation=2)
    assert second["generation"] == 3 and second["checkpoint_generation"] == 1
    assert second["replay_gap"] == 0 and second["lost_work"] == []
    assert second["worker_id"] != current["worker_id"]


@pytest.mark.parametrize("delivered", [True, False])
def test_fence_resolves_held_and_sent_without_rewinding_authority(client, database, delivered):
    run = Run(client)
    run.step("checkpoint")
    run.queue("effect", effect_key="report")
    dispatch = actions.dispatch

    def interrupt(db, op):
        if delivered:
            assert dispatch(db, op)
        raise WorkerDied

    with patch.object(actions, "dispatch", interrupt), pytest.raises(WorkerDied):
        run.worker.tick()
    assert run.read()["budget"]["held"] == 1
    run.queue("worker_loss")
    assert run.read()["budget"]["held"] == int(delivered)
    run.step("policy", allowed=False)
    replacement = Worker(database, "emulator", Emulator(database))
    assert replacement.tick() and replacement.tick() and not replacement.tick()
    after = run.read()
    assert after["operations"][2]["status"] == ("succeeded" if delivered else "denied")
    result = after["operations"][3]["result"]
    assert result["policy_version"] == 2 and result["allowed"] is False
    assert result["receipt_count"] == len(after["receipts"]) == int(delivered)
    assert result["budget"] == dict(limit=2, held=0, spent=int(delivered))
    run.step("effect", generation=2, effect_key="report", expected="denied")


def test_ambiguous_delivery_stays_held(client):
    run = Run(client)
    run.step("checkpoint")
    run.step("effect", effect_key="uncertain", simulate="unknown", expected="review")
    result = run.step("worker_loss")
    assert result["budget"]["held"] == 1 and result["receipt_count"] == 0
    run.step("effect", generation=2, effect_key="uncertain", expected="review")


@pytest.mark.parametrize("after_commit", [True, False])
def test_crash_reconciles_only_planned_machine(client, database, after_commit):
    run = Run(client)
    run.step("checkpoint")
    loss = run.queue("worker_loss")
    apply = run.worker.adapter.apply

    def interrupt(*args, **kwargs):
        if after_commit:
            apply(*args, **kwargs)
        raise WorkerDied

    with patch.object(run.worker.adapter, "apply", interrupt), pytest.raises(WorkerDied):
        run.worker.tick()
    with database.connect() as db:
        plan = db.execute("SELECT provider_args FROM operations WHERE id=%s", (loss["id"],)).fetchone()
        machine = plan["provider_args"]["machine_id"]
        assert (
            bool(db.execute("SELECT 1 FROM fake_objects WHERE id=%s", (machine,)).fetchone())
            == after_commit
        )
    worker = Worker(database, "emulator", Emulator(database))
    with patch.object(worker.adapter, "apply", wraps=worker.adapter.apply) as lookup:
        assert worker.tick() and not worker.tick()
        assert lookup.call_args.kwargs["recover"] is True
    after = run.read()
    assert after["operations"][-1]["attempts"] == 2
    assert after["branches"][0]["machine_id"] == machine
    assert [r["id"] for r in after["resources"] if r["operation_id"] == loss["id"]] == [machine]
    run.step("destroy", resource_id=machine)
    with database.connect() as db:
        assert not db.execute("SELECT 1 FROM fake_objects WHERE id=%s", (machine,)).fetchone()


def test_no_same_branch_point_blocks_recovery(client):
    run = Run(client)
    point = run.step("checkpoint")
    other = run.step("fork", checkpoint_id=point["checkpoint_id"], name="other")["branch_id"]
    result = run.step("worker_loss", branch_id=other, expected="review")
    assert not result["shared_ready"] and result["checkpoint_id"] is None
    assert result["replay_gap"] is None and "machine_id" not in result
    assert run.read()["branches"][1]["phase"] == "uncertain"
    run.step("effect", branch_id=other, effect_key="stale", expected="denied")
    run.step("inspect")


def test_destroyed_or_invalid_point_excluded(client, database):
    run = Run(client)
    base = run.step("checkpoint")
    run.step("mutate", strategy="quick")
    newer = run.step("checkpoint")
    destroyed = run.step("checkpoint")
    run.step("destroy", resource_id=destroyed["point_id"])
    with database.connect() as db:
        db.execute("UPDATE fake_objects SET data=data-'shared_ready' WHERE id=%s", (newer["point_id"],))
    result = run.step("worker_loss")
    assert result["checkpoint_id"] == base["checkpoint_id"] and result["replay_gap"] == 1


def test_no_automatic_fast_forward_after_manual_rewind(client):
    run = Run(client)
    base = run.step("checkpoint")
    run.step("mutate", strategy="quick")
    run.step("checkpoint")
    run.step("restore", checkpoint_id=base["checkpoint_id"])
    run.step("mutate", generation=2, strategy="robust")
    result = run.step("worker_loss", generation=2)
    assert result["checkpoint_id"] == base["checkpoint_id"]
    assert result["replay_gap"] == 1 and [e["strategy"] for e in result["lost_work"]] == ["robust"]


def test_fence_wins_over_late_restore(client):
    run = Run(client)
    cp = run.step("checkpoint")
    run.queue("restore", checkpoint_id=cp["checkpoint_id"])
    apply = run.worker.adapter.apply

    def delayed(*args, **kwargs):
        result = apply(*args, **kwargs)
        run.queue("worker_loss")
        return result

    with patch.object(run.worker.adapter, "apply", delayed):
        assert run.worker.tick()
    assert run.read()["operations"][-2]["status"] == "review"
    assert run.read()["branches"][0]["phase"] == "uncertain"
    assert run.worker.tick()
    assert run.read()["branches"][0]["generation"] == 2


def test_missing_point_after_fence_remains_fenced(client, database):
    run = Run(client)
    point = run.step("checkpoint")
    run.queue("worker_loss")
    with database.connect() as db:
        db.execute("DELETE FROM fake_objects WHERE id=%s", (point["point_id"],))
    assert run.worker.tick()
    state = run.read()
    assert state["operations"][-1]["status"] == "review"
    assert state["branches"][0]["phase"] == "uncertain"
    assert all(r["destroyed"] for r in state["resources"] if r["kind"] == "machine")


def test_operator_only_running_emulator(client, database):
    run = Run(client)
    command = Command(kind="worker_loss", generation=1, branch_id=run.main)
    Access("acme", "operator").require_command(command)
    for role in ("agent", "read"):
        with pytest.raises(HTTPException) as exc:
            Access("acme", role).require_command(command)
        assert exc.value.status_code == 403
    run.step("hibernate")
    run.queue("worker_loss", http=409)
    assert run.read()["branches"][0]["phase"] == "hibernated"
    with TestClient(
        application(database.url, "virtax", adapter=Emulator(database), background=False)
    ) as http:
        rid = post(http, provider="virtax")["run_id"]
        post(http, f"/api/runs/{rid}/operations", **command.model_dump(exclude_unset=True), http=409)
