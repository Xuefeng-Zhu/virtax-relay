"""Offline SDK autospecs and real guest stream logic. No sockets or infrastructure."""

import json
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import Mock, create_autospec

import pytest
import virtax
from virtax._sync.cluster import Cluster
from virtax._sync.disk import Disks
from virtax._sync.fs import Fs
from virtax._sync.machine import Machines
from virtax._sync.point import Points

from scripts import intermission_native as trial
from scripts import intermission_native_guest as guest
from scripts import intermission_native_sdk as sdk
from scripts import resident_native
from server.native import NativeProvider
from server.provider import Pending, ReviewRequired

GIB = sdk.GIB


@pytest.fixture
def small(monkeypatch):
    # Same deterministic compressor with small inputs for unit tests. Only the guest's
    # Linux RSS reading and elapsed time are scripted. No mock timing goes into results.
    monkeypatch.setattr(guest, "rss_bytes", lambda: 16 * guest.MIB)
    for m in (guest, trial):
        monkeypatch.setattr(m, "LOW", 2)
        monkeypatch.setattr(m, "CUT", 1)
        monkeypatch.setattr(m, "TOTAL", 4)


@pytest.fixture
def lab(monkeypatch, small):
    monkeypatch.setattr(sdk, "ACCOUNTING_GRACE", 0)
    provider = object.__new__(NativeProvider)
    provider._local = "127.0.0.1"
    provider.endpoint = "one-server:unit-only@" + provider._local
    client = provider.client = NS(close=Mock())
    for key, cls in (
        ("fs", Fs),
        ("machine", Machines),
        ("disk", Disks),
        ("point", Points),
        ("cluster", Cluster),
    ):
        setattr(client, key, create_autospec(cls, instance=True, spec_set=True))
    node = NS(
        kind="worker",
        name="worker",
        at="127.0.0.2",
        membership="serving",
        health="alive",
        placement="included",
        held=None,
        cpus=4,
        memory_total=8 * GIB,
        memory_in_use=GIB,
        memory_given=0,
        memory_reclaimable=0,
        memory_put_away=0,
        put_away_room=0,
        overcommit=2,
        pool_free=20 * GIB,
        disk=24 * GIB,
        disk_used=2 * GIB,
    )
    client.cluster.nodes.return_value = NS(
        leader="control", controls=[NS(name="control", at=provider._local)], members=[node]
    )
    client.cluster.pool.return_value = NS(volumes=[NS(size=40 * GIB, used=GIB)], reserve=GIB)
    disks, machines, jobs = {}, {}, {}
    counters = dict(MemTotal=8 * GIB, MemAvailable=6 * GIB, oom_kill=0, pswpout=0)

    def observe_device():
        i = next(samples)
        return dict(
            device="nvme0n1",
            monotonic_ns=sdk.time.monotonic_ns(),
            read_sectors=10 + i,
            written_sectors=i * 2048,
        )

    samples = iter(range(100))
    monkeypatch.setattr(sdk, "device_counters", observe_device)
    monkeypatch.setattr(sdk, "host_counters", lambda: counters.copy())
    monkeypatch.setattr(sdk, "_require_local_address", lambda address: None)
    monkeypatch.setattr(sdk, "check_host", lambda: None)
    monkeypatch.setattr(trial, "check_host", lambda: None)
    monkeypatch.setenv("RELAY_ONE_SERVER_ID", "unit-only")
    monkeypatch.setenv("VIRTAX_API_KEY", "DO-NOT-EXPOSE")
    monkeypatch.setattr(resident_native, "NativeProvider", lambda: provider)
    ids = iter(range(320))

    def inventory(collection):
        def read(*, labels=None, frozen=None, unused=None):
            return [
                obj
                for obj in collection.values()
                if (not labels or labels.items() <= obj.labels.items())
                and (frozen is None or obj.frozen == frozen)
                and (not unused or all(m.shape.devices[0].disk != obj.id for m in machines.values()))
            ]

        return read

    def getter(collection, missing):
        def read(oid):
            if oid not in collection:
                raise virtax.Missing(missing(oid), "absent")
            return collection[oid]

        return read

    for api, items, missing in (
        (client.disk, disks, virtax.NoSuchDisk),
        (client.machine, machines, virtax.NoSuchMachine),
    ):
        api.get.side_effect = getter(items, missing)
        api.list.side_effect = inventory(items)
    points = {}

    def capture(mid, *, labels, tags, wait):
        assert not wait and tags == [sdk.TAG] and machines[mid].job == "low"
        assert machines[mid].on
        if machines[mid].mark:
            # The synchronous double buffers progress ahead of the first final report.
            assert mid not in markers and jobs[mid][0].done == trial.CUT
        else:
            assert jobs[mid][0].done == 0
        frozen = NS(id=f"dsk_{next(ids)}", frozen=True, labels={}, name="boot")
        disks[frozen.id] = frozen
        pt = NS(
            id=f"pnt_{next(ids)}",
            of=mid,
            ready=False,
            failed=None,
            doubtful=None,
            labels=labels.copy(),
            tags=tuple(tags),
            disks=[NS(name="boot", disk=frozen.id)],
        )
        points[pt.id] = pt
        return pt

    def remove_point(pid):
        pt = points.pop(pid)
        disks.pop(pt.disks[0].disk)
        return pid

    client.point.list.side_effect = inventory(points)
    client.point.get.side_effect = getter(points, virtax.NoSuchPoint)
    client.point.remove.side_effect = remove_point
    client.machine.capture.side_effect = capture

    def create_disk(origin, *, labels, tags):
        assert origin == sdk.IMAGE or origin in disks
        obj = NS(
            id=f"dsk_{next(ids)}",
            labels=labels.copy(),
            tags=tuple(tags),
            frozen=False,
            ready=True,
            failed=None,
            doubtful=None,
            lost=None,
            architecture="x86-64",
        )
        disks[obj.id] = obj
        return obj

    def phase(mid, action):
        vm = machines[mid]
        vm.phase = vm.wanted = {"hibernate": "hibernated", "stop": "stopped"}.get(action, "running")
        if vm.phase == "running":
            assert not any(m.on for m in machines.values())
            vm.on = node.name
            if action == "start":
                job = guest.Compressor(vm.labels["relay-run"], vm.job)
                jobs[mid] = job, job.report()
        else:
            vm.on = None
            if action == "stop":
                jobs.pop(mid)
        if action == "hibernate":
            for pt in points.values():
                if pt.of == mid:
                    pt.ready = True
        node.memory_given = sum(m.shape.memory for m in machines.values() if m.on)

    def create_vm(start, *, cpus, memory, command, args, on, labels, tags, when_it_ends):
        mode = labels["relay-kind"].split("-")[0][:-2]
        window = mode in ("plain", "near", "edge")
        source = sdk.WINDOW_SOURCE if window else sdk.PACED_SOURCE if mode in sdk.MARKS else sdk.SOURCE
        assert command == [sdk.PYTHON] and args[:4] == [
            "-uS" if window else "-u",
            "-c",
            source,
            labels["relay-run"],
        ]
        mark = sdk.MARKS[mode] if mode in sdk.MARKS and args[4] == "low" else 0
        assert args[5:] == ([str(mark)] if mode in sdk.MARKS else [])
        assert on == node.name and when_it_ends == "stop"
        assert isinstance(start, virtax.FromOci) and start.disk in disks
        assert tags == [sdk.TAG] and "DO-NOT-EXPOSE" not in repr(args)
        vm = NS(
            id=f"mch_{next(ids)}",
            job=args[4],
            mark=mark,
            labels=labels.copy(),
            tags=tuple(tags),
            on=None,
            called_off=None,
            arriving=None,
            moving=None,
            shape=NS(
                cpus=cpus,
                memory=memory,
                kind="oci",
                devices=[virtax.BlockDevice(name="boot", disk=start.disk)],
            ),
        )
        machines[vm.id] = vm
        phase(vm.id, "start")
        return vm

    def execute(host, script, payload=None):
        assert "/tmp/intermission/" in script
        mid = host.active["machine_id"]
        job, report = jobs[mid]
        if payload is not None:
            report = job.advance(json.loads(payload))
            report["work_ns"] = job.done * 2_000_000_000
            jobs[mid] = job, report
            return 0, b""
        return 0, json.dumps(report).encode()

    staged, markers = {}, {}

    def write(mid, path, payload, *, mode, size):
        assert machines[mid].on and mode == 0o600 and size == len(payload)
        assert path == "/tmp/intermission/." + json.loads(payload)["nonce"]
        assert (mid, path) not in staged
        staged[mid, path] = payload

    def rename(mid, path, dest, *, overwrite):
        assert not overwrite and dest == "/tmp/intermission/input.json"
        job, _ = jobs[mid]
        report = job.advance(
            json.loads(staged.pop((mid, path))),
            mark=machines[mid].mark,
            publish=lambda marker: markers.__setitem__(mid, marker),
        )
        report["work_ns"] = job.done * 2_000_000_000
        jobs[mid] = job, report

    def read(mid, path, *, length):
        assert path == "/tmp/intermission/status.json" and length == 4097
        data = json.dumps(markers.pop(mid, jobs[mid][1])).encode()
        entry = virtax.Entry(
            name=b"status.json",
            path=path.encode(),
            type="file",
            target="file",
            size=len(data),
            mode=0o600,
            modified=datetime.now(timezone.utc),
            uid=0,
            gid=0,
            symlink=None,
        )
        return nullcontext(
            iter(
                (
                    entry,
                    virtax.Chunk(bytes=data[:7]),
                    virtax.Chunk(bytes=data[7:]),
                    virtax.Sent(sent=len(data)),
                )
            )
        )

    client.fs.write.side_effect = write
    client.fs.rename.side_effect = rename
    client.fs.read.side_effect = read
    monkeypatch.setattr(resident_native.Native, "_exec", execute)
    client.disk.from_image.side_effect = client.disk.copy.side_effect = create_disk
    client.machine.create.side_effect = create_vm
    client.machine.stop.side_effect = lambda mid, force: phase(mid, "stop") if force else pytest.fail()
    client.machine.start.side_effect = lambda mid: phase(mid, "start")
    client.machine.wake.side_effect = lambda mid: phase(mid, "wake")
    client.machine.hibernate.side_effect = lambda mid: phase(mid, "hibernate")
    client.machine.remove.side_effect = lambda mid: NS(left=(machines.pop(mid).shape.devices[0].disk,))
    client.disk.remove.side_effect = lambda did: disks.pop(did).id
    return NS(
        node=node,
        client=client,
        machines=machines,
        disks=disks,
        jobs=jobs,
        counters=counters,
        points=points,
        markers=markers,
    )


def test_cli_readonly_refuses_nonlinux_before_sdk(monkeypatch, capsys):
    monkeypatch.setattr(sdk.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(resident_native, "NativeProvider", lambda: pytest.fail())
    assert trial.main(["preflight"]) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "requires_linux_one_server"
    with pytest.raises(SystemExit):
        trial.main([])


def test_read_only_and_explicit_installation(lab, tmp_path, capsys):
    assert trial.main(["preflight"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ready"
    output = tmp_path / "old.jsonl"
    cmd = ["run", "--output", str(output), "--confirm-installation"]
    assert trial.main(cmd + ["other"]) == 2 and not output.exists()
    output.write_text("keep")
    assert trial.main(cmd + ["unit-only"]) == 2 and output.read_text() == "keep"
    lab.client.disk.from_image.assert_not_called()
    lab.client.machine.create.assert_not_called()


@pytest.mark.parametrize("fault", ["excluded", "no_ram", "disk_full", "foreign", "wrong_given"])
def test_block_without_any_mutation(lab, fault):
    if fault == "excluded":
        lab.node.placement = "excluded"
    if fault == "no_ram":
        lab.counters["MemAvailable"] = 3 * GIB - 1
    if fault == "disk_full":
        lab.node.disk_used = lab.node.disk - GIB
    if fault == "foreign":
        lab.machines["other"] = NS(id="other", labels={})
    if fault == "wrong_given":
        lab.node.memory_given = GIB
    assert trial.main(["preflight"]) == 2
    lab.client.disk.from_image.assert_not_called()
    lab.client.machine.stop.assert_not_called()
    lab.client.machine.remove.assert_not_called()


def test_full_entrypoint_and_matched_arms(lab, tmp_path, capsys):
    output = tmp_path / "test.jsonl"
    code = trial.main(["run", "--confirm-installation", "unit-only", "--output", str(output)])
    status = json.loads(capsys.readouterr().out)
    assert code == 0, status
    assert [a["arm"] for a in status["arms"]] == list(trial.ARMS)
    assert [a["replayed_mib"] for a in status["arms"]] == [0, 1, 0]
    for a in status["arms"]:
        assert 0 < a["urgent_dispatch_ms"] <= a["urgent_placement_ms"] < a["urgent_result_ms"]
        assert a["urgent_result_ms"] <= a["both_after_request_ms"] < a["total_ms"]
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert "DO-NOT-EXPOSE" not in output.read_text()
    assert [r["kind"] for r in rows[-3:]] == ["sample", "cleanup", "complete"]
    release = status["arms"][2]["release"]
    assert release["delta_bytes"] == {"memory_given": -GIB, "memory_in_use": 0, "MemAvailable": 0}
    assert release["physical_memory_evidence"] == "inconclusive"
    assert rows[-2]["verified"] and rows[-2]["issues"] == []
    assert len({r["report"]["nonce"] for r in rows if r["kind"] == "reply"}) == 11
    assert (
        sum(
            r["kind"] == "urgent_request"
            and r["kind_of_limit"] == "policy_cap"
            and not r["provider_admission_attempted"]
            for r in rows
        )
        == 3
    )
    assert not any(r["kind"] == "provider_refusal" for r in rows)
    assert lab.client.disk.from_image.call_count == 1 and lab.client.disk.copy.call_count == 6
    assert lab.client.machine.create.call_count == 6 and not lab.machines and not lab.disks
    lab.client.machine.wake.assert_called_once()
    lab.client.machine.start.assert_called_once()


@pytest.mark.parametrize(
    "path", ["machine.create", "machine.hibernate", "machine.wake", "machine.remove", "disk.remove"]
)
def test_lost_provider_reply_is_observed_without_resending(lab, path):
    group, name = path.split(".")
    call = getattr(getattr(lab.client, group), name)
    real = call.side_effect

    def lost(*args, **kwargs):
        real(*args, **kwargs)
        raise virtax.Unavailable(virtax.ConnectionLost(), "DO-NOT-EXPOSE")

    call.side_effect = lost
    rows = []
    host = sdk.TestHost(rows.append)
    trial.arm(host, host.disk("seed"), "hibernate_wake")
    host.close()
    assert rows[-1]["verified"]
    assert call.call_count == {"machine.create": 2, "machine.remove": 2, "disk.remove": 3}.get(path, 1)
    assert any(r.get("lost_reply") or r.get("recovered") for r in rows)


def test_unconfirmed_allocation_blocks_retry_and_release(lab, monkeypatch):
    host = sdk.TestHost(lambda event: None)
    item = host.disk("low")
    monkeypatch.setattr(resident_native, "poll", lambda fn, seconds=0: fn())
    monkeypatch.setattr(sdk, "poll", lambda fn, seconds=0: fn())
    lab.client.machine.create.side_effect = virtax.Unavailable(virtax.ConnectionLost(), "unconfirmed")
    with pytest.raises(Pending):
        host.boot(item, "low")
    with pytest.raises(ReviewRequired):
        host.boot(item, "low")
    with pytest.raises(ReviewRequired, match="manual_cleanup"):
        host.close()
    lab.client.machine.create.assert_called_once()
    lab.client.disk.remove.assert_not_called()


def test_refuses_to_stop_an_untagged_vm(lab):
    host = sdk.TestHost(lambda event: None)
    item = host.disk("low")
    host.boot(item, "low")
    lab.machines[item["machine_id"]].tags = ()
    with pytest.raises(ReviewRequired):
        host.power(item, "hibernate")
    with pytest.raises(ReviewRequired):
        host.close()
    lab.client.machine.hibernate.assert_not_called()
    lab.client.machine.stop.assert_not_called()
    lab.client.machine.remove.assert_not_called()
    lab.client.disk.remove.assert_not_called()


def test_real_no_room_is_a_separate_failure(lab):
    rows = []
    host = sdk.TestHost(rows.append)
    lab.client.machine.create.side_effect = virtax.Exhausted(virtax.NoRoom("DO-NOT-EXPOSE", ()), "no")
    with pytest.raises(ReviewRequired):
        host.boot(host.disk("low"), "low")
    host.close()
    assert [r["failure"] for r in rows if r["kind"] == "provider_refusal"] == ["NoRoom"]
    assert "DO-NOT-EXPOSE" not in str(rows) and rows[-1]["verified"]


def test_policy_may_decline_even_on_an_empty_host(lab, monkeypatch):
    host = sdk.TestHost(lambda event: None)
    monkeypatch.setattr(trial, "SLACK_MS", 99999)
    with pytest.raises(ReviewRequired, match="policy_declined"):
        trial.arm(host, host.disk("seed"), "hibernate_wake")
    host.close()
    lab.client.machine.hibernate.assert_not_called()
    assert not lab.machines and not lab.disks


def test_guest_preimages_reject_fresh_boot_stale_or_recomputed_progress(small):
    job = guest.Compressor("trial", "low")
    first = job.report()
    request = dict(trial="trial", incarnation=first["incarnation"], seq=1, nonce="aa" * 16, target=1)
    before = job.advance(request)
    with pytest.raises(ValueError):
        job.advance(request)
    after = job.advance(dict(request, seq=2, nonce="bb" * 16))

    def verify(row):
        return trial.check_report(row, "trial", "low", 1, before, "bb" * 16)

    assert verify(after)
    other = guest.Compressor("trial", "low")
    other.advance(dict(request, incarnation=other.incarnation))
    forged = other.advance(dict(request, incarnation=other.incarnation, seq=2, nonce="bb" * 16))
    forged.update(incarnation=first["incarnation"], work_ns=before["work_ns"])
    for wrong in (
        before,
        forged,
        dict(after, work_ns=0),
        dict(after, rss_bytes=0),
        dict(after, extra=1),
    ):
        with pytest.raises(ReviewRequired):
            verify(wrong)


def test_missing_mailbox_ack_is_read_back_once(lab, monkeypatch):
    host = sdk.TestHost(lambda event: None)
    item = host.disk("low")
    initial = host.boot(item, "low")
    real = host.deliver

    def lose(message):
        real(message)
        raise TimeoutError()

    send = Mock(side_effect=lose)
    monkeypatch.setattr(host, "deliver", send)
    report, _ = trial.challenge(host, initial, trial.CUT)
    send.assert_called_once()
    assert report["seq"] == 1
    host.close()


def test_memory_pressure_stops_experiment_but_releases_own_disks(lab):
    rows = []
    host = sdk.TestHost(rows.append)
    item = host.disk("low")
    lab.counters["pswpout"] += 1
    with pytest.raises(ReviewRequired, match="memory_pressure"):
        host.boot(item, "low")
    lab.client.machine.create.assert_not_called()
    with pytest.raises(ReviewRequired, match="manual_cleanup"):
        host.close()
    assert not lab.disks and not rows[-1]["verified"]


def test_mismatched_wake_process_never_advances(lab):
    rows = []
    host = sdk.TestHost(rows.append)
    boot = lab.client.machine.start.side_effect
    lab.client.machine.wake.side_effect = boot
    with pytest.raises(ValueError, match="unexpected command"):
        trial.arm(host, host.disk("seed"), "hibernate_wake")
    host.close()
    assert not any(r["kind"] == "arm_complete" for r in rows)
    assert rows[-1]["verified"] and not lab.machines and not lab.disks


def test_uncertain_delete_cannot_be_reissued_and_requires_manual_review(
    lab, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(sdk, "poll", lambda fn, seconds=0: fn())
    lab.client.machine.remove.side_effect = virtax.Unavailable(virtax.ConnectionLost(), "DO-NOT-EXPOSE")
    output = tmp_path / "review.jsonl"
    assert trial.main(["run", "--confirm-installation", "unit-only", "--output", str(output)]) == 4
    assert json.loads(capsys.readouterr().out)["status"] == "manual_review"
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert rows[-1]["kind"] == "cleanup" and not rows[-1]["verified"]
    assert set(rows[-1]["remaining"]["machine"]) == set(lab.machines)
    assert len({call.args[0] for call in lab.client.machine.remove.call_args_list}) == 2
    assert lab.client.machine.remove.call_count == 2


def test_incomplete_under_policy_decline_is_nonzero(lab, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(trial, "SLACK_MS", 99999)
    output = tmp_path / "declined.jsonl"
    assert trial.main(["run", "--confirm-installation", "unit-only", "--output", str(output)]) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "policy_declined_preemption"
    assert json.loads(output.read_text().splitlines()[-1])["verified"]


def test_delayed_node_report_corroborated_by_host(lab, monkeypatch):
    host = sdk.TestHost(lambda event: None)
    low = host.disk("low")
    host.boot(low, "low")
    before = host.snapshot("at_barrier", low["machine_id"])
    host.power(low, "hibernate")
    lab.node.memory_given = GIB

    def refresh(_seconds):
        lab.node.memory_given = 0
        lab.node.memory_in_use -= 140 * guest.MIB
        lab.counters["MemAvailable"] += 128 * guest.MIB

    monkeypatch.setattr(sdk, "ACCOUNTING_GRACE", 4)
    monkeypatch.setattr(sdk.time, "sleep", refresh)
    release = host.snapshot("released", before_release=before)["release"]
    assert release["physical_memory_evidence"] == "aligned_observations"
    assert release["delta_bytes"] == dict(
        memory_given=-GIB, memory_in_use=-140 * guest.MIB, MemAvailable=128 * guest.MIB
    )
    host.close()


def test_unconfirmed_slot_blocks_urgent(lab):
    rows = []
    host = sdk.TestHost(rows.append)
    hibernate = lab.client.machine.hibernate.side_effect

    def stale(mid):
        hibernate(mid)
        lab.node.memory_given = GIB

    lab.client.machine.hibernate.side_effect = stale
    with pytest.raises(ReviewRequired, match="unconfirmed_worker_allocation"):
        trial.arm(host, host.disk("seed"), "hibernate_wake")
    lab.client.machine.create.assert_called_once()
    assert rows[-1]["physical_memory_evidence"] == "inconclusive"
    lab.node.memory_given = 0
    host.close()


@pytest.mark.parametrize("ambiguous", [False, True])
def test_only_definitive_urgent_refusal_can_wake_low(lab, ambiguous, monkeypatch):
    rows = []
    host = sdk.TestHost(rows.append)
    create = lab.client.machine.create.side_effect

    def reject(start, **kwargs):
        if kwargs["args"][-1] == "urgent":
            if ambiguous:
                raise virtax.Unavailable(virtax.ConnectionLost(), "unknown")
            raise virtax.Exhausted(virtax.NoRoom(None, ()), "no room")
        return create(start, **kwargs)

    lab.client.machine.create.side_effect = reject
    monkeypatch.setattr(resident_native, "poll", lambda fn, seconds=0: fn())
    monkeypatch.setattr(sdk, "poll", lambda fn, seconds=0: fn())
    with pytest.raises(Pending if ambiguous else ReviewRequired):
        trial.arm(host, host.disk("seed"), "hibernate_wake")
    if ambiguous:
        lab.client.machine.wake.assert_not_called()
        with pytest.raises(ReviewRequired, match="manual_cleanup"):
            host.close()
    else:
        lab.client.machine.wake.assert_called_once()
        host.close()
        assert any(r["kind"] == "low_completed_after_refusal" for r in rows)
    assert not any(r["kind"] == "arm_complete" for r in rows)
    assert lab.client.machine.create.call_count == 2


def test_cold_boot_replaces_only_own_previous_report(tmp_path):
    folder = tmp_path / "mailbox"
    guest.prepare_mailbox(folder, "trial", "low")
    status = folder / "status.json"
    status.write_text(json.dumps(dict(trial="trial", role="low", seq=1)))
    with pytest.raises(ValueError, match="foreign"):
        guest.prepare_mailbox(folder, "other", "low")
    request = folder / "input.json"
    request.write_text("{}")
    with pytest.raises(ValueError, match="unexpected"):
        guest.prepare_mailbox(folder, "trial", "low")
    assert request.exists() and status.exists()
    request.unlink()
    guest.prepare_mailbox(folder, "trial", "low")
    assert not status.exists()


def test_restart_waits_for_fresh_report():
    previous = {"incarnation": "previous", "seq": 1}
    current = {"incarnation": "new", "seq": 0}
    host = NS(read=Mock(side_effect=[previous, current]))
    with pytest.raises(Pending):
        trial.cold_report(host, previous)
    assert trial.cold_report(host, previous) == current


def test_flat_physical_telemetry_does_not_hold_a_confirmed_slot(lab, monkeypatch):
    rows = []
    host = sdk.TestHost(rows.append)
    monkeypatch.setattr(sdk, "ACCOUNTING_GRACE", 4)
    monkeypatch.setattr(sdk.time, "sleep", lambda _: pytest.fail("already unplaced and unassigned"))
    metrics = trial.arm(host, host.disk("seed"), "hibernate_wake")
    assert sum(row.get("stage") == "slot_released" for row in rows) == 1
    assert metrics["release"]["physical_memory_evidence"] == "inconclusive"
    host.close()


def test_standby_entrypoint_separates_preparation_and_first_real_result(lab, tmp_path, capsys):
    output = tmp_path / "six-arms.jsonl"
    args = ["run", "--compare-standby", "--confirm-installation", "unit-only", "--output", str(output)]
    assert trial.main(args) == 0
    summary = json.loads(capsys.readouterr().out)
    assert [r["arm"] for r in summary["arms"]] == list(trial.COMPARISON)
    assert [r["replayed_mib"] for r in summary["arms"]] == [0, 1, 0] * 2
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert sum(r["kind"] == "standby_parked" for r in rows) == 3
    assert not lab.machines and not lab.disks and lab.client.machine.create.call_count == 12
    for m in summary["arms"][3:]:
        assert m["standby_request_ns"] < m["standby_ready_ns"] < m["low_request_ns"]
        assert m["total_including_standby_ms"] > m["total_ms"] + m["standby_prepare_ms"]
        assert m["release_confirmed_ms"] <= m["urgent_dispatch_ms"] < m["urgent_placement_ms"]
        urgent = [r for r in rows if r.get("role") == m["arm"] + "-urgent"]
        (initial,) = [r for r in urgent if r["kind"] == "initial"]
        assert initial["report"]["processed_mib"] == initial["report"]["work_ns"] == 0
        (challenge,) = [r for r in urgent if r["kind"] == "challenge"]
        assert challenge["monotonic_ns"] >= m["urgent_placement_ns"]
        assert challenge["request"]["incarnation"] == initial["report"]["incarnation"]
        assert m["urgent_result_ns"] > challenge["monotonic_ns"]


@pytest.mark.parametrize("outcome", ["lost", "denied", "unknown", "stale", "pressure"])
def test_standby_wake_outcomes_preserve_single_placement(lab, monkeypatch, outcome):
    rows = []
    host = sdk.TestHost(rows.append)
    wake = lab.client.machine.wake.side_effect
    hibernate = lab.client.machine.hibernate.side_effect
    attempts = []

    def park(mid):
        hibernate(mid)
        if lab.machines[mid].job == "low":
            if outcome == "stale":
                lab.node.memory_given = GIB
            if outcome == "pressure":
                lab.counters["MemAvailable"] = GIB

    def dispatch(mid):
        attempts.append(lab.machines[mid].job)
        if attempts[-1] == "urgent":
            if outcome == "denied":
                raise virtax.Exhausted(virtax.NoRoom(None, ()), "no room")
            if outcome == "unknown":
                raise virtax.Unavailable(virtax.ConnectionLost(), "unknown")
            wake(mid)
            raise virtax.Unavailable(virtax.ConnectionLost(), "ack lost")
        wake(mid)

    lab.client.machine.hibernate.side_effect = park
    lab.client.machine.wake.side_effect = dispatch
    seed = host.disk("seed")
    if outcome == "unknown":
        monkeypatch.setattr(host, "_observe_power", lambda item: host._settled(item))
        monkeypatch.setattr(sdk, "poll", lambda fn, seconds=0: fn())
    if outcome == "lost":
        trial.arm(host, seed, "warm_hibernate_wake")
        assert attempts == ["urgent", "low"]
        assert sum(r.get("lost_reply", False) for r in rows) == 1
    else:
        with pytest.raises(
            {"denied": virtax.Exhausted, "unknown": Pending}.get(outcome, ReviewRequired)
        ):
            trial.arm(host, seed, "warm_hibernate_wake")
        assert attempts == {"denied": ["urgent", "low"], "unknown": ["urgent"]}.get(outcome, [])
        assert not any(r["kind"] == "arm_complete" for r in rows)
    if outcome == "unknown":
        with pytest.raises(ReviewRequired, match="manual_cleanup"):
            host.close()
        assert attempts == ["urgent"]
    else:
        lab.node.memory_given = 0
        lab.counters["MemAvailable"] = 6 * GIB
        host.close()


def test_stability_cli(lab, tmp_path, capsys):
    path = tmp_path / "stability.jsonl"
    args = ["run", "--output", str(path), "--confirm-installation", "unit-only", "--stability"]
    with pytest.raises(SystemExit):
        trial.main(args + ["--compare-standby"])
    assert not path.exists()
    assert trial.main(args) == 0
    arms = json.loads(capsys.readouterr().out)["arms"]
    assert len(arms) == 15
    assert [a["transport"] for a in arms] == (["exec"] + ["sdk_fs"] * 4) * 3
    assert lab.client.fs.write.call_count == lab.client.fs.rename.call_count == 12
    assert not lab.disks and not lab.machines
    assert "DO-NOT-EXPOSE" not in path.read_text() + str(lab.client.fs.mock_calls)


def test_fs_rename_ack_lost_with_old_report_first(lab, monkeypatch):
    rows = []
    host = sdk.TestHost(rows.append)
    original = lab.client.fs.rename.side_effect
    read = host.read_fs
    old = []

    def lose(mid, *args, **kwargs):
        old.append(lab.jobs[mid][1])
        original(mid, *args, **kwargs)
        raise TimeoutError()

    lab.client.fs.rename.side_effect = lose
    monkeypatch.setattr(host, "read_fs", lambda: old.pop() if old else read())
    trial.arm(host, host.disk("seed"), "fast01")
    assert lab.client.fs.write.call_count == lab.client.fs.rename.call_count == 1
    assert [row["role"] for row in rows if row.get("lost_reply")] == ["fast01-urgent"]
    host.close()


@pytest.mark.parametrize("fault", ["short", "truncated", "trailing", "bad_digest", "foreign_vm"])
def test_fs_bad_response_never_counts_as_first_result(lab, fault):
    rows = []
    host = sdk.TestHost(rows.append)
    original = lab.client.fs.read.side_effect

    def corrupt(mid, *args, **kwargs):
        if fault == "bad_digest":
            # Internally consistent proof and answer but incorrect compressor output.
            job, report = lab.jobs[mid]
            job.output.update(b"corrupt")
            report.update(job.report(report["nonce"]), work_ns=report["work_ns"])
        with original(mid, *args, **kwargs) as stream:
            parts = list(stream)
        if fault == "short":
            del parts[1]
        if fault == "truncated":
            parts.pop()
        if fault == "trailing":
            parts.append(parts[-1])
        return nullcontext(iter(parts))

    lab.client.fs.read.side_effect = corrupt
    if fault == "foreign_vm":
        initial = host.boot(host.disk("control01-urgent", host.disk("seed")), "urgent")
        with pytest.raises(ReviewRequired, match="wrong_mailbox"):
            trial.challenge(host, initial, trial.URGENT, fast=True)
        assert not lab.client.fs.write.called
    else:
        with pytest.raises(
            ReviewRequired, match="wrong_urgent_result" if fault == "bad_digest" else "status"
        ):
            trial.arm(host, host.disk("seed"), "fast01")
    assert not any(row["kind"] == "arm_complete" for row in rows)
    host.close()


def test_linux_device_stats_require_one_nvme_and_completed_sectors(tmp_path):
    with pytest.raises(ReviewRequired, match="requires_single_nvme"):
        sdk.device_counters(tmp_path)
    (tmp_path / "loop0").mkdir()
    device = tmp_path / "nvme1n1"
    device.mkdir()
    path = device / "stat"
    path.write_text("100 101 102 103 104 105 106 107 108 109 110 111 112\n")
    observed = sdk.device_counters(tmp_path)
    assert observed["device"] == "nvme1n1" and observed["monotonic_ns"] > 0
    assert observed["read_sectors"] == 102 and observed["written_sectors"] == 106
    path.write_text("1 2 3\n")
    with pytest.raises(ReviewRequired, match="invalid_io_counters"):
        sdk.device_counters(tmp_path)
    (tmp_path / "nvme2n1").mkdir()
    with pytest.raises(ReviewRequired, match="requires_single_nvme"):
        sdk.device_counters(tmp_path)


def test_throughput_cli_same_work_and_power_boundary(lab, tmp_path, capsys):
    path = tmp_path / "throughput.jsonl"
    args = ["run", "--output", str(path), "--confirm-installation", "unit-only", "--throughput"]
    with pytest.raises(SystemExit):
        trial.main(args + ["--stability"])
    assert not path.exists()
    assert trial.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    start = next(r for r in rows if r["kind"] == "experiment")
    assert start["result_target_ms"] == 2000 and start["profile"] == "gp3-500"
    assert len(result["arms"]) == lab.client.fs.write.call_count == 12
    assert all(
        a["result_met_target"] == (a["urgent_result_ms"] <= 2000) and a["replayed_mib"] == 0
        for a in result["arms"]
    )
    observed = [r for r in rows if "io_before" in r or "io_after" in r]
    assert [r["role"] for r in observed] == [f"io{i:02}-low" for i in range(1, 13)]
    for r in observed:
        assert (
            r["kind"] == "power_verified" and r["action"] == "hibernate" and r["phase"] == "hibernated"
        )
        assert (
            r["io_before"]["monotonic_ns"]
            <= r["start_ns"]
            < r["end_ns"]
            <= r["io_after"]["monotonic_ns"]
        )
    assert not lab.disks and not lab.machines


@pytest.mark.parametrize("fault", ["device", "written_sectors", "read_sectors"])
def test_io_discontinuity_blocks_urgent_placement(lab, monkeypatch, fault):
    rows = []
    host = sdk.TestHost(rows.append)
    initial = dict(device="nvme0n1", monotonic_ns=1, read_sectors=100, written_sectors=200)
    second = dict(initial, monotonic_ns=2)
    second[fault] = "nvme1n1" if fault == "device" else 0
    monkeypatch.setattr(sdk, "device_counters", Mock(side_effect=[initial, second]))
    try:
        with pytest.raises(ReviewRequired, match="io_counter_reset"):
            trial.arm(host, host.disk("seed"), "io01")
        assert not lab.client.machine.wake.called
        assert not lab.client.fs.write.called
    finally:
        host.close()
    assert not lab.disks and not lab.machines


def test_overlap_cli_does_not_wait_for_point_before_arrival(lab, tmp_path, capsys):
    path = tmp_path / "overlap.jsonl"
    args = ["run", "--output", str(path), "--confirm-installation", "unit-only", "--overlap"]
    assert trial.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert (
        len(result["arms"])
        == lab.client.machine.capture.call_count
        == lab.client.point.remove.call_count
        == 12
    )
    assert all(row["ready"] is False for row in rows if row["kind"] == "base_observed")
    for n in range(1, 13):
        group = [r for r in rows if r.get("role", "").startswith(f"pc{n:02}-")]
        kinds = [r["kind"] for r in group]
        assert (
            kinds.index("capture_returned")
            < kinds.index("challenge")
            < kinds.index("urgent_request")
            < kinds.index("base_observed")
            < kinds.index("base_verified")
        )
        assert all(r["ready"] for r in group if r["kind"] == "base_verified")
    assert not lab.disks and not lab.points and not lab.machines


@pytest.mark.parametrize("lost", ["capture", "delete"])
def test_base_point_reconciliation_never_repeats(lab, lost):
    rows = []
    host = sdk.TestHost(rows.append)
    write = lab.client.machine.capture if lost == "capture" else lab.client.point.remove
    orig = write.side_effect

    def drop(*args, **kwargs):
        orig(*args, **kwargs)
        raise TimeoutError()

    write.side_effect = drop
    trial.arm(host, host.disk("seed"), "pc01")
    host.close()
    assert write.call_count == 1 and not lab.points and not lab.disks
    assert sum(bool(r.get("lost_reply") or r.get("recovered")) for r in rows) == 1


def test_base_refuses_foreign_point(lab):
    host = sdk.TestHost(lambda _: None)
    low = host.disk("pc01-low", host.disk("seed"))
    host.boot(low, "low")
    base = host.preserve_base(low)
    pt = lab.points[base["point_id"]]
    pt.of = "other"
    with pytest.raises(ReviewRequired, match="origin"):
        host.release(base)
    lab.client.point.remove.assert_not_called()
    pt.of = low["machine_id"]
    host.close()
    assert not lab.disks and not lab.points


def test_capture_waits_for_readable_guest_without_repeating_writes(lab, monkeypatch):
    rows = []
    host = sdk.TestHost(rows.append)
    read, deliver = host.read, host.deliver
    refused = False

    def probe():
        nonlocal refused
        if lab.points and not refused:
            refused = True
            raise virtax.Conflict(virtax.WrongPhase("paused", "running"), "capture transition")
        return read()

    def publish(message):
        assert any(row["kind"] == "base_responsive" for row in rows)
        deliver(message)

    monkeypatch.setattr(host, "read", probe)
    monkeypatch.setattr(host, "deliver", publish)
    trial.arm(host, host.disk("seed"), "pc01")
    host.close()
    assert lab.client.machine.capture.call_count == 1
    assert next(r["phase_conflicts"] for r in rows if r["kind"] == "base_responsive") == 1
    assert (
        sum(
            r["kind"] == "challenge"
            and r["role"] == "pc01-low"
            and r["request"]["target"] == trial.CUT
            and r["request"]["seq"] == 1
            for r in rows
        )
        == 1
    )
    assert not lab.machines and not lab.points and not lab.disks


@pytest.mark.parametrize("fault", ["identity", "intent"])
def test_capture_probe_rejects_changed_state(lab, monkeypatch, fault):
    host = sdk.TestHost(lambda _: None)
    low = host.disk("pc01-low", host.disk("seed"))
    initial = host.boot(low, "low")
    item = host.preserve_base(low)
    if fault == "identity":
        monkeypatch.setattr(host, "read", lambda: dict(initial, incarnation="a" * 32))
    else:
        lab.machines[low["machine_id"]].wanted = "paused"
    with pytest.raises(ReviewRequired, match="base_"):
        host.confirm_responsive(item, initial)
    assert not lab.client.machine.wake.called and lab.client.machine.capture.call_count == 1
    lab.machines[low["machine_id"]].wanted = "running"
    host.close()


def test_balanced_cli_orders_four_conditions_without_skipping_work(lab, tmp_path, capsys):
    path = tmp_path / "balanced.jsonl"
    args = ["run", "--output", str(path), "--confirm-installation", "unit-only", "--balanced"]
    with pytest.raises(SystemExit):
        trial.main(args + ["--throughput"])
    assert not path.exists()
    assert trial.main(args) == 0
    arms = json.loads(capsys.readouterr().out)["arms"]
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(arms) == 16 and tuple(x["arm"] for x in arms) == trial.BALANCED
    assert len({x["low_sha256"] for x in arms}) == 1
    assert lab.client.machine.capture.call_count == lab.client.point.remove.call_count == 8
    assert lab.client.fs.write.call_count == lab.client.fs.rename.call_count == 16 + 8 * 3
    for m in arms:
        assert m["result_met_target"] == (m["urgent_result_ms"] <= 500)
        assert m["replayed_mib"] == 0
        assert m["low_transport"] == ("sdk_fs" if m["arm"].startswith(("direct", "both")) else "exec")
        requests = [x for x in rows if x.get("role") == m["arm"] + "-low" and x["kind"] == "challenge"]
        assert [(r["request"]["seq"], r["request"]["target"]) for r in requests] == [
            (1, trial.CUT),
            (2, trial.CUT),
            (3, trial.TOTAL),
        ]
        assert all(x.get("transport", "exec") == m["low_transport"] for x in requests)
    assert not lab.machines and not lab.points and not lab.disks


def test_direct_probe_wrong_phase_and_lost_low_ack_do_not_repeat_a_write(lab, monkeypatch):
    rows = []
    host = sdk.TestHost(rows.append)
    read = lab.client.fs.read.side_effect
    rename = lab.client.fs.rename.side_effect

    def once(*args, **kwargs):
        if lab.client.fs.read.call_count == 1:
            raise virtax.Conflict(virtax.WrongPhase("paused", "running"), "capture transition")
        return read(*args, **kwargs)

    def lose(*args, **kwargs):
        rename(*args, **kwargs)
        if lab.client.fs.rename.call_count == 1:
            raise TimeoutError

    lab.client.fs.read.side_effect = once
    lab.client.fs.rename.side_effect = lose
    monkeypatch.setattr(host, "deliver", lambda *_: pytest.fail("no helper writes for either job"))
    trial.arm(host, host.disk("seed"), "both01")
    host.close()
    assert lab.client.fs.write.call_count == lab.client.fs.rename.call_count == 4
    assert [x["role"] for x in rows if x.get("lost_reply")] == ["both01-low"]
    assert next(x["phase_conflicts"] for x in rows if x["kind"] == "base_responsive") == 1
    assert lab.client.machine.capture.call_count == 1


@pytest.mark.parametrize("bad", ["jump", "skip", "duplicate", "wrong_role", "incarnation"])
def test_low_fs_mailbox_is_bounded(lab, bad):
    host = sdk.TestHost(lambda _: None)
    low = host.disk("base01-low" if bad == "wrong_role" else "direct01-low", host.disk("seed"))
    initial = host.boot(low, "low")
    msg = dict(
        trial=host.trial, incarnation=initial["incarnation"], nonce="1" * 32, seq=1, target=trial.CUT
    )
    if bad == "jump":
        msg["target"] = trial.TOTAL
    if bad == "skip":
        msg["seq"] = 2
    if bad in ("duplicate", "incarnation"):
        host.deliver_fs(msg)
        if bad == "incarnation":
            msg.update(incarnation="0" * 32, seq=2)
    with pytest.raises(ReviewRequired):
        host.deliver_fs(msg)
    assert lab.client.fs.write.call_count == int(bad in ("duplicate", "incarnation"))
    host.close()


@pytest.fixture
def paced_lab(lab, monkeypatch):
    for module in (guest, trial):
        monkeypatch.setattr(module, "CUT", 4)
        monkeypatch.setattr(module, "LOW", 8)
        monkeypatch.setattr(module, "TOTAL", 16)
    monkeypatch.setattr(sdk, "MARKS", dict(meter=2, mid=2, late=3, plain=3, near=2, edge=3))
    return lab


def test_paced_cli_matches_original_direct_without_delaying_demand(paced_lab, tmp_path, capsys):
    lab = paced_lab
    path = tmp_path / "paced.jsonl"
    args = ["run", "--output", str(path), "--confirm-installation", "unit-only", "--paced"]
    with pytest.raises(SystemExit):
        trial.main(args + ["--balanced"])
    assert not path.exists()
    assert trial.main(args) == 0
    arms = json.loads(capsys.readouterr().out)["arms"]
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(arms) == 16 and tuple(x["arm"] for x in arms) == trial.PACED
    assert len({x["low_sha256"] for x in arms}) == 1
    assert all(x["replayed_mib"] == 0 for x in arms)
    assert lab.client.machine.capture.call_count == lab.client.point.remove.call_count == 8
    assert lab.client.fs.write.call_count == lab.client.fs.rename.call_count == 64
    assert len([r for r in rows if r["kind"] == "progress"]) == 12
    for name in trial.PACED:
        events = [r["kind"] for r in rows if r.get("role", "").startswith(name)]
        capture = name.startswith(("mid", "late"))
        assert events.count("capture_returned") == int(capture)
        if capture:
            assert events.index("progress") < events.index("capture_returned") < events.index("reply")
            assert events.index("reply") < events.index("urgent_request") < events.index("base_observed")
        starts = [r for r in rows if r["kind"] == "initial" and r["role"].startswith(name)]
        assert len(starts) == 2 and all(("transport" in r) != name.startswith("direct") for r in starts)
    assert not lab.machines and not lab.points and not lab.disks


@pytest.mark.parametrize("failure", ["absent", "foreign", "boolean", "wrong_mark", "old_digest"])
def test_untrusted_progress_does_not_authorize_capture(paced_lab, failure):
    lab = paced_lab
    host = sdk.TestHost(lambda _: None)
    rename = lab.client.fs.rename.side_effect

    def corrupt(mid, *args, **kwargs):
        rename(mid, *args, **kwargs)
        if failure == "absent":
            lab.markers.pop(mid)
        else:
            key, value = {
                "foreign": ("nonce", "0" * 32),
                "boolean": ("seq", True),
                "wrong_mark": ("processed_mib", 3),
                "old_digest": ("input_sha256", "0" * 64),
            }[failure]
            lab.markers[mid][key] = value

    lab.client.fs.rename.side_effect = corrupt
    with pytest.raises(ReviewRequired):
        trial.arm(host, host.disk("seed"), "mid01")
    lab.client.machine.capture.assert_not_called()
    assert lab.client.fs.rename.call_count == 1
    host.close()


def test_paced_duplicate_progress_phase_conflict_and_lost_reply(paced_lab, monkeypatch):
    lab = paced_lab
    rows = []
    host = sdk.TestHost(rows.append)
    rename = lab.client.fs.rename.side_effect
    read = lab.client.fs.read.side_effect
    pending = []

    def publish(mid, *args, **kwargs):
        rename(mid, *args, **kwargs)
        if mid in lab.markers:
            pending.append(lab.markers[mid])
            raise TimeoutError

    def status(mid, *args, **kwargs):
        if lab.client.fs.read.call_count == 1:
            raise virtax.Missing(virtax.NotFound(sdk.STATUS.encode()), "not published")
        if lab.client.machine.capture.called and pending:
            lab.markers[mid] = pending.pop()
            raise virtax.Conflict(virtax.WrongPhase("paused", "running"), "held")
        return read(mid, *args, **kwargs)

    lab.client.fs.rename.side_effect = publish
    lab.client.fs.read.side_effect = status
    monkeypatch.setattr(host, "read", lambda: pytest.fail("no exec"))
    trial.arm(host, host.disk("seed"), "late01")
    assert [r["marker"]["processed_mib"] for r in rows if r["kind"] == "progress"] == [3]
    assert [r["role"] for r in rows if r.get("lost_reply")] == ["late01-low"]
    assert lab.client.machine.capture.call_count == 1
    assert lab.client.fs.rename.call_count == 4
    host.close()


def test_paced_full_hash_is_nonce_bound_and_not_reused_on_wake(paced_lab, monkeypatch):
    job = guest.Compressor("trial", "low")
    previous = job.report()
    markers = []
    read = Mock(wraps=job._memory_digest)
    monkeypatch.setattr(job, "_memory_digest", read)
    for seq, target in enumerate((4, 4, 16), 1):
        nonce = f"{seq:032x}"
        message = dict(trial="trial", incarnation=job.incarnation, seq=seq, nonce=nonce, target=target)
        reply = job.advance(message, mark=2, publish=markers.append)
        assert read.call_count == seq and len(markers) == 1
        assert (
            markers[0]["nonce"] == f"{1:032x}" and markers[0]["input_sha256"] == previous["input_sha256"]
        )
        previous = trial.check_report(reply, "trial", "low", target, previous, nonce)


def test_window_cli_uses_same_marker_for_paired_control(paced_lab, tmp_path, capsys):
    lab = paced_lab
    path = tmp_path / "window.jsonl"
    args = ["run", "--output", str(path), "--confirm-installation", "unit-only", "--window"]
    with pytest.raises(SystemExit):
        trial.main(args + ["--paced"])
    assert not path.exists()
    assert trial.main(args) == 0
    arms = json.loads(capsys.readouterr().out)["arms"]
    assert tuple(a["arm"] for a in arms) == trial.WINDOW
    assert len({a["low_sha256"] for a in arms}) == 1
    assert all(a["replayed_mib"] == 0 and a["low_transport"] == "sdk_fs" for a in arms)
    events = [json.loads(s) for s in path.read_text().splitlines()]
    for name in trial.WINDOW:
        selected = [r for r in events if r.get("role", "").startswith(name)]
        starts = [r for r in selected if r["kind"] == "initial"]
        assert len(starts) == 2
        assert all(
            (r.get("startup") == "python_no_site") == (not name.startswith("meter")) for r in starts
        )
        (marker,) = [r["marker"] for r in selected if r["kind"] == "progress"]
        assert marker["processed_mib"] == (3 if name.startswith(("plain", "edge")) else 2)
        kinds = [r["kind"] for r in selected]
        assert kinds.count("capture_returned") == int(name.startswith(("near", "edge")))
        if "capture_returned" in kinds:
            assert kinds.index("progress") < kinds.index("capture_returned") < kinds.index("reply")
            assert kinds.index("urgent_request") < kinds.index("base_observed")
    assert lab.client.machine.capture.call_count == lab.client.point.remove.call_count == 8
    assert lab.client.fs.rename.call_count == 64
    assert not lab.machines and not lab.disks and not lab.points


def test_window_polling_tightens_before_progress():
    delay = trial.window_poll_seconds
    assert delay("low", 0, trial.CUT, 0.5, False) > 0.04
    assert delay("low", 0, trial.CUT, 1.25, False) < 0.04
    assert delay("low", 0, trial.CUT, 0.5, True) < 0.04
    assert delay("low", trial.CUT, trial.TOTAL, 4.25, False) < 0.04
    assert delay("low", trial.CUT, trial.CUT, 0.7, False) < 0.01
    assert delay("urgent", 0, 1, 0.01, False) <= 0.01


def test_window_preserves_unflushed_cut_and_final_bytes(paced_lab, monkeypatch):
    def stream(width):
        monkeypatch.setattr(guest, "SLICE", width)
        job = guest.Compressor("trial", "low")
        records = []
        for seq, target in enumerate((4, 4, 16), 1):
            r = job.advance(
                dict(
                    trial="trial",
                    incarnation=job.incarnation,
                    seq=seq,
                    nonce=f"{seq:032x}",
                    target=target,
                ),
                mark=3,
                publish=lambda _: None,
            )
            records.append(
                (r["processed_mib"], r["input_sha256"], r["output_sha256"], r["output_bytes"])
            )
        return records

    assert guest.SLICE == 256 * 1024
    assert stream(guest.SLICE) == stream(guest.MIB)
