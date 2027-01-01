"""Temporary SDK doubles and read-only archive checks. No provider connection."""

import json
import subprocess
import sys
from copy import deepcopy
from datetime import datetime, timedelta
from statistics import median
from types import SimpleNamespace

import pytest

from scripts import intermission_native as trial
from scripts import intermission_native_sdk as sdk
from scripts import verify_intermission_native as offline

pytest_plugins = ("test_intermission_native",)


@pytest.fixture(scope="module")
def mock_journals():
    return {}


@pytest.fixture
def events(request, small, monkeypatch, mock_journals):
    return make_journal(request, monkeypatch, mock_journals, "baseline")


@pytest.fixture
def comparison(request, small, monkeypatch, mock_journals):
    return make_journal(request, monkeypatch, mock_journals, "comparison")


@pytest.fixture
def stability(request, small, monkeypatch, mock_journals):
    return make_journal(request, monkeypatch, mock_journals, "stability")


@pytest.fixture
def throughput(request, small, monkeypatch, mock_journals):
    return make_journal(request, monkeypatch, mock_journals, "throughput")


@pytest.fixture
def overlap(request, small, monkeypatch, mock_journals):
    return make_journal(request, monkeypatch, mock_journals, "overlap")


@pytest.fixture
def balanced(request, small, monkeypatch, mock_journals):
    return make_journal(request, monkeypatch, mock_journals, "balanced")


@pytest.fixture
def paced(request, paced_lab, monkeypatch, mock_journals):
    monkeypatch.setattr(offline, "MID", sdk.MARKS["mid"])
    monkeypatch.setattr(offline, "LATE", sdk.MARKS["late"])
    return make_journal(request, monkeypatch, mock_journals, "paced")


@pytest.fixture
def window(request, paced_lab, monkeypatch, mock_journals):
    monkeypatch.setattr(offline, "MID", sdk.MARKS["meter"])
    for variant in offline.WINDOW_MARKS:
        monkeypatch.setitem(offline.WINDOW_MARKS, variant, sdk.MARKS[variant])
    return make_journal(request, monkeypatch, mock_journals, "window")


def make_journal(request, monkeypatch, mock_journals, mode):
    # The existing SDK double uses a small real compressor and scripted work
    # times. Isolate the small workload and its synthetic clock to this test.
    mock_journal = mock_journals.get(mode, [])
    for key in ("LOW", "TOTAL", "CUT"):
        monkeypatch.setattr(offline, key, getattr(trial, key))
    if not mock_journal:
        lab = request.getfixturevalue("lab")
        lab.counters.update(MemFree=sdk.GIB, Cached=sdk.GIB, SwapFree=0, pswpin=0, pgmajfault=0)
        now = 1_000_000_000
        work_ns = 2_000_000_000
        if mode == "window":
            # Exercise both sides of 500 ms while keeping the three simulated
            # batches within the same mock host lifetime. No live measurements.
            work_ns = 360_000_000
            rename = lab.client.fs.rename.side_effect

            def scaled_rename(mid, *args, **kwargs):
                rename(mid, *args, **kwargs)
                job, report = lab.jobs[mid]
                report["work_ns"] = job.done * work_ns

            monkeypatch.setattr(lab.client.fs.rename, "side_effect", scaled_rename)

        def tick():
            nonlocal now
            now += 1_000_000
            return now

        def emit(row):
            nonlocal now
            mock_journal.append(dict(row, monotonic_ns=tick(), unix_ns=now + 10**18))
            if row["kind"] == "challenge":
                now += row["request"]["target"] * work_ns
                if row.get("transport") == "sdk_fs":
                    now += int(row["role"].split("-")[0][-2:]) * 50_000_000
                # Simulate a slow finish on three control rounds. Round 2
                # intentionally has an on-time result but no paired win for near.
                if (
                    mode == "window"
                    and row["role"] in ("meter01-low", "meter03-low", "meter04-low")
                    and row["request"]["seq"] == 3
                ):
                    now += 100_000_000
            if (
                row["kind"] == "power_intent"
                and row["action"] == "wake"
                and row["role"] == "control03-urgent"
            ):
                now += 3_000_000_000

        clock = SimpleNamespace(
            monotonic_ns=tick, monotonic=lambda: tick() / 1e9, sleep=lambda _: tick()
        )
        monkeypatch.setattr(trial, "time", clock)
        monkeypatch.setattr(sdk, "time", clock)
        for _ in range(3 if mode in ("balanced", "window") else 1):
            host = sdk.TestHost(emit)
            try:
                host.snapshot("preflight")
                trial.experiment(
                    host,
                    compare_standby=mode == "comparison",
                    stability=mode == "stability",
                    throughput=mode == "throughput",
                    overlap=mode == "overlap",
                    balanced=mode == "balanced",
                    paced=mode == "paced",
                    window=mode == "window",
                )
            finally:
                host.close()
            emit(dict(kind="complete", trial=host.trial))
        mock_journals[mode] = mock_journal
    return deepcopy([e for e in mock_journal if e["trial"] == mock_journal[0]["trial"]])


def find(rows, kind, **fields):
    return next(r for r in rows if r["kind"] == kind and all(r.get(k) == v for k, v in fields.items()))


def test_sdk_journal_round_trip(events, tmp_path):
    path = tmp_path / "mock.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in events))
    summary = offline.verify(offline.load(path))
    assert summary["verified"] and summary["cleanup_verified"]
    assert "stability" not in summary
    assert [arm["replayed_mib"] for arm in summary["arms"]] == [0, 1, 0]
    assert all(a["release"]["physical_memory_evidence"] == "inconclusive" for a in summary["arms"])
    # The isolated, fixed-size production CLI must never pass the miniature journal.
    child = subprocess.run(
        [sys.executable, "-I", "-S", offline.__file__, path], capture_output=True, text=True, timeout=15
    )
    assert child.returncode and "FAIL" in child.stderr and not child.stdout


def test_bundle_cli_cannot_fall_back_to_archive_or_ignore_journal(tmp_path):
    command = [sys.executable, "-I", "-S", offline.__file__, "--bundle", tmp_path]
    for args, code in (([], 1), ([offline.DEFAULT], 2)):
        child = subprocess.run(command + args, capture_output=True, timeout=15)
        assert child.returncode == code and not child.stdout


def test_matched_standby_journal(comparison):
    summary = offline.verify(json.loads(json.dumps(comparison)))
    arms = summary["arms"]
    assert summary["verified"] and summary["cleanup_verified"]
    assert "stability" not in summary
    assert tuple(a["arm"] for a in arms) == trial.COMPARISON
    assert [a["replayed_mib"] for a in arms] == [0, 1, 0] * 2
    for key in ("low_sha256", "urgent_sha256", "low_input_sha256", "urgent_input_sha256"):
        assert len({a[key] for a in arms}) == 1
    for cold, warm in zip(arms[:3], arms[3:], strict=True):
        assert "standby_request_ns" not in cold
        assert warm["standby_request_ns"] < warm["standby_ready_ns"] < warm["low_request_ns"]
        assert warm["total_including_standby_ms"] > warm["standby_prepare_ms"] + warm["total_ms"]
        assert warm["urgent_dispatch_ms"] >= warm["release_confirmed_ms"]


def test_stability_counts_all_results_including_misses(stability):
    report = offline.verify(json.loads(json.dumps(stability)))
    summary = report["stability"]
    assert len(report["arms"]) == 15 and report["cleanup_verified"]
    assert summary["placement_target_ms"] == summary["result_target_ms"] == 2500
    assert summary["p95_method"] == "nearest_rank"
    fast, control = summary["sdk_fs"], summary["exec"]
    assert fast["count"] == fast["placement_successes"] == 12
    assert fast["result_successes"] == 9
    assert fast["late_result_arms"] == ["fast10", "fast11", "fast12"]
    assert fast["late_placement_arms"] == []
    assert control["count"] == 3 and control["placement_successes"] == control["result_successes"] == 2
    assert control["late_placement_arms"] == control["late_result_arms"] == ["control03"]
    for metric in ("result_ms", "placement_ms"):
        values = sorted(a["urgent_" + metric] for a in report["arms"] if a["transport"] == "sdk_fs")
        assert fast[metric] == dict(
            min=values[0], median=(values[5] + values[6]) / 2, p95=values[-1], max=values[-1]
        )
        assert control[metric]["p95"] == control[metric]["max"] > 2500


def test_throughput_observes_host_writes_and_distinct_deadlines(throughput):
    report = offline.verify(json.loads(json.dumps(throughput)))
    assert report["cleanup_verified"] and "stability" not in report
    stats = report["throughput"]
    assert stats["profile"] == "gp3-500"
    assert stats["count"] == stats["placement_successes"] == 12
    assert stats["placement_target_ms"] == 2500 and stats["result_target_ms"] == 2000
    # Synthetic urgent work alone takes two seconds, so every original observation is late.
    assert stats["result_successes"] == 0 and stats["late_result_arms"] == list(trial.THROUGHPUT)
    assert stats["written_mib"] == dict(min=1, median=1, p95=1, max=1)
    for key, field in [
        ("result_ms", "urgent_result_ms"),
        ("placement_ms", "urgent_placement_ms"),
        ("hibernate_ms", "release_transition_ms"),
    ]:
        values = sorted(a[field] for a in report["arms"])
        assert stats[key] == dict(
            min=values[0], median=(values[5] + values[6]) / 2, p95=values[-1], max=values[-1]
        )
    # Check inclusive ns precision with shorter simulated work and a fractional MiB counter.
    for delta, name in enumerate(("io01", "io02")):
        arm = find(throughput, "arm_complete", arm=name)
        reply = find(throughput, "reply", role=name + "-urgent")
        ns = 2_000_000_000 + delta
        reply["report"]["work_ns"] = 1_000_000_000
        reply["observed_ns"] = arm["urgent_result_ns"] = arm["urgent_request_ns"] + ns
        arm.update(urgent_result_ms=ns / 1e6, result_met_target=delta == 0)
    power = find(throughput, "power_verified", role="io12-low", action="hibernate")
    power["io_after"]["written_sectors"] += 1024
    stats = offline.verify(throughput)["throughput"]
    assert stats["result_successes"] == 1 and stats["late_result_arms"] == list(trial.THROUGHPUT[1:])
    assert stats["written_mib"] == dict(min=1, median=1, p95=1.5, max=1.5)


def test_overlap_allows_pending_until_cleanup_and_recovered_capture(overlap):
    report = offline.verify(overlap)
    stats = report["throughput"]
    assert stats["profile"] == "gp3-500-overlap" and stats["count"] == 12
    assert stats["result_target_ms"] == 2000 and stats["placement_target_ms"] == 2500
    assert stats["written_mib"]["median"] == 1 and report["cleanup_verified"]
    assert len([r for r in overlap if r["kind"] == "base_verified" and r["ready"]]) == 12
    find(overlap, "allocated", role="pc01-base")["recovered"] = True
    with pytest.raises(ValueError):
        offline.verify(overlap)  # A recovered allocation cannot attest to the original answer.
    find(overlap, "capture_returned", role="pc01-base")["ready_at_answer"] = None
    find(overlap, "base_observed", role="pc02-base")["ready"] = True
    assert offline.verify(overlap)["recovered_allocations"] == 1


@pytest.mark.parametrize(
    "change",
    [
        "profile",
        "operation",
        "uncertain",
        "regression",
        "machine",
        "point",
        "timing",
        "unready",
        "frozen",
        "leak",
    ],
)
def test_overlap_requires_one_bound_point_per_low_guest(overlap, change):
    captured = find(overlap, "capture_returned", role="pc02-base")
    observed = find(overlap, "base_observed", role="pc02-base")
    verified = find(overlap, "base_verified", role="pc02-base")
    if change == "profile":
        find(overlap, "experiment")["profile"] = "gp3-500"
    elif change == "operation":
        captured["operation_id"] = find(overlap, "initial", role="pc02-low")["operation_id"]
    elif change == "uncertain":
        captured["ready_at_answer"] = None
    elif change == "regression":
        captured["ready_at_answer"], observed["ready"] = True, False
    elif change == "machine":
        captured["machine_id"] = find(overlap, "initial", role="pc02-urgent")["machine_id"]
    elif change == "point":
        observed["point_id"] = find(overlap, "base_observed")["point_id"]
    elif change == "timing":
        i = overlap.index(observed)
        overlap[i - 1], overlap[i] = overlap[i], overlap[i - 1]
    elif change == "unready":
        verified["ready"] = False
    elif change == "frozen":
        verified["frozen_boot"] = find(overlap, "base_verified")["frozen_boot"]
    else:
        overlap.remove(find(overlap, "removed", role="pc02-base"))
    with pytest.raises(ValueError):
        offline.verify(overlap)


@pytest.mark.parametrize(
    "change",
    [
        "profile",
        "target",
        "transport",
        "missing",
        "extra",
        "device",
        "changed_device",
        "regression",
        "between_arms",
        "negative",
        "boolean",
        "before",
        "after",
        "outside",
    ],
)
def test_throughput_rejects_inconsistent_profile_or_io(throughput, change):
    event = find(throughput, "experiment")
    power = find(throughput, "power_verified", role="io02-low", action="hibernate")
    before, after = power["io_before"], power["io_after"]
    if change == "profile":
        event["profile"] = "gp3-125"
    elif change == "target":
        event["result_target_ms"] = 2500
    elif change == "transport":
        del find(throughput, "challenge", role="io01-urgent")["transport"]
    elif change == "missing":
        del power["io_after"]
    elif change == "extra":
        find(throughput, "power_verified", role="io02-urgent", action="hibernate")["io_before"] = before
    elif change == "device":
        before["device"] = after["device"] = "nvme0n1p1"
    elif change == "changed_device":
        before["device"] = after["device"] = "nvme1n1"
    elif change == "regression":
        after["written_sectors"] = before["written_sectors"] - 1
    elif change == "between_arms":
        before["read_sectors"] = 0
    elif change == "negative":
        before["written_sectors"] = -1
    elif change == "boolean":
        after["read_sectors"] = True
    elif change == "before":
        before["monotonic_ns"] = power["start_ns"] + 1
    elif change == "after":
        after["monotonic_ns"] = power["end_ns"] - 1
    else:
        after["monotonic_ns"] = power["monotonic_ns"] + 1
    with pytest.raises(ValueError):
        offline.verify(throughput)


@pytest.mark.parametrize(("delta", "met"), [(0, True), (1, False)])
def test_result_deadline_is_inclusive_to_one_ns(stability, delta, met):
    arm = find(stability, "arm_complete", arm="fast12")
    reply = find(stability, "reply", role="fast12-urgent")
    ns = 2_500_000_000 + delta
    reply["observed_ns"] = arm["urgent_result_ns"] = arm["urgent_request_ns"] + ns
    arm.update(urgent_result_ms=ns / 1e6, result_met_target=met)
    late = offline.verify(stability)["stability"]["sdk_fs"]["late_result_arms"]
    assert ("fast12" not in late) == met
    arm["result_met_target"] = not met
    with pytest.raises(ValueError):
        offline.verify(stability)


@pytest.mark.parametrize(
    "change",
    [
        "order",
        "missing",
        "count",
        "target",
        "transport",
        "no_transport",
        "control",
        "low",
        "late_result",
        "placement_instead_of_result",
        "seed",
    ],
)
def test_stability_requires_exact_schedule_and_transport(stability, change):
    event = find(stability, "experiment")
    arm = find(stability, "arm_complete", arm="fast12")
    if change == "order":
        event["order"] = list(event["order"])
        event["order"][4:6] = reversed(event["order"][4:6])
    elif change == "missing":
        stability.remove(find(stability, "reply", role="fast12-urgent"))
    elif change == "count":
        find(stability, "matched")["arms"] = 12
    elif change == "target":
        event["result_target_ms"] = 3000
    elif change == "transport":
        arm["transport"] = "exec"
    elif change == "no_transport":
        del find(stability, "challenge", role="fast12-urgent")["transport"]
    elif change == "control":
        find(stability, "challenge", role="control03-urgent")["transport"] = "sdk_fs"
    elif change == "low":
        find(stability, "challenge", role="fast02-low")["transport"] = "sdk_fs"
    elif change == "late_result":
        arm["result_met_target"] = arm["placement_met_target"]
    elif change == "placement_instead_of_result":
        arm["urgent_result_ms"] = arm["urgent_placement_ms"]
    else:
        find(stability, "disk_ready", role="fast10-urgent")["copied_from"] = "dsk_other"
    with pytest.raises(ValueError):
        offline.verify(stability)


@pytest.mark.parametrize(
    "field",
    [
        "standby_request_ns",
        "standby_ready_ns",
        "standby_prepare_ms",
        "total_including_standby_ms",
        "urgent_dispatch_ns",
        "urgent_placement_ns",
        "urgent_sha256",
    ],
)
def test_standby_timing_and_output_must_be_derived(comparison, field):
    arm = find(comparison, "arm_complete", arm="warm_hibernate_wake")
    arm[field] = arm["total_ms"] if field == "total_including_standby_ms" else 0
    with pytest.raises(ValueError):
        offline.verify(comparison)


@pytest.mark.parametrize(
    "change",
    [
        "order",
        "count",
        "park",
        "early",
        "occupied",
        "wrong_vm",
        "wrong_operation",
        "new_process",
    ],
)
def test_standby_requires_release_and_original_guest(comparison, change):
    role = "warm_kill_restart-urgent"
    parked = find(comparison, "standby_parked", role=role)
    wake = find(comparison, "power_verified", role=role, action="wake")
    if change == "order":
        find(comparison, "experiment")["order"] = tuple(reversed(trial.COMPARISON))
    elif change == "count":
        find(comparison, "matched")["arms"] = 3
    elif change == "park":
        parked["ready_ns"] = parked["monotonic_ns"] + 1
    elif change == "early":
        wake["start_ns"] = parked["ready_ns"]
    elif change == "occupied":
        request = find(comparison, "urgent_request", role=role)
        released = find(comparison[comparison.index(request) :], "sample", stage="slot_released")
        released["node"]["memory_given"] = sdk.GIB
    elif change == "wrong_vm":
        wake["machine_id"] = find(comparison, "standby_parked")["machine_id"]
    elif change == "wrong_operation":
        parked["operation_id"] = find(comparison, "standby_parked")["operation_id"]
    else:
        find(comparison, "reply", role=role)["report"]["pid"] += 1
    with pytest.raises(ValueError):
        offline.verify(comparison)


@pytest.mark.parametrize(
    ("kind", "path", "value"),
    [
        ("experiment", "guest_sha256", "f" * 64),
        ("challenge", "request.seq", True),
        ("challenge", "request.nonce", "e" * 32),
        ("reply", "report.proof", "c" * 64),
        ("reply", "report.rss_bytes", 0),
        ("reply", "report.answer", "d" * 64),
        ("reply", "report.work_ns", 0),
        ("reply", "report.processed_mib", 0),
        ("reply", "report.input_sha256", "a" * 64),
        ("reply", "report.output_sha256", "b" * 64),
        ("power_verified", "phase", "unknown"),
        ("power_verified", "end_ns", 1),
        ("urgent_request", "provider_admission_attempted", True),
        ("urgent_request", "candidate.remaining_ms", 0),
        ("release_observations", "physical_memory_evidence", "aligned_observations"),
        ("arm_complete", "urgent_result_ms", 0.0),
        ("arm_complete", "release_confirmed_ms", 0.0),
        ("arm_complete", "placement_met_target", True),
        ("arm_complete", "replayed_mib", 1),
        ("removed", "resource_id", "different"),
        ("allocated", "recovered", 1),
        ("cleanup", "remaining.disk", ["unexpected"]),
        ("complete", "trial", "intermission-" + "a" * 32),
    ],
)
def test_tamper(events, kind, path, value):
    obj = find(events, kind)
    *keys, field = path.split(".")
    for key in keys:
        obj = obj[key]
    assert (type(obj[field]), obj[field]) != (type(value), value)
    obj[field] = value
    with pytest.raises(ValueError):
        offline.verify(events)


def test_cold_restart_cannot_reuse_process(events):
    first, second = [
        e["report"] for e in events if e["kind"] == "initial" and e["role"] == "kill_restart-low"
    ]
    second["incarnation"] = first["incarnation"]
    with pytest.raises(ValueError):
        offline.verify(events)


def test_wake_requires_same_pid_and_stream(events):
    after = [e["report"] for e in events if e["kind"] == "reply" and e["role"] == "hibernate_wake-low"][
        1
    ]
    after["pid"] += 1
    with pytest.raises(ValueError):
        offline.verify(events)


def test_reject_early_admission(events):
    release = find(events, "sample", stage="slot_released")
    release["node"]["memory_given"] = sdk.GIB
    with pytest.raises(ValueError):
        offline.verify(events)


def test_no_missing_or_repeated_transition(events):
    wake = find(events, "power_verified", action="wake")
    for damaged in (events[:-1], events + [events[-1]], [e for e in events if e is not wake]):
        with pytest.raises(ValueError):
            offline.verify(damaged)


@pytest.mark.parametrize(
    "bad", ['{"kind":"complete","kind":"complete"}', '{"x":NaN}', '{"time":1e9999}', "\n"]
)
def test_invalid_jsonl(tmp_path, bad):
    path = tmp_path / "corrupt.jsonl"
    path.write_text(bad)
    with pytest.raises(ValueError):
        offline.load(path)


def test_same_false_output_across_all_arms_still_fails(events):
    # Updating the reply and every summary together cannot replace the stream check.
    for row in events:
        if row["kind"] == "arm_complete":
            row["urgent_sha256"] = "a" * 64
        if row["kind"] == "reply" and row["report"]["role"] == "urgent":
            report = row["report"]
            report["output_sha256"] = "a" * 64
            report["answer"] = offline.digest(
                bytes.fromhex(
                    report["nonce"] + report["proof"] + report["input_sha256"] + report["output_sha256"]
                )
            )
    with pytest.raises(ValueError):
        offline.verify(events)


def test_counters_corroborate_release_only_after_alignment(events):
    final = find(events, "sample", stage="slot_released")
    # An early stale accounting observation does not invalidate a later aligned one.
    i = events.index(final)
    stale = deepcopy(final)
    for k in ("monotonic_ns", "unix_ns"):
        stale[k] = (events[i - 1][k] + final[k]) // 2
    stale["node"]["memory_given"] = sdk.GIB
    events.insert(i, stale)
    final["node"]["memory_in_use"] -= 1 << 20
    final["host"]["MemAvailable"] += 1 << 20
    for entry in (find(events, "release_observations"), find(events, "arm_complete")["release"]):
        entry["delta_bytes"].update(memory_in_use=-(1 << 20), MemAvailable=1 << 20)
        entry["physical_memory_evidence"] = "aligned_observations"
    assert (
        offline.verify(events)["arms"][0]["release"]["physical_memory_evidence"]
        == "aligned_observations"
    )
    final["host"]["oom_kill"] += 1
    with pytest.raises(ValueError):
        offline.verify(events)


@pytest.mark.parametrize("change", ["volume", "charge", "window", "orphan", "approval", "summary"])
def test_native_bundle_rejects_inconsistent_side_records(tmp_path, change):
    folder = offline.DEFAULT.parent
    journal = offline.load()
    summary = json.loads((folder / "summary.json").read_bytes())
    for path in folder.glob("*.json"):
        (tmp_path / path.name).write_bytes(path.read_bytes())
    assert offline.verify_bundle(tmp_path, journal, summary)["inventory_rechecked"]
    filename, field, value = {
        "volume": ("ec2", "remaining", {"volumes": 1}),
        "charge": ("ec2", "settled_charge_usd", 0),
        "window": ("ec2", "launch", "2027-01-01T00:00:00+00:00"),
        "orphan": ("recheck", "instance_address_detached", False),
        "approval": ("ec2", "cap_usd", 1),
        "summary": ("summary", "arms", []),
    }[change]
    path = tmp_path / (filename + ".json")
    data = json.loads(path.read_bytes())
    data[field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        offline.verify_bundle(tmp_path, journal, summary)


def provision_gp3(ec2):
    ec2.update(gp3_throughput_mib_s=500, gp3_iops=3000)
    ec2["rates"]["gp3_throughput"] = dict(
        sku="SQUFRQX4K92S4SBB",
        usd=0.04,
        unit="MiBps-mo",
        listed_usd=40.96,
        listed_unit="GiBps-mo",
        since=ec2["rates"]["gp3"]["since"],
    )
    hourly = 0.1785 + 0.005 + (80 * 0.08 + 375 * 40.96 / 1024) / 720
    return round(hourly * ec2["elapsed_s"] / 3600, 6)


@pytest.mark.parametrize("mode", ["throughput", "overlap"])
def test_throughput_bundle_requires_provisioning_and_incremental_cost(request, mode, tmp_path):
    # Test-only copies. Keep the archive itself unchanged and use the miniature journal.
    throughput = request.getfixturevalue(mode)
    records = {p.name: json.loads(p.read_bytes()) for p in offline.DEFAULT.parent.glob("*.json")}
    ec2 = records["ec2.json"]
    base = int(datetime.fromisoformat(ec2["launch"]).timestamp() * 1e9)
    for row in throughput:
        row["unix_ns"] = base + row["monotonic_ns"]
    report = offline.verify(throughput)
    records["summary.json"].update(trial=report["trial"], arms=report["arms"])
    for key in ("read1.json", "read2.json"):
        records[key]["observations"]["worker_id"] = throughput[0]["worker_id"]
    for name, obj in records.items():
        (tmp_path / name).write_text(json.dumps(obj))

    def verify():
        (tmp_path / "ec2.json").write_text(json.dumps(ec2))
        return offline.verify_bundle(tmp_path, throughput, report)

    with pytest.raises(ValueError):
        verify()
    estimate = provision_gp3(ec2)
    price = ec2["rates"]["gp3_throughput"]
    with pytest.raises(ValueError):
        verify()  # Old estimate omits 375 MiB/s.
    ec2["estimated_compute_ipv4_gp3_usd"] = estimate
    assert verify()["inventory_rechecked"]
    for obj, key, value in [
        (ec2, "gp3_iops", 4000),
        (ec2, "gp3_throughput_mib_s", 125),
        (price, "listed_usd", 0.04),
        (price, "unit", "GiBps-mo"),
    ]:
        old = obj[key]
        obj[key] = value
        with pytest.raises(ValueError):
            verify()
        obj[key] = old


@pytest.mark.parametrize("fault", ["missing", "changed", "count"])
def test_overlap_probe_required_and_bound(overlap, fault):
    probe = find(overlap, "base_responsive", role="pc01-base")
    if fault == "missing":
        overlap.remove(probe)
    elif fault == "count":
        probe["phase_conflicts"] = -1
    else:
        probe["report"] = dict(probe["report"], seq=2)
    with pytest.raises(ValueError):
        offline.verify(overlap)


def test_balanced_quartets_and_half_second_boundary(balanced):
    report = offline.verify(balanced)
    stats = report["balanced"]
    assert stats["result_target_ms"] == 500 and stats["placement_target_ms"] == 2500
    assert tuple(a["arm"] for a in report["arms"]) == trial.BALANCED
    for variant in ("early", "direct", "base", "both"):
        group = stats[variant]
        assert group["count"] == group["placement_successes"] == 4
        assert group["result_successes"] == 0
        assert group["late_result_arms"] == [f"{variant}{i:02}" for i in range(1, 5)]
        assert group["written_mib"]["median"] == 1
        assert group["total_including_standby_ms"]["min"] > group["result_ms"]["max"]
        arms = [a for a in report["arms"] if a["arm"].startswith(variant)]
        assert (
            group["before_demand_ms"]["median"]
            == median(a["urgent_request_ns"] - a["standby_request_ns"] for a in arms) / 1e6
        )
        assert (
            group["after_urgent_result_ms"]["median"]
            == median(a["low_result_ns"] - a["urgent_result_ns"] for a in arms) / 1e6
        )
    for delta, name in enumerate(("both01", "both02")):
        arm = find(balanced, "arm_complete", arm=name)
        reply = find(balanced, "reply", role=name + "-urgent")
        ns = 500_000_000 + delta
        reply["report"]["work_ns"] = 100_000_000
        reply["observed_ns"] = arm["urgent_result_ns"] = arm["urgent_request_ns"] + ns
        arm.update(urgent_result_ms=ns / 1e6, result_met_target=delta == 0)
    assert offline.verify(balanced)["balanced"]["both"]["late_result_arms"] == [
        "both02",
        "both03",
        "both04",
    ]


@pytest.mark.parametrize(
    "change",
    ["missing", "order", "target", "pair", "transport", "probe", "low", "wake", "exec", "urgent"],
)
def test_balanced_requires_exact_pairing_and_transports(balanced, change):
    event = find(balanced, "experiment")
    if change == "missing":
        balanced.remove(find(balanced, "arm_complete", arm="base04"))
    elif change == "order":
        event["order"] = sorted(event["order"])
    elif change == "target":
        event["result_target_ms"] = 2000
    elif change == "pair":
        find(balanced, "base_responsive", role="both03-base")["machine_id"] = find(
            balanced, "initial", role="early03-low"
        )["machine_id"]
    elif change == "transport":
        find(balanced, "arm_complete", arm="direct04")["low_transport"] = "exec"
    elif change == "probe":
        del find(balanced, "base_responsive", role="both02-base")["transport"]
    elif change == "low":
        del find(balanced, "challenge", role="direct01-low")["transport"]
    elif change == "wake":
        prompts = [r for r in balanced if r["kind"] == "challenge" and r["role"] == "both02-low"]
        del prompts[1]["transport"]
    elif change == "exec":
        find(balanced, "challenge", role="early01-low")["transport"] = "sdk_fs"
    else:
        del find(balanced, "challenge", role="base03-urgent")["transport"]
    with pytest.raises(ValueError):
        offline.verify(balanced)


@pytest.fixture
def series(tmp_path, balanced, mock_journals):
    return write_series(tmp_path, mock_journals["balanced"])


def write_series(tmp_path, journals, *, window=False):
    # The SDK double produced three independent trials sharing one synthetic host.
    rows = deepcopy(journals)
    folder = offline.DEFAULT.parent
    records = {p.name: json.loads(p.read_bytes()) for p in folder.glob("*.json")}
    ec2 = records["ec2.json"]
    launch = datetime.fromisoformat(ec2["launch"])
    for event in rows:
        event["unix_ns"] = int(launch.timestamp() * 1e9) + event["monotonic_ns"]
    end = launch + timedelta(seconds=900)
    ec2.update(
        termination_requested=(end - timedelta(seconds=20)).isoformat(),
        verified=end.isoformat(),
        elapsed_s=900.0,
    )
    ec2["credits_after"]["checked"] = records["recheck.json"]["checked"] = end.isoformat()
    ec2["estimated_compute_ipv4_gp3_usd"] = provision_gp3(ec2)
    for key in ("read1.json", "read2.json"):
        records[key]["observations"]["worker_id"] = rows[0]["worker_id"]
    for index, tid in enumerate(dict.fromkeys(r["trial"] for r in rows), 1):
        directory = tmp_path / f"batch{index}"
        directory.mkdir()
        events = [r for r in rows if r["trial"] == tid]
        records["summary.json"].update(trial=tid, arms=offline.verify(events)["arms"])
        (directory / "trial.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        for name, obj in records.items():
            (directory / name).write_text(json.dumps(obj))
        for name in ("host.txt", "sources.txt"):
            (directory / name).write_bytes((folder / name).read_bytes())
        if window:
            sources = [
                *offline.GUEST.parent.glob("intermission_native*.py"),
                offline.GUEST_V1,
                offline.GUEST_V2,
            ]
            (directory / "sources.txt").write_text(
                "".join(
                    f"{offline.digest(p.read_bytes())}  {p.relative_to(offline.GUEST.parents[1])}\n"
                    for p in sorted(sources)
                )
            )
    return tmp_path


def test_balanced_series_pairs_by_round_and_counts_one_host(series):
    result = offline.verify_series(series)
    assert result["verified"] and result["cleanup_verified"]
    assert len(result["batches"]) == 3 and result["archive"]["host_elapsed_s"] == 900.0
    durations = {key: [] for key in ("base", "both", "early", "direct")}
    for batch in sorted(series.iterdir()):
        arms = json.loads((batch / "summary.json").read_bytes())["arms"]
        for arm in sorted(arms, key=lambda a: a["arm"]):
            durations[arm["arm"][:-2]].append(arm["total_including_standby_ms"])
    for name, group in durations.items():
        stats = result["balanced"][name]
        assert stats["count"] == len(stats["late_result_arms"]) == 12
        assert len(set(stats["late_result_arms"])) == 12
        for ref in ("base", "early", "direct"):
            comparison = stats["total_including_standby_vs"][ref]
            deltas = [t - r for t, r in zip(group, durations[ref], strict=True)]
            assert comparison["pairs"] == 12
            assert comparison["median_delta_ms"] == pytest.approx(median(group) - median(durations[ref]))
            assert comparison["paired_median_delta_ms"] == pytest.approx(median(deltas))
            assert comparison["pairs_faster"] == sum(d < 0 for d in deltas)


@pytest.mark.parametrize("change", ["duplicate", "clock", "source", "host", "count", "extra", "guest"])
def test_series_rejects_duplicate_or_unmatched_batches(series, change):
    first, second = series / "batch1", series / "batch2"
    if change == "duplicate":
        for name in ("trial.jsonl", "summary.json"):
            (second / name).write_bytes((first / name).read_bytes())
    elif change == "clock":
        path = second / "trial.jsonl"
        rows = offline.load(path)
        rows[0]["unix_ns"] = offline.load(first / "trial.jsonl")[-1]["unix_ns"]
        path.write_text("".join(json.dumps(e) + "\n" for e in rows))
    elif change == "count":
        (series / "batch3").rename(series / "missing")
    elif change == "extra":
        (series / "batch4").mkdir()
    elif change == "guest":
        for path in series.glob("batch*/sources.txt"):
            path.write_text(path.read_text().replace("intermission_native_guest", "unknown"))
    else:
        path = second / ("sources.txt" if change == "source" else "host.txt")
        path.write_bytes(path.read_bytes() + b"\nchanged")
    with pytest.raises(ValueError):
        offline.verify_series(series)


def test_paced_complete_verified(paced):
    report = offline.verify(paced)
    assert report["verified"] and report["cleanup_verified"]
    assert tuple(a["arm"] for a in report["arms"]) == trial.PACED
    for name in ("mid", "late", "meter", "direct"):
        group = report["paced"][name]
        assert group["count"] == 4
        for ref in ("direct", "meter"):
            assert group["total_including_standby_vs"][ref]["pairs"] == 4


@pytest.mark.parametrize(
    "change",
    [
        "guest",
        "digest",
        "nonce",
        "owner",
        "mark",
        "missing",
        "duplicate",
        "reordered",
        "clock",
        "transport",
    ],
)
def test_paced_marker_is_bound_to_one_running_challenge(paced, change):
    progress = find(paced, "progress", role="mid01-low")
    captured = find(paced, "capture_returned", role="mid01-base")
    if change == "guest":
        event = find(paced, "experiment")
        event["paced_guest_sha256"] = event["guest_sha256"]
    elif change == "digest":
        progress["marker"]["input_sha256"] = "0" * 64
    elif change == "nonce":
        progress["marker"]["nonce"] = find(paced, "progress", role="late01-low")["marker"]["nonce"]
    elif change == "owner":
        progress["machine_id"] = find(paced, "initial", role="mid01-urgent")["machine_id"]
    elif change == "mark":
        progress["marker"]["processed_mib"] = offline.LATE
    elif change == "missing":
        paced.remove(progress)
    elif change == "duplicate":
        paced.insert(paced.index(progress), progress.copy())
    elif change == "reordered":
        paced.remove(progress)
        paced.insert(paced.index(captured) + 1, progress)
    elif change == "clock":
        find(paced, "reply", role="mid01-low")["observed_ns"] = captured["monotonic_ns"] - 1
    else:
        del find(paced, "initial", role="meter01-urgent")["transport"]
    with pytest.raises(ValueError):
        offline.verify(paced)


def test_window_series_joint_success_uses_same_batch_and_round(window, mock_journals, tmp_path):
    single = offline.verify(window)
    assert tuple(arm["arm"] for arm in single["arms"]) == trial.WINDOW
    assert single["window"]["profile"] == "gp3-500-window"
    assert single["window"]["result_target_ms"] == 500
    folder = write_series(tmp_path, mock_journals["window"], window=True)
    report = offline.verify_series(folder)
    assert report["verified"] and len(report["batches"]) == 3
    groups = report["window"]
    summaries = [json.loads(p.read_bytes())["arms"] for p in sorted(folder.glob("batch*/summary.json"))]
    for variant in ("meter", "plain", "near", "edge"):
        stats = groups[variant]
        assert stats["count"] == 12 and 0 < stats["result_successes"] < 12
        for ref in ("meter", "plain"):
            comparisons = stats["total_including_standby_vs"][ref]
            wins = 0
            for batch in summaries:
                arms = {a["arm"]: a for a in batch}
                for n in range(1, 5):
                    subject = arms[f"{variant}{n:02}"]
                    control = arms[f"{ref}{n:02}"]
                    wins += (
                        subject["urgent_result_ms"] <= 500
                        and subject["total_including_standby_ms"] < control["total_including_standby_ms"]
                    )
            assert comparisons["pairs"] == 12 and comparisons["simultaneous_wins"] == wins
    paired = groups["near"]["total_including_standby_vs"]["meter"]
    assert (
        0 < paired["simultaneous_wins"] < min(paired["pairs_faster"], groups["near"]["result_successes"])
    )
    for manifest in folder.glob("batch*/sources.txt"):
        manifest.write_text(manifest.read_text().replace("guest-v2.py", "unknown.py"))
    with pytest.raises(ValueError):
        offline.verify_series(folder)


@pytest.mark.parametrize(
    "change",
    [
        "fingerprint",
        "prior",
        "mark",
        "control",
        "startup",
        "poll",
        "transport",
        "missing_capture",
        "extra_capture",
        "profile",
        "order",
    ],
)
def test_window_requires_exact_variants(window, change):
    event = find(window, "experiment")
    if change == "fingerprint":
        event["window_guest_sha256"] = event["paced_guest_sha256"]
    elif change == "prior":
        del event["paced_guest_sha256"]
    elif change == "mark":
        find(window, "progress", role="near03-low")["marker"]["processed_mib"] = sdk.MARKS["edge"]
    elif change == "control":
        find(window, "initial", role="meter02-urgent")["startup"] = "python_no_site"
    elif change == "startup":
        del find(window, "initial", role="edge01-low")["startup"]
    elif change == "poll":
        find(window, "initial", role="plain01-urgent")["polling"] = "fixed"
    elif change == "transport":
        del find(window, "initial", role="near02-urgent")["transport"]
    elif change == "missing_capture":
        window.remove(find(window, "capture_returned", role="edge04-base"))
    elif change == "extra_capture":
        i = window.index(find(window, "progress", role="plain01-low"))
        window.insert(i + 1, find(window, "capture_returned", role="edge01-base"))
    elif change == "profile":
        event["profile"] = "gp3-500-paced"
    else:
        event["order"] = sorted(event["order"])
    with pytest.raises(ValueError):
        offline.verify(window)
