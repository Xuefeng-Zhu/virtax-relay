"""Independent checks for the read contract shared by the three execution surfaces."""

import json

import pytest

from server import execution


def test_no_authority_or_raw_report_crosses_the_projection():
    result = execution.snapshot(
        "wr_1",
        "workstream",
        "tested",
        status="completed",
        spec={"digest": "d", "number": 2, "grant": "private"},
        report={
            "branches": [
                {
                    "name": "A",
                    "attempts": [
                        {
                            "passed": False,
                            "checks": [{"passed": True}, {"passed": 1}],
                            "sha256": "s",
                            "patch": "private",
                        }
                    ],
                }
            ]
        },
        events=[{"seq": 92, "kind": "dispatch", "detail": "private"}],
        selected={"branch": "B", "sha256": "t", "approval": "private"},
    )
    assert result["stage"] == "tested" and result["status"] == "completed"
    assert result["capabilities"] == []
    assert result["branches"][0]["attempts"][0]["checks_passed"] == 1
    assert result["events"] == [{"seq": 92, "kind": "dispatch", "at": None}]
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("phase", ["queued", "running", "failed", "held", "review"])
def test_unconfirmed_restore_does_not_count(phase):
    assert (
        execution.observed_checkpoint(
            {"kind": "restore", "status": phase, "params": {"checkpoint_id": "p"}}
        )
        is None
    )


def test_worker_loss_requires_observed_shared_readiness_and_generation():
    result = {"checkpoint_id": "p"}
    op = {"kind": "worker_loss", "status": "succeeded", "result": result}
    assert execution.observed_checkpoint(op) is None
    result.update(shared_ready=True)
    assert execution.observed_checkpoint(op) is None
    result.update(generation=2)
    assert execution.observed_checkpoint(op) == "p"


def test_capture_legacy_and_retired_resources_are_not_live_points():
    state = dict(
        provider="emulator",
        resources=[{"id": "a"}, {"id": "b", "destroyed": True}, {"id": "c"}],
        checkpoints=[
            {"id": "p", "point_id": "a", "shared_ready": True},
            {"id": "q", "point_id": "b", "simulated": True, "shared_ready": True},
            {"id": "r", "point_id": "c", "simulated": True, "shared_ready": True},
        ],
        operations=[
            {"kind": "checkpoint", "id": "op", "status": "running", "params": {"generation": 2}},
            {"kind": "restore", "status": "succeeded", "params": {"checkpoint_id": "q"}},
        ],
    )
    points = execution.fleet_checkpoints(state)
    assert [p["readiness"] for p in points] == ["unknown", "released", "shared-ready", "requested"]
    assert [p["restored_verified"] for p in points] == [False, True, False, False]
    assert points[-1]["id"] == "op" and points[-1]["generation"] == 2
    assert all(p["kind"] != "virtax-point" for p in points)
    assert execution.checkpoint_origin("virtax", state["checkpoints"][2], {}) == ("unknown", "unknown")


def test_reused_branch_requires_the_current_generation_and_bytes():
    item = {"id": "b", "name": "B", "generation": 2, "state": {"sha256": "new"}}
    selected = {"branch_id": "b", "generation": 1, "sha256": "new"}
    assert execution.selected_branch(selected, item) is None
    selected.update(generation=2, sha256="old")
    assert execution.selected_branch(selected, item) is None
    selected.update(sha256="new")
    assert execution.selected_branch(selected, item) == {"branch": "B", "sha256": "new"}


def test_legacy_or_local_proof_never_grants_native_controls():
    for mode in (None, "local-fork", "emulator"):
        result = execution.snapshot("live1", "live", "tested", report={"mode": mode, "point": "old"})
        assert not result["checkpoints"] and not result["capabilities"]
    with pytest.raises(ValueError):
        execution.next_live_stage("held", "dispatch")
