"""Q02 arithmetic and missing-evidence tests. All host receipts here are synthetic."""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.hub_performance import CHANNELS, MODES, PROBES, Sampling, analyze, fingerprint

SHORT = Sampling(min_first=100, min_seconds=200, repeats=1)


def point(slot, kind="scheduled"):
    start = slot * 10000 + 200
    return dict(
        kind=kind,
        status="ready",
        slot=slot,
        start_ms=start,
        point_id=kind + str(slot),
        capture_from_ms=start + 1,
        capture_to_ms=start + 8,
        ready_ms=start + 50,
        source="prod",
        storage_ok=True,
        disks=["boot", "data"],
    )


def trial(count=100):
    spec = dict(
        hardware="lab-1",
        dataset="synthetic",
        mix="orders-80/20",
        sync_policy="strict",
        timeout_ms=500,
        point_deadline_ms=2000,
        disks=["boot", "data"],
        critical_routes=["orders", "health"],
        normal_requests=count,
        peak_requests=count,
    )
    runs = []
    for index, mode in enumerate(MODES):
        attempts = []
        for i in range(count):
            sent = i * 200000 // count
            attempts.append(
                dict(
                    id=str(i),
                    attempt=1,
                    route="orders" if i % 5 else "health",
                    sent_ms=sent,
                    reply_ms=sent + (105 if index else 100),
                )
            )
        base = mode == "baseline"
        run = dict(
            id=mode,
            mode=mode,
            load="normal",
            spec_digest=fingerprint(spec),
            start_ms=index * 210000,
            duration_ms=200000,
            source="prod",
            observer="monitor",
            fork_host="development",
            storage_start_bytes=100,
            storage_end_bytes=100 if base else 140,
            requests=attempts,
            snapshots=[] if base else [point(i) for i in range(20)],
            alarms=[],
            forks=[],
            writes=[],
            probes=[],
            observation={channel: [[-100, 202000]] for channel in CHANNELS},
        )
        if mode in ("alert", "fork"):
            run["writes"].append(dict(target="postgres", result="blocked"))
            run["probes"] = [
                dict(scenario=s, inside="synthetic", egress="blocked", receiver="none")
                for s in sorted(PROBES)
            ]
        if mode == "alert":
            run["snapshots"].append(point(1, "alert"))
            run["alarms"].append(
                dict(
                    trigger_ms=10000,
                    restore_start_ms=10300,
                    restored_ms=11500,
                    diagnostic_ms=12000,
                    point_id="alert1",
                    memory_challenge=True,
                    channel_ready=True,
                )
            )
        if mode == "fork":
            run["forks"] = [
                dict(id="fork1", start_ms=2000, ready_ms=5000),
                dict(id="fork2", start_ms=3000, ready_ms=6000),
            ]
        runs.append(run)
    return dict(
        trial_id="unit-test",
        revision="a" * 40,
        spec=spec,
        runs=runs,
        failover=dict(
            cut_ms=500,
            takeover_ms=900,
            service_restored_ms=1200,
            observer=[[-10, 2000]],
            audit_complete=True,
            power_removed=True,
            fenced=True,
            powered_off_host="prod",
            new_primary_host="standby",
            sync_peer_host="new-peer",
            confirmed=[dict(id="txn1", ack_ms=280, digest="abc")],
            recovered=[dict(id="txn1", digest="abc")],
            timed_out=["pending"],
            redis_gap=2,
            new_commits=[
                dict(
                    id="first",
                    ack_ms=1000,
                    host="standby",
                    sync_host="new-peer",
                    cross_host_sync=True,
                    digest="def",
                    peer_digest="def",
                )
            ],
        ),
    )


def witness(data):
    # Pretend placements only for evaluator branch tests. Not evidence of a physical trial.
    return dict(
        scope="physical",
        source_ref="unit-test-only",
        revision=data["revision"],
        trial_id=data["trial_id"],
        sha256=fingerprint(data),
        runs={
            r["id"]: dict(source="prod", observer="monitor", fork_host="development")
            for r in data["runs"]
        },
        failover=dict(powered_off_host="prod", new_primary_host="standby", sync_peer_host="new-peer"),
    )


def checked(data):
    return analyze(data, witness(data), SHORT)


def test_exact_thresholds_and_breakdown():
    data = trial()
    data["runs"][1]["snapshots"][0] = {"kind": "scheduled", "status": "skipped"}
    report = checked(data)
    assert report["verdict"] == "passed"
    run = report["runs"][1]
    assert run["requests"]["p99_delta_pct"] == 5
    assert run["routes"]["health"]["first"] == 20
    assert run["points"]["coverage_pct"] == 95
    assert run["points"]["max_missed_slots"] == 1
    assert run["points"]["max_ready_ms"] == 50
    assert run["points"]["captures"][0]["max_response_gap_ms"] == 2000
    assert run["storage_delta_bytes"] == 40
    assert report["runs"][2]["investigations"][0] == dict(
        to_investigation_ms=2000, queue_ms=300, restore_ms=1200, diagnosis_ms=500
    )
    assert report["postgres"]["first_cross_host_sync"]
    assert report["postgres"]["recovery_ms"] == 700
    assert report["postgres"]["redis_gap"] == 2


def test_timeout_increment_exact_one_basis_point_and_full_denominator():
    data = trial(10000)
    rows = data["runs"][1]["requests"]
    rows[0]["reply_ms"] = None
    rows.append(dict(id="0", attempt=2, route="health", sent_ms=500, reply_ms=510))
    passed = checked(data)
    assert passed["verdict"] == "passed"
    assert passed["runs"][1]["requests"]["timeout_delta_pp"] == 0.01
    assert passed["runs"][1]["requests"]["first"] == 10000
    assert passed["runs"][1]["retries"] == 1
    rows[1]["reply_ms"] = rows[1]["sent_ms"] + 500
    assert checked(data)["gates"]["timeouts"] == "failed"


@pytest.mark.parametrize("change", ["disk", "source", "late", "storage", "backlog"])
def test_alert_or_duplicate_capture_does_not_repair_skipped_slots(change):
    data = trial()
    pts = data["runs"][2]["snapshots"]
    pts[0] = {"kind": "scheduled", "status": "failed"}
    extra = dict(pts[2], point_id="another-in-slot-2")
    pts.append(extra)
    if change == "disk":
        pts[1]["disks"].pop()
    if change == "source":
        pts[1]["source"] = "other"
    if change == "late":
        pts[1]["ready_ms"] += 3000
    if change == "storage":
        pts[1]["storage_ok"] = False
    if change == "backlog":
        pts[1]["slot"] = 0
    report = checked(data)
    assert report["gates"]["coverage"] == "failed"
    points = report["runs"][2]["points"]
    assert (points["planned"], points["valid"], points["missing_slots"]) == (20, 18, [0, 1])


def test_ten_second_grid_full_hour():
    data = trial()
    for i, run in enumerate(data["runs"]):
        run.update(duration_ms=3600000, start_ms=3700000 * i)
        for channel in CHANNELS:
            run["observation"][channel] = [[-100, 3700000]]
        if i:
            run["snapshots"].extend(point(j) for j in range(20, 342))
    report = checked(data)
    assert report["verdict"] == "passed"
    assert report["runs"][1]["points"]["planned"] == 360
    data["runs"][1]["snapshots"].pop()
    assert checked(data)["gates"]["coverage"] == "failed"


@pytest.mark.parametrize("gate", ["production_writes", "external_effects", "postgres", "p99"])
def test_hard_counterexamples(gate):
    data = trial()
    if gate == "production_writes":
        data["runs"][3]["writes"].append(dict(target="redis", result="committed"))
    if gate == "external_effects":
        data["runs"][3]["probes"][0].update(egress="external", receiver="effect")
    if gate == "postgres":
        data["failover"]["recovered"][0]["digest"] = "changed"
    if gate == "p99":
        for req in data["runs"][1]["requests"]:
            req["reply_ms"] += 1
    assert checked(data)["gates"][gate] == "failed"


def test_an_earlier_unsynchronized_commit_cannot_be_hidden_by_a_later_success():
    data = trial()
    power = data["failover"]
    power["new_commits"].append(
        dict(power["new_commits"][0], id="earlier", ack_ms=901, cross_host_sync=False)
    )
    report = checked(data)
    assert report["postgres"]["first_commit"] == "earlier"
    assert report["gates"]["postgres"] == "failed"


@pytest.mark.parametrize(
    "change",
    [
        "gap",
        "monitor",
        "fork",
        "duplicate",
        "receipt",
        "missing_attempt",
        "denominator",
        "source",
        "mix",
        "alarm",
        "side_effect",
        "power",
        "order",
        "empty",
    ],
)
def test_cannot_claim_success_with_missing_or_reused_input(change):
    data = trial()
    fork = data["runs"][3]
    if change == "gap":
        fork["observation"]["storage"] = [[-1, 100], [101, 203000]]
    if change == "monitor":
        fork["observer"] = "prod"
    if change == "fork":
        fork["forks"][1]["start_ms"] = 5000
    if change == "duplicate":
        fork["snapshots"][0]["point_id"] = "scheduled1"
    if change == "missing_attempt":
        fork["requests"][0]["attempt"] = 2
    if change == "denominator":
        fork["requests"].pop()
    if change == "source":
        fork["fork_host"] = "prod"
    if change == "mix":
        fork["requests"][0]["route"] = "orders"
    if change == "alarm":
        data["runs"][2]["alarms"][0]["memory_challenge"] = False
    if change == "side_effect":
        fork["probes"].pop()
    if change == "power":
        data["failover"]["power_removed"] = False
    if change == "order":
        data["runs"].reverse()
    if change == "empty":
        data["failover"]["confirmed"].clear()
    signed = witness(data)
    if change == "receipt":
        data["runs"][1]["storage_end_bytes"] = 1001
    assert analyze(data, signed, SHORT)["verdict"] == "unverified"


def test_sampling_plan_variation_and_separate_peak():
    data = trial()
    assert analyze(data, witness(data))["verdict"] == "unverified"
    assert analyze(data, None, SHORT)["verdict"] == "unverified"
    peak = copy.deepcopy(data["runs"])
    for run in peak:
        run.update(load="peak", start_ms=run["start_ms"] + 900000, id="peak-" + run["id"])
        if run["mode"] == "rolling":
            run["snapshots"].clear()
            run["cadence_ms"] = 20000
            for req in run["requests"]:
                req["reply_ms"] += 15
    data["runs"].extend(peak)
    report = checked(data)
    assert report["verdict"] == "passed"
    assert report["variation"]["peak/rolling"]["p99_ms"] == [120, 120]
    assert report["runs"][5]["points"]["planned"] == 10


def test_unbound_cli_and_malformed_input(tmp_path):
    path = tmp_path / "trial.json"
    for contents in (json.dumps(trial()), '{"bad":1,"bad":2}', "{}"):
        path.write_text(contents)
        result = subprocess.run(
            [sys.executable, Path(__file__).parents[1] / "scripts/hub_performance.py", path],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 2
        assert json.loads(result.stdout)["verdict"] == "unverified"


def test_run_identity_and_equal_timestamps_require_reconciliation():
    data = trial()
    assert analyze(data, witness(data), SHORT, "b" * 40)["verdict"] == "unverified"
    commits = data["failover"]["new_commits"]
    commits.append(dict(commits[0], id="same-time"))
    assert checked(data)["verdict"] == "unverified"


def test_cli_uses_declared_sampling_limits_and_distinguishes_known_breach(tmp_path):
    case = trial()
    trial_path = tmp_path / "trial.json"
    receipt_path = tmp_path / "receipt.json"
    args = [
        sys.executable,
        Path(__file__).parents[1] / "scripts/hub_performance.py",
        trial_path,
        "--receipts",
        receipt_path,
        "--revision",
        case["revision"],
        "--min-first",
        "100",
        "--min-seconds",
        "200",
        "--repeats",
        "1",
    ]
    for code, verdict in enumerate(["passed", "failed"]):
        if code:
            case["runs"][3]["writes"].append(dict(target="queue", result="committed"))
        trial_path.write_text(json.dumps(case))
        receipt_path.write_text(json.dumps(witness(case)))
        result = subprocess.run(args, capture_output=True, text=True)
        assert result.returncode == code
        document = json.loads(result.stdout)
        assert document["verdict"] == verdict
        assert document["sampling"] == vars(SHORT)
