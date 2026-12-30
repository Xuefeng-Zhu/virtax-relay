"""Mutate memory copies of the published native evidence. Never execute the export."""

import json
import subprocess
import sys

import pytest

from scripts import verify_agent_point as point


def event(rows, kind, **fields):
    return next(e for e in rows if e["kind"] == kind and all(e.get(k) == v for k, v in fields.items()))


def test_independent_files_and_measured_boundaries():
    result = json.loads(subprocess.check_output([sys.executable, "-I", "-S", "-B", point.__file__]))
    record, host, _, _ = point.load()
    assert result["live"] and result["backend"] == "virtax" and result["verified"]
    assert result["passed"] == result["total"] == 9
    assert result["host_events"] == len(host) == 37
    assert result["cleanup_verified"] and not result["cold_restart_preserved_pipe"]
    times = result["timings_ms"]
    rows = record["events"]
    for start, label, prefix in (
        (rows[0], "initial", "launch_disk_allocation_intent"),
        (rows[0], "complete", "launch_disk_allocation_intent"),
        (event(rows, "wake_intent"), "wake", "wake_intent"),
        (event(rows, "copy_intent", role="restore"), "restore", "restore_copy_intent"),
        (event(rows, "copy_intent", role="restart"), "restart", "restart_copy_intent"),
    ):
        end = event(rows, "sample", label=label)
        assert times[f"{prefix}_to_{label}_sample"] == round(end["ms"] - start["ms"], 3)
    for stage in ("base", "cap"):
        start = event(rows, "model_request", stage=stage)
        end = event(rows, "model_result", stage=stage)
        assert times[stage + "_model_request_to_result"] == [round(end["ms"] - start["ms"], 3)]
    assert (
        times["host_capture_request_to_point_ready"]
        == event(host, "point_ready")["request_to_verified_shared_ready_ms"]
    )


def test_host_cannot_disagree_with_controller():
    record, host, source, diff = point.load()
    event(host, "allocated")["recovered"] = True
    with pytest.raises(ValueError, match="Host journal"):
        point.verify(record, host, source, diff)


@pytest.mark.parametrize(
    "kind,role,field,value",
    [
        ("copy_intent", "restart", "point_id", "wrong-point"),
        ("copy_intent", "restore", "frozen_boot", "wrong-disk"),
        ("workspace_synced", "capture", "machine_id", "unrelated"),
        ("point_ready", "capture", "ready", False),
        ("point_ready", "capture", "local_usable_ms", 0),
        ("disk_ready", "restore", "ready", False),
        ("machine_ready", "launch", "disk_id", "other"),
        ("restore_intent", "restore", "operation_id", "unrelated"),
        ("fresh_launch_intent", "restart", "image", "other"),
        ("hibernated", "launch", "worker_id", "worker-0"),
        ("allocation_intent", "restart", "resource", "machine"),
        ("released", "capture", "point_id", "wrong-point"),
        ("released", "restore", "machine_id", "wrong-machine"),
        ("released", "restart", "disk_id", "wrong-disk"),
    ],
)
def test_matching_logs_still_must_have_valid_lineage(kind, role, field, value):
    record, host, source, diff = point.load()
    for rows in (host, record["events"]):
        event(rows, kind, role=role)[field] = value
    with pytest.raises(ValueError):
        point.verify(record, host, source, diff)


def test_cold_control_requires_its_own_copy():
    record, host, source, diff = point.load()
    original = event(host, "disk_ready", role="restore")["disk_id"]
    cold = event(host, "disk_ready", role="restart")["disk_id"]
    record, host = json.loads(json.dumps([record, host]).replace(cold, original))
    with pytest.raises(ValueError, match="Reused allocation"):
        point.verify(record, host, source, diff)


def test_sync_must_precede_capture():
    record, host, source, diff = point.load()
    for rows in (host, record["events"]):
        first = rows.index(event(rows, "workspace_synced"))
        rows[first], rows[first + 1] = rows[first + 1], rows[first]
        if rows is not host:
            for key in ("index", "ms"):
                rows[first][key], rows[first + 1][key] = rows[first + 1][key], rows[first][key]
    with pytest.raises(ValueError, match="Event order"):
        point.verify(record, host, source, diff)


@pytest.mark.parametrize(
    "fault", ["local", "fixture", "guest", "seq", "session", "source", "diff", "cleanup"]
)
def test_inconsistent_live_trial(fault):
    record, host, source, diff = point.load()
    if fault == "local":
        record["backend"] = "local"
    elif fault == "fixture":
        record["live"] = False
        for row in record["events"]:
            if row["kind"] == "model_result":
                row["proof"] = {"model": "fixture"}
    elif fault == "guest":
        record["guest_sha256"] = "0" * 64
    elif fault == "seq":
        event(record["events"], "sample", label="complete")["status"]["seq"] += 1
    elif fault == "session":
        event(record["events"], "sample", label="cap_request")["status"]["session_sha256"] = "1" * 64
    elif fault == "source":
        source += b"\n"
    elif fault == "diff":
        diff += b"\n"
    else:
        for rows in (record["events"], host):
            event(rows, "cleanup")["remaining"]["disk"] = ["orphan"]
    with pytest.raises(ValueError):
        point.verify(record, host, source, diff)


@pytest.mark.parametrize(
    "field,value",
    [
        ("estimated_before_credits_usd", 0),
        ("settled_charge_usd", 0),
        ("count", 2),
        ("states", ["running"]),
        ("remaining.interfaces", 1),
        ("inventory.after.disk", 1),
        ("rates.gp3.usd", 0.0),
        ("credits_before.enabled_unexpired_sufficient", False),
        ("credits_after.products", ["AWS Data Transfer"]),
        ("termination_requested", "2026-12-28T11:00:00+00:00"),
    ],
)
def test_cloud_summary_cannot_hide_charges_or_orphans(field, value):
    ec2 = json.loads((point.DEFAULT / "ec2.json").read_bytes())
    row = ec2
    *parents, name = field.split(".")
    for parent in parents:
        row = row[parent]
    row[name] = value
    with pytest.raises(ValueError):
        point.infrastructure(point.load()[0], ec2)
