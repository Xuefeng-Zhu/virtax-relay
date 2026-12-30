"""No sockets. SDK autospecs check call signatures and use the real value types."""

import json
import subprocess
import sys
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock, create_autospec

import pytest
import virtax
from virtax._sync.cluster import Cluster
from virtax._sync.disk import Disks
from virtax._sync.inside import Command, Inside
from virtax._sync.machine import Machines
from virtax._sync.point import Points

from scripts import resident_native as resident
from server.native import NativeProvider
from server.provider import Pending, ReviewRequired

TRIAL = "resident-test"
SOURCE = "import time; time.sleep(60)"
PROOF = "controller-fixture-only"


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setenv("VIRTAX_API_KEY", PROOF)
    journal = []
    disks, machines, points = {}, {}, {}
    provider = object.__new__(NativeProvider)
    provider.endpoint = "one-server:test-host@10.255.255.251"
    provider._local = "10.255.255.251"
    client = provider.client = NS(close=Mock())
    for name, cls in (
        ("disk", Disks),
        ("cluster", Cluster),
        ("machine", Machines),
        ("inside", Inside),
        ("point", Points),
    ):
        setattr(client, name, create_autospec(cls, instance=True, spec_set=True))
    client.cluster.nodes.return_value = NS(
        leader="primary",
        controls=[NS(name="primary", at=provider._local)],
        members=[NS(kind="worker", name="worker-one")],
    )

    def inventory(items):
        def query(*, labels, frozen=None, unused=None):
            return [
                obj
                for obj in items.values()
                if labels.items() <= obj.labels.items()
                and (frozen is None or obj.frozen == frozen)
                and (not unused or all(m.shape.devices[0].disk != obj.id for m in machines.values()))
            ]

        return query

    for api, items in ((client.machine, machines), (client.point, points), (client.disk, disks)):
        api.get.side_effect = items.__getitem__
        api.list.side_effect = inventory(items)

    def make_disk(image, *, labels):
        obj = NS(
            id=f"dsk_{len(disks)}",
            labels=labels.copy(),
            ready=True,
            frozen=False,
            failed=None,
            doubtful=None,
            lost=None,
        )
        disks[obj.id] = obj
        return obj

    def create(start, *, labels, **options):
        assert not {"devices", "env", "env_from", "files", "services"} & options.keys()
        shape = NS(devices=(virtax.BlockDevice(name="boot", disk=start.disk),))
        vm = NS(
            id=f"mch_{len(machines)}",
            shape=shape,
            labels=labels.copy(),
            phase="running",
            wanted="running",
            on="worker-one",
            arriving=None,
            moving=None,
            called_off=None,
        )
        machines[vm.id] = vm
        return vm

    def capture(mid, *, labels):
        frozen = make_disk(None, labels=machines[mid].labels)
        frozen.frozen = True
        point = NS(
            id="pnt_test",
            labels=labels.copy(),
            ready=True,
            of=mid,
            failed=None,
            doubtful=None,
            disks=(virtax.PointDisk(name="boot", disk=frozen.id),),
        )
        points[point.id] = point
        return point

    def phase(mid, status):
        vm = machines[mid]
        vm.phase = vm.wanted = status
        vm.on = "worker-one" if status == "running" else None

    def remove_point(pid):
        disks.pop(points.pop(pid).disks[0].disk)
        return pid

    client.disk.from_image.side_effect = client.disk.copy.side_effect = make_disk
    client.machine.create.side_effect = create
    client.machine.capture.side_effect = capture
    client.inside.exec.return_value = command()
    client.machine.hibernate.side_effect = lambda mid: phase(mid, "hibernated")
    client.machine.wake.side_effect = lambda mid: phase(mid, "running")
    client.machine.stop.side_effect = lambda mid, force: phase(mid, "stopped")
    client.machine.remove.side_effect = lambda mid: NS(left=(machines.pop(mid).shape.devices[0].disk,))
    client.disk.remove.side_effect = lambda disk: disks.pop(disk).id
    client.point.remove.side_effect = remove_point
    monkeypatch.setattr(resident, "NativeProvider", lambda: provider)
    return NS(
        new=lambda: resident.Native(SOURCE, TRIAL, journal.append),
        journal=journal,
        client=client,
        provider=provider,
        disks=disks,
        machines=machines,
        points=points,
    )


def command(data=b"", code=0):
    cmd = create_autospec(Command, instance=True)
    cmd.__enter__.return_value = cmd
    cmd.__iter__.return_value = [virtax.Output(bytes=data), virtax.Exited(code=code)]
    return cmd


def test_native_lifecycle_and_separate_cold_control(lab):
    trial = lab.new()
    first = trial.launch()
    point = trial.capture()
    lab.client.inside.exec.assert_called_once()
    assert lab.client.inside.exec.call_args.args == (first, [resident.PYTHON, "-c", resident._SYNC])
    synced = next(e for e in lab.journal if e["kind"] == "workspace_synced")
    intent = next(
        e for e in lab.journal if e["kind"] == "allocation_intent" and e["resource"] == "point"
    )
    assert synced["machine_id"] == first and lab.journal.index(synced) < lab.journal.index(intent)
    trial.hibernate()
    assert lab.machines[first].on is None
    trial.wake()
    restored = trial.restore()
    cold = trial.restart()
    assert len({first, restored, cold}) == 3
    assert lab.client.disk.from_image.call_count == 1
    frozen = lab.points[point].disks[0].disk
    assert [call.args[0] for call in lab.client.disk.copy.call_args_list] == [frozen, frozen]
    fresh, resume, restart = lab.client.machine.create.call_args_list
    for call in (fresh, restart):
        assert isinstance(call.args[0], virtax.FromOci)
        assert call.kwargs["command"] == [resident.PYTHON]
        assert call.kwargs["args"] == ["-u", "-c", SOURCE, TRIAL]
    assert isinstance(resume.args[0], virtax.FromPoint)
    assert resume.args[0].point == point and set(resume.kwargs) == {"labels"}
    assert len({call.args[0].disk for call in (fresh, resume, restart)}) == 3
    trial.select(restored)
    with pytest.raises(ReviewRequired):
        trial.select("foreign")
    lab.client.inside.exec.return_value = command(json.dumps({"trial": TRIAL}).encode())
    assert trial.read() == {"trial": TRIAL}
    assert lab.client.inside.exec.call_args.args[0] == restored
    trial.close()
    trial.close()
    kinds = [e["kind"] for e in lab.journal]
    assert kinds.count("fresh_launch_intent") == 2 and kinds.count("restore_intent") == 1
    assert kinds.index("hibernated") < kinds.index("wake_intent") < kinds.index("awake")
    ready = next(e for e in lab.journal if e["kind"] == "point_ready")
    assert ready["local_usable_ms"] is None and ready["ready"] and ready["frozen_boot"] == frozen
    assert kinds.count("released") == 4 and kinds[-1] == "cleanup"
    assert lab.journal[-1]["verified"] and not (lab.disks or lab.machines or lab.points)
    assert PROOF not in str(lab.journal) and SOURCE not in str(lab.journal)
    lab.client.close.assert_called_once()


@pytest.mark.parametrize("fault", ["nonzero", "no_exit", "timeout"])
def test_capture_refuses_unconfirmed_workspace_sync(lab, fault):
    trial = lab.new()
    trial.launch()
    execute = lab.client.inside.exec
    if fault == "nonzero":
        execute.return_value = command(code=1)
    elif fault == "no_exit":
        execute.return_value.__iter__.return_value = []
    else:
        execute.side_effect = TimeoutError
    with pytest.raises(TimeoutError if fault == "timeout" else ReviewRequired):
        trial.capture()
    lab.client.machine.capture.assert_not_called()
    assert not any(e["kind"] in ("workspace_synced", "point_ready") for e in lab.journal)
    trial.close()
    assert lab.journal[-1]["verified"] and not (lab.disks or lab.machines or lab.points)


@pytest.mark.parametrize("kind", ["disk", "machine", "point"])
def test_ambiguous_reply_reconciles_one_allocation(lab, kind):
    trial = lab.new()
    issue = {
        "disk": lab.client.disk.from_image,
        "machine": lab.client.machine.create,
        "point": lab.client.machine.capture,
    }[kind]
    create = issue.side_effect

    def lose(*args, **kwargs):
        create(*args, **kwargs)
        raise virtax.Unavailable(virtax.ConnectionLost(), PROOF)

    issue.side_effect = lose
    trial.launch()
    if kind == "point":
        trial.capture()
    assert issue.call_count == 1
    assert any(e.get("recovered") and e["resource"] == kind for e in lab.journal)
    trial.close()
    assert lab.journal[-1]["verified"]


def test_missing_reply_does_not_allow_retry_or_delete_unconfirmed_disk(lab, monkeypatch):
    trial = lab.new()
    monkeypatch.setattr(resident, "poll", lambda read, seconds=30: read())
    lab.client.machine.create.side_effect = virtax.Unavailable(virtax.ConnectionLost(), PROOF)
    with pytest.raises(Pending):
        trial.launch()
    with pytest.raises(ReviewRequired):
        trial.launch()
    lab.client.machine.create.assert_called_once()
    with pytest.raises(ReviewRequired):
        trial.close()
    lab.client.disk.remove.assert_not_called()
    assert not lab.journal[-1]["verified"] and lab.journal[-1]["remaining"]["disk"]


def test_definitive_refusal_releases_only_detached_disk(lab):
    trial = lab.new()
    lab.client.machine.create.side_effect = virtax.Conflict(virtax.Busy(b"/"), PROOF)
    with pytest.raises(ReviewRequired, match="Busy") as error:
        trial.launch()
    assert PROOF not in str(error.value)
    trial.close()
    assert not lab.disks and lab.journal[-1]["verified"]


def test_lost_machine_delete_reply_is_reconciled_before_disk_cleanup(lab):
    trial = lab.new()
    mid = trial.launch()

    def get_or_missing(machine):
        if machine not in lab.machines:
            raise virtax.Missing(virtax.NoSuchMachine(machine), "not found")
        return lab.machines[machine]

    def remove(machine):
        lab.machines.pop(machine)
        raise virtax.Unavailable(virtax.ConnectionLost(), PROOF)

    lab.client.machine.get.side_effect = get_or_missing
    lab.client.machine.remove.side_effect = remove
    trial.close()
    lab.client.machine.remove.assert_called_once_with(mid)
    assert not lab.disks and lab.journal[-1]["verified"]


def test_ambiguous_disk_inventory_requires_review_without_broad_cleanup(lab):
    trial = lab.new()
    issue = lab.client.disk.from_image
    create = issue.side_effect

    def lose(*args, **kwargs):
        create(*args, **kwargs)
        create(*args, **kwargs)
        raise virtax.Unavailable(virtax.ConnectionLost(), PROOF)

    issue.side_effect = lose
    with pytest.raises(ReviewRequired, match="Ambiguous"):
        trial.launch()
    with pytest.raises(ReviewRequired, match="cleanup"):
        trial.close()
    issue.assert_called_once()
    lab.client.disk.remove.assert_not_called()
    assert len(lab.journal[-1]["remaining"]["disk"]) == 2


def test_refuse_tampered_point_before_booting_a_copy(lab):
    trial = lab.new()
    with pytest.raises(ReviewRequired, match="No verified Point"):
        trial.restore()
    trial.launch()
    point = trial.capture()
    lab.points[point].of = "foreign"
    with pytest.raises(ReviewRequired, match="origin"):
        trial.restore()
    lab.client.disk.copy.assert_not_called()
    with pytest.raises(ReviewRequired):
        trial.close()
    lab.client.point.remove.assert_not_called()
    assert not lab.machines


def test_refuse_foreign_machine_and_continue_cleanup(lab):
    trial = lab.new()
    first = trial.launch()
    trial.capture()
    trial.restore()
    lab.machines[first].labels["relay-op"] = "other"
    with pytest.raises(ReviewRequired):
        trial.select(first)
    with pytest.raises(ReviewRequired):
        trial.close()
    assert list(lab.machines) == [first] and not lab.points
    assert not lab.journal[-1]["verified"] and lab.journal[-1]["issues"][0]["role"] == "launch"


def test_constructor_requires_one_server_and_unused_trial(lab):
    lab.provider.endpoint = "cluster:dedicated@10.255.255.251"
    with pytest.raises(ReviewRequired):
        lab.new()
    lab.client.cluster.nodes.assert_not_called()
    lab.provider.endpoint = "one-server:dedicated@10.255.255.251"
    lab.disks["foreign"] = NS(labels={"relay-run": TRIAL}, id="foreign")
    with pytest.raises(ReviewRequired):
        lab.new()
    lab.client.disk.remove.assert_not_called()


def test_mailbox_via_stdin_no_secret_no_overwrite(lab):
    trial = lab.new()
    trial.launch()
    status = json.dumps({"trial": TRIAL, "phase": "ready"}).encode()
    accepted, occupied = command(), command(code=17)
    lab.client.inside.exec.side_effect = [
        command(code=1),
        command(b"not ready"),
        command(status),
        accepted,
        occupied,
        command(b'{"trial":"foreign"}'),
    ]
    assert trial.read()["phase"] == "ready"
    payload = {"seq": 1, "text": "quoted input ' \n \u2603"}
    trial.deliver(payload)
    chunk = accepted.send.call_args.args[0]
    assert isinstance(chunk, virtax.Chunk) and json.loads(chunk.bytes) == payload
    assert "quoted input" not in repr(lab.client.inside.exec.call_args)
    with pytest.raises(ReviewRequired, match="occupied"):
        trial.deliver(payload)
    for text in (PROOF, "x" * 4096):
        with pytest.raises(ReviewRequired):
            trial.deliver({"text": text})
    with pytest.raises(ReviewRequired, match="Foreign"):
        trial.read()
    assert lab.client.inside.exec.call_count == 6
    trial.close()


def test_guest_mailbox_scripts_use_atomic_publication(tmp_path):
    def execute(program, payload=b""):
        script = program.replace("/relay-task/", "./")
        return subprocess.run(
            [sys.executable, "-c", script],
            cwd=tmp_path,
            env={},
            input=payload,
            capture_output=True,
            timeout=5,
        )

    assert execute(resident._DELIVER, b'{"seq":1}').returncode == 0
    assert execute(resident._DELIVER, b'{"seq":2}').returncode == 17
    mailbox = tmp_path / "input.json"
    assert mailbox.read_bytes() == b'{"seq":1}' and list(tmp_path.iterdir()) == [mailbox]
    mailbox.rename(tmp_path / "status.json")
    assert execute(resident._READ).stdout == b'{"seq":1}'


def test_poll_has_a_real_deadline():
    with pytest.raises(TimeoutError):
        resident.poll(lambda: time.sleep(1), 0.01)
