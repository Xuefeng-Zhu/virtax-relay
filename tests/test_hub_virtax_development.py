"""Fail closed before touching a retained W1 machine, disk or Point."""

from types import SimpleNamespace as Row

import pytest

from scripts import hub_virtax_development as dev
from server.provider import ReviewRequired


@pytest.mark.parametrize("payload", [b"(order, 1),\n", b"", b"unapproved"])
def test_handoff_consumes_proposal_before_any_ssh_inventory(monkeypatch, tmp_path, payload):
    import io

    monkeypatch.setattr(dev, "ROOT", tmp_path)
    monkeypatch.setattr(dev.sys, "argv", ["driver", "handoff", "worker-1"])
    stream = io.BytesIO(payload)
    monkeypatch.setattr(dev.sys, "stdin", Row(buffer=stream))

    def begin():
        assert stream.read() == b""
        raise AssertionError("provider opened")

    monkeypatch.setattr(dev, "begin", begin)
    if payload.startswith(b"("):
        with pytest.raises(AssertionError, match="provider opened"):
            dev.main()
    else:
        with pytest.raises(ReviewRequired, match="approved fixture"):
            dev.main()


def test_missing_refund_dependency_blocks_reservation_but_not_cleanup():
    # Only a fresh interpreter exercises the transitive imports on a staged controller.
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import sys
from unittest.mock import patch
from scripts import hub_virtax_development as dev
sys.modules["server.github_wire"] = None
with patch.object(dev, "reserve", side_effect=StopIteration) as reserve:
    try:
        dev.drive(None, {}, {}, {}, None, None, "refund", "worker-1")
    except ModuleNotFoundError as error:
        assert error.name == "server.github_wire"
    else:
        raise AssertionError("missing editor dependency was ignored")
    reserve.assert_not_called()
    try:
        dev.drive(None, {}, {}, {}, None, None, "cleanup", "worker-1")
    except StopIteration:
        pass
    reserve.assert_called_once()
""",
        ],
        check=True,
    )


def test_guest_marker_keeps_console_deadline_on_main_thread():
    from http.client import HTTPConnection
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import current_thread, main_thread

    from scripts.hub_virtax_preview import _request
    from scripts.resident_native import deadline

    class Marker(BaseHTTPRequestHandler):
        def do_GET(self):
            with deadline(3):
                assert current_thread() is main_thread()
                self.send_response(204)
                self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Marker) as http:

        def request():
            assert current_thread() is not main_thread()
            client = HTTPConnection(*http.server_address, timeout=4)
            try:
                client.request("GET", "/marker")
                return client.getresponse().status
            finally:
                client.close()

        assert _request(http, request) == 204


def workspace():
    client = Row(port=Row(list=lambda **_: []))
    state = dict(
        batch="a" * 24,
        inventory={"machine": ["retained"], "point": ["old"], "disk": ["frozen"]},
        events=[dict(operation_id="base"), dict(operation_id="task", event="task-dispatch")],
        resources=[],
        owner="base",
        project="project",
        base_node="worker-1",
    )
    t = Row(
        client=client,
        inventory=lambda: {},
        verify=lambda: None,
        layout={"subjects": ["ctl", "host-A", "host-B"], "deadline": 2**40},
    )
    lab = dev.Development(t, state, None)

    def vm(key):
        source = key == "new"
        return Row(
            id=key,
            phase="running",
            wanted="running",
            labels={
                "hub-op": "base" if source else "task",
                "relay-hub": lab.trial,
                "hub-role": "source" if source else "machine",
            },
        )

    lab.source = vm("new")
    client.machine = Row(get=vm, list=lambda **_: [lab.source])
    return lab


def test_standalone_service_manifest():
    manifest = dev.services()
    assert manifest["api"]["config_refs"]["API_VERSION"] == "config://api-version/42"
    assert manifest["redis"]["command"][-1].endswith("--appendonly yes --appendfsync always")
    for name in ("api", "worker", "web", "cron"):
        assert manifest[name]["command"] == ["python", "-B", "-u", name + ".py"]
        assert manifest[name]["image"] == dev.BASE


def test_placement_under_pressure(monkeypatch):
    lab = workspace()
    room = {"limit": 6 << 30, "used": 0}
    monkeypatch.setattr(dev, "pool", lambda _: {"hosts": {"worker-0": room}})
    op = dict(project_id="project", id="task")
    p = lab.placement_for(op, "new", "create-machine")
    assert (p.source_host, p.target_host, p.slots) == ("host-B", "host-A", 1)
    room["used"] += 1
    with pytest.raises(ReviewRequired, match="capacity"):
        lab.placement_for(op, "new", "create-machine")
    lab.client.machine.list = lambda: [lab.source, lab.client.machine.get("task-vm")]
    assert lab.placement_for(op, "task-vm", "inspect").target_host == "host-B"
    with pytest.raises(ReviewRequired, match="limit"):
        lab.placement_for(op, "new", "create-machine")
    with pytest.raises(ReviewRequired, match="Scope"):
        lab.placement_for(dict(op, id="unknown"), "new", "inspect")


def test_guest_write_only_for_approved_task_step(monkeypatch):
    lab = workspace()
    calls = []
    monkeypatch.setattr(dev, "guest", lambda c, *args: calls.append(args))
    with pytest.raises(ReviewRequired):
        lab.guest("task-vm", "write", "a")
    lab.state["events"].append(dict(event="task-write", operation_id="task", machine_id="task-vm"))
    for key in ("new", "retained", "other"):
        with pytest.raises(ReviewRequired):
            lab.guest(key, "write", "a")
    lab.guest("task-vm", "write", "a")
    assert calls == [("task-vm", "write", "a")]


@pytest.mark.parametrize("fault", ["owner", "batch", "id", "disk"])
def test_cleanup_preserves_unknown_cut(fault):
    lab = workspace()
    lab.client.machine.list = lambda **_: []
    item = Row(
        id="old" if fault == "id" else "new",
        labels={
            "hub-role": "point",
            "hub-op": "other" if fault == "owner" else "task",
            "relay-hub": "other" if fault == "batch" else lab.trial,
        },
        disks=[
            Row(name=k, disk="frozen" if fault == "disk" else k) for k in ("boot", "redis", "postgres")
        ],
    )
    lab.client.point = Row(list=lambda **_: [item])
    with pytest.raises(ReviewRequired):
        lab.retire_children()


@pytest.fixture
def archive_lab(monkeypatch):
    lab = workspace()
    lab.state["archive_trial"] = True
    lab.source.on = "worker-1"
    live = {"new": lab.source}
    lab.c.machine = Row(get=live.__getitem__, list=lambda: list(live.values()))
    lab.save = lambda event: None
    room = {"limit": 8 << 30, "used": 0}
    monkeypatch.setattr(dev, "pool", lambda _: {"hosts": dict.fromkeys(dev.WORKERS, room)})

    def record(event, oid, **data):
        lab.record(event, dict(operation_id=oid, project_id="project", inventory={}, **data))

    def add(mid, oid, worker):
        live[mid] = Row(
            id=mid,
            phase="running",
            wanted="running",
            on=worker,
            labels={"hub-role": "machine", "hub-op": oid, "relay-hub": lab.trial},
        )

    return Row(lab=lab, add=add, live=live, record=record)


def operation(oid, kind=None):
    return dict(id=oid, kind=kind or oid, project_id="project")


def archive_task(a):
    a.add("task-vm", "task", "worker-0")
    a.record("task-reconciled", "task", machine_id="task-vm")


def archive_child(a, role):
    a.record(role + "-dispatch", role, source_id="task-vm", worker="worker-1")
    p = a.lab.placement_for(operation(role), "task-vm", "create-machine")
    assert (p.source_worker, p.target_worker) == ("worker-0", "worker-1")
    a.add(role + "-vm", role, "worker-1")
    a.record(role + "-bound", role, machine_id=role + "-vm")


def test_archive_fork_checkpoint_before_receipt_and_four_guest_cap(archive_lab):
    a = archive_lab
    operation_id = operation("task", "fork")
    assert a.lab.placement_for(operation_id, "new", "reserve").target_worker == "worker-0"
    a.add("task-vm", "task", "worker-0")
    assert a.lab.placement_for(operation_id, "task-vm", "create-point").source_worker == "worker-0"
    a.record("task-reconciled", "task", machine_id="task-vm")
    assert a.lab.state["events"][-1]["worker"] == "worker-0"
    with pytest.raises(ReviewRequired, match="repeated"):
        a.lab.placement_for(operation_id, "new", "create-machine")
    for role in ("qa", "preview"):
        archive_child(a, role)
    a.record("freeze-dispatch", "freeze")
    freeze = operation("freeze", "archive_freeze")
    assert a.lab.placement_for(freeze, "preview-vm", "capture").source_worker == "worker-1"
    with pytest.raises(ReviewRequired, match="limit"):
        a.lab.placement_for(freeze, "preview-vm", "create-machine")
    with pytest.raises(ReviewRequired, match="Stale"):
        a.lab.placement_for(operation_id, "task-vm", "capture")
    a.lab.state["archive_trial"] = 1  # bool only
    with pytest.raises(ReviewRequired, match="limit"):
        a.lab.placement_for(freeze, "preview-vm", "inspect")


def test_archive_detached_source_keeps_recorded_worker(archive_lab):
    a = archive_lab
    archive_task(a)
    archive_child(a, "preview")
    del a.live["task-vm"]
    a.record("release-dispatch", "release")
    p = a.lab.placement_for(operation("release", "archive_release"), "task-vm", "stop")
    assert p.target_worker == a.live["preview-vm"].on
    del a.live["preview-vm"]
    a.record("restore-dispatch", "restore", source_id="preview-vm", worker="worker-0")
    p = a.lab.placement_for(operation("restore"), "preview-vm", "create-machine")
    assert (p.source_worker, p.target_worker) == ("worker-1", "worker-0")
    with pytest.raises(ReviewRequired):
        a.lab.placement_for(operation("restore"), "task-vm", "create-machine")
    with pytest.raises(ReviewRequired):
        a.lab.placement_for(operation("restore", "qa"), "preview-vm", "capture")


@pytest.mark.parametrize("drift", ["worker", "binding", "labels", "duplicate", "phase", "retained"])
def test_archive_rechecks_all_live_owners(archive_lab, drift):
    a = archive_lab
    archive_task(a)
    if drift == "worker":
        a.live["task-vm"].on = "worker-1"
    elif drift == "binding":
        a.lab.state["events"][-1]["worker"] = "worker-1"
    elif drift == "labels":
        a.live["task-vm"].labels["hub-op"] = "base"
    elif drift == "duplicate":
        a.add("another", "task", "worker-0")
    elif drift == "phase":
        a.live["task-vm"].phase = "starting"
    else:
        a.add("retained", "task", "worker-0")
    with pytest.raises(ReviewRequired):
        a.lab.placement_for(operation("task"), "new", "inspect")


@pytest.mark.parametrize(
    "event,role,action,arg",
    [
        ("task-write", "task", "write", "a"),
        ("qa-advance", "qa", "advance", ""),
        ("preview-write", "preview", "write", "b"),
        ("preview-advance", "preview", "advance", ""),
    ],
)
def test_archive_guest_dispatch_is_one_shot_and_bound(
    archive_lab, monkeypatch, event, role, action, arg
):
    a = archive_lab
    lab = a.lab
    archive_task(a)
    if role != "task":
        archive_child(a, role)
    mid = role + "-vm"
    calls = []
    monkeypatch.setattr(dev, "guest", lambda c, *args: calls.append(args))
    with pytest.raises(ReviewRequired):
        lab.guest(mid, action, arg)
    a.record(event, role, machine_id=mid)
    for machine, command, value in (("new", action, arg), (mid, action, "c"), (mid, "seed", "")):
        with pytest.raises(ReviewRequired):
            lab.guest(machine, command, value)
    lab.guest(mid, action, arg)
    with pytest.raises(ReviewRequired):
        lab.guest(mid, action, arg)
    assert calls == [(mid, action, arg)]
