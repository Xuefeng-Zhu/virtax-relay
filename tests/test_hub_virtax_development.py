"""Fail closed before touching a retained W1 machine, disk or Point."""

from types import SimpleNamespace as Row

import pytest

from scripts import hub_virtax_development as dev
from server.provider import ReviewRequired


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
