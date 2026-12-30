"""Mutate only in-memory copies of the published, sanitized two-worker records."""

import pytest

from scripts import verify_pair as pair


def files(*names):
    return [pair.read(pair.DEFAULT, name) for name in names]


def test_controller_interruption_and_move():
    _, evidence = pair.controller(*files("controller", "ledger"))
    assert evidence["start_attempts_before_signal"] == 1
    assert evidence["start_attempts_total"] == 3
    assert evidence["safe_to_drain"] is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("0.interruption.status", "queued"),
        ("0.interruption.attempts", 3),
        ("0.interruption.allocation.machine_id", "new-machine"),
        ("0.reattached.postgres_started_at", "2026-12-28T23:32:41+00:00"),
        ("0.steps.0.attempts", 1),
        ("0.steps.4.state.progress", 1),
        ("0.steps.3.safe_to_drain", True),
        ("1.operations.3.result.state.marker", "restarted"),
        ("1.operations.3.result.worker_id", "worker-0"),
        ("1.operations.4.result.state.source", "other bytes"),
        ("1.resources.0.destroyed", False),
        ("1.operations.7.params.resource_id", "unrelated-machine"),
    ],
)
def test_controller_mismatch(field, value):
    data = files("controller", "ledger")
    change(data, field, value)
    with pytest.raises(pair.Mismatch):
        pair.controller(*data)


def change(data, path, value):
    parts = path.split(".")
    for part in parts[:-1]:
        data = data[int(part) if isinstance(data, list) else part]
    data[parts[-1]] = value


def test_network_outcomes_distinguish_failed_and_unobserved_flows():
    main, setup = files("network", "network-setup")
    summary = pair.network(main)
    assert summary["existing_egress_after_samples"] == 0
    assert summary["existing_egress_continuity"] == "not demonstrated"
    assert summary["new_source_egress"] == "timeout"
    assert summary["new_target_samples"] == 25
    assert summary["new_target_guest_ack"] == 24
    assert pair.network(setup, setup=True)["source_egress"].startswith("inconclusive")
    with pytest.raises(pair.Mismatch):
        pair.network(setup)


@pytest.mark.parametrize(
    "field,value",
    [
        ("inbound.0.ack", 2),
        ("inbound.1.marker", "different"),
        ("inbound.3.seq", 777),
        ("streams.in_existing.max_gap_ms", 0),
        ("streams.out_existing.samples.after", 1),
        ("remote.events.0.previous_ack", 10),
        ("after.progress.out_new_target.ack", 26),
        ("after.progress.out_new_source.error", None),
        ("after.file_sha256", "changed"),
        ("safe_to_drain", True),
        ("public_ports_created", 1),
        ("removed", []),
    ],
)
def test_network_mismatch(field, value):
    (data,) = files("network")
    change(data, field, value)
    with pytest.raises(pair.Mismatch):
        pair.network(data)


def test_moving_sample_relabelled_as_post_move_is_rejected_even_with_updated_summary():
    (data,) = files("network")
    event = data["local"]["events"][-1]
    assert event["stream"] == "out_existing" and event["stage"] == "moving"
    event["stage"] = "after"
    counts = data["streams"]["out_existing"]["samples"]
    counts["moving"] -= 1
    counts["after"] += 1
    with pytest.raises(pair.Mismatch):
        pair.network(data)


@pytest.mark.parametrize("name,scenario", [("service", "worker-service"), ("hard", "host-stop")])
def test_loss_trial_reports_rewind_and_distinguishes_original_machine(name, scenario):
    hashes, move = pair.controller(*files("controller", "ledger"))
    (probe,) = files(name)
    outcome = pair.loss(probe, scenario, hashes, {move["source"], move["target"]})
    assert outcome["revisions_rewound"] == 1
    assert outcome["original_after_rejoin"] == (
        "pre-fault edit still present" if name == "service" else "unverified"
    )


@pytest.mark.parametrize(
    "event,field,value",
    [
        ("point_ready", "local_usable_ms", 0),
        ("point_ready", "ready", False),
        ("source_advanced", "state.progress", 1),
        ("source_advanced", "state.sha256", "incorrect"),
        ("worker_dead", "workers.worker-1", "alive"),
        ("point_rechecked", "point_id", "different-point"),
        ("restored_from_point", "worker_id", "worker-1"),
        ("restored_from_point", "source_health", "alive"),
        ("restored_from_point", "revisions_rewound", 0),
        ("restored_from_point", "state.progress", 2),
        ("rejoin", "state.marker", "reset"),
        ("rejoin", "workers.worker-1", "alive"),
        ("source_unverified_after_rejoin", "event", "source_observed_after_rejoin"),
        ("released", "role", "unknown"),
    ],
)
def test_host_loss_mismatch(event, field, value):
    hashes, move = pair.controller(*files("controller", "ledger"))
    (probe,) = files("hard")
    row = next(row for row in probe["events"] if row["event"] == event)
    change(row, field, value)
    with pytest.raises(pair.Mismatch):
        pair.loss(probe, "host-stop", hashes, {move["source"], move["target"]})


def test_offline_pair():
    report = pair.verify(pair.load())
    assert report["consistent"]
    assert report["host_stop"]["revisions_rewound"] == 1
    assert report["host_stop"]["ec2_stopped_observed_before_restore_verified"] is False
    assert report["network"]["existing_egress_continuity"] == "not demonstrated"


@pytest.mark.parametrize(
    "field,value",
    [
        ("inventory-service.frozen", 1),
        ("inventory.machines", ["leftover"]),
        ("observer.events.0.seq", 0),
        ("ec2.remaining.volumes_by_id", 1),
        ("ec2.remaining.network-interfaces", False),
        ("ec2.states", ["terminated", "running"]),
        ("ec2.verified_host_keys", False),
        ("hard.restore_ms", 0.001),
    ],
)
def test_inconsistent_inventory_or_observer(field, value):
    data = pair.load()
    change(data, field, value)
    with pytest.raises(pair.Mismatch):
        pair.verify(data)


def test_interruption_order():
    (record,) = files("ec2")
    transitions = record["interruption"]
    transitions.reverse()
    with pytest.raises(pair.Mismatch):
        pair.teardown(record)


def test_host_fault_must_overlap_the_recovery_window():
    data = pair.load()
    hard = data["hard"]
    next(e for e in hard["events"] if e["event"] == "restored_from_point")["at"] = hard["ended_at"]
    with pytest.raises(pair.Mismatch, match="Fault timeline"):
        pair.verify(data)
