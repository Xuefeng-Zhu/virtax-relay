"""Bounded application recovery, with no container engine or external access."""

from contextlib import nullcontext
from subprocess import CalledProcessError
from unittest.mock import Mock

import pytest
from test_hub_host import op, rev

from scripts import hub_host_gateway as gateway
from scripts.hub_host_docker import DockerHost
from scripts.hub_recovery import FORMATS
from server.hub import app_recovery, response
from server.hub.identity import Problem, digest
from server.hub_recovery import RecoveryCoordinator


def setup(monkeypatch, action="rollback", service="api"):
    intent = op()
    pid, eid, generation = intent.project_id, intent.environment_id, intent.generation
    db = Mock()
    db.execute.return_value.fetchone.return_value = {"name": service}
    ledger = Mock()
    ledger.connect.return_value = nullcontext(db)
    manifests = {"previous": rev(41), "current": rev(42)}
    monkeypatch.setattr(app_recovery, "_manifest", lambda db, pid, rid: manifests[rid])
    target = "previous" if action == "rollback" else "current"
    runtime = Mock(scope=(pid, eid, generation))
    runtime.recovery_formats.return_value = FORMATS
    runtime.target.side_effect = lambda m: m["id"]
    runtime.read_route.return_value = manifests["current"]["id"]
    runtime.started.side_effect = ["before", "after"]

    runtime.pause_recovery.return_value = "deadline"

    def switch(old, desired, *, deadline):
        assert deadline == "deadline"
        assert old == runtime.read_route.return_value
        runtime.read_route.return_value = desired

    runtime.switch.side_effect = switch
    runtime.inspect.return_value = dict(
        ready=True,
        tls=True,
        target=manifests[target]["id"],
        services={
            n: dict(ready=True, image=v["image"], version=digest(v))
            for n, v in manifests[target]["services"].items()
        },
    )
    request = dict(
        project_id=pid,
        environment_id=eid,
        generation=generation,
        id=intent.operation_id,
        intent=dict(revision_id="current", incident_id="incident"),
    )
    guard = Mock(return_value=True)
    backend = app_recovery.ApplicationBackend(
        ledger,
        lambda _: runtime,
        request,
        dict(action=action, revision_id=target, formats=FORMATS),
        guard,
    )
    engine = RecoveryCoordinator(
        backend,
        state=dict(phase="active", revision_id="current", generation=generation),
        guard=lambda *_: guard(),
        journal=lambda *_: None,
    )
    return backend, lambda: engine.recover(intent, action, target, backend.formats())


@pytest.mark.parametrize("service", ["api", "worker", "web", "cron"])
def test_restart_only_the_affected_process(monkeypatch, service):
    backend, run = setup(monkeypatch, "restart", service)
    assert run()["status"] == "recovered"
    backend.runtime.restart.assert_called_once_with(service)
    backend.runtime.switch.assert_not_called()
    backend.runtime.start.assert_not_called()
    assert backend.actual["revision_id"] == backend.new["id"]
    assert run()["status"] == "recovered"
    backend.runtime.restart.assert_called_once()


@pytest.mark.parametrize("service", ["pg", "redis", "unknown"])
def test_never_restart_a_data_service(monkeypatch, service):
    backend, run = setup(monkeypatch, "restart", service)
    assert run()["status"] == "manual-review"
    backend.runtime.restart.assert_not_called()
    backend.runtime.hold.assert_called_once()


def test_application_rollback_never_migrates_and_checks_target(monkeypatch):
    backend, run = setup(monkeypatch)
    assert run()["status"] == "recovered"
    rt = backend.runtime
    rt.prepare.assert_not_called()
    rt.ensure.assert_not_called()
    rt.start.assert_called_once_with(backend.new, "api")
    rt.health.assert_called_once_with(backend.new)
    rt.switch.assert_called_once_with(backend.source, backend.target, deadline="deadline")
    rt.discard.assert_called_once_with(backend.source)
    assert rt.recovery_formats.call_count == 2
    assert backend.actual["services"]["api"]["image"] == backend.new["services"]["api"]["image"]


@pytest.mark.parametrize(
    "fault", ["unknown", "race", "migrations", "read", "probe", "same_start", "changed_service"]
)
def test_uncertain_compatibility_does_not_switch(monkeypatch, fault):
    backend, run = setup(monkeypatch, "restart" if fault == "same_start" else "rollback")
    rt = backend.runtime
    if fault == "unknown":
        backend.declared = None
    if fault == "race":
        rt.recovery_formats.side_effect = [FORMATS, {}]
    if fault == "migrations":
        rt.recovery_formats.return_value = FORMATS | {"migration": ["unknown"] * 2}
    if fault == "read":
        rt.recovery_formats.side_effect = CalledProcessError(1, "read")
    if fault == "probe":
        rt.health.side_effect = TimeoutError
    if fault == "same_start":
        rt.started.side_effect = ["same"] * 2
    if fault == "changed_service":
        backend.new["services"]["pg"]["image"] = "changed"
    assert run()["status"] == "manual-review"
    rt.hold.assert_called_once_with(backend.source)
    rt.switch.assert_not_called()
    rt.discard.assert_not_called()
    assert backend.actual is None and backend.alert


def test_revoked_after_staging_never_activates(monkeypatch):
    backend, run = setup(monkeypatch)
    backend.runtime.health.side_effect = lambda *_: setattr(
        backend.guard, "side_effect", PermissionError
    )
    with pytest.raises(PermissionError):
        run()
    backend.runtime.switch.assert_not_called()
    backend.runtime.discard.assert_not_called()


def test_wrong_generation_cannot_even_stage(monkeypatch):
    backend, run = setup(monkeypatch)
    backend.runtime.scope = ("northwind", "dev", 2)
    with pytest.raises(Problem):
        run()
    backend.runtime.start.assert_not_called()
    backend.runtime.switch.assert_not_called()


def test_application_hold_is_independent_of_maintenance_deadline(monkeypatch, tmp_path):
    alias = DockerHost.target(rev(41))
    for name in ("HOLD", "ROUTE", "PAUSE"):
        monkeypatch.setattr(gateway, name, tmp_path / name)
    monkeypatch.setattr(gateway, "lock", lambda *a, **k: nullcontext())
    monkeypatch.setattr(gateway, "check", lambda *_: None)
    gateway.publish(alias)
    original = gateway.binding()
    gateway.PAUSE.write_text("0")
    with pytest.raises(ValueError):
        gateway.hold(DockerHost.target(rev(42)))
    with gateway.selected() as selected:
        assert selected == original
    assert gateway.hold(alias) is True
    with pytest.raises(ValueError), gateway.selected():
        pytest.fail("held API should not serve traffic")
    with pytest.raises(ValueError):
        gateway.switch(alias, DockerHost.target(rev(42)), 42)
    assert gateway.binding() == original


@pytest.mark.parametrize("case", ["valid", "unreserved", "expired", "replaced", "held"])
def test_route_switch_consumes_only_a_live_drain(monkeypatch, tmp_path, case):
    old, new = (DockerHost.target(rev(i)) for i in (42, 41))
    for name in ("HOLD", "ROUTE", "PAUSE"):
        monkeypatch.setattr(gateway, name, tmp_path / name)
    monkeypatch.setattr(gateway, "lock", lambda *a, **k: nullcontext())
    monkeypatch.setattr(gateway, "check", lambda *_: None)
    clock = Mock()
    clock.monotonic.return_value = 10
    monkeypatch.setattr(gateway, "time", clock)
    gateway.publish(old)
    original = gateway.binding()
    deadline = gateway.pause(old)
    if case == "valid":
        gateway.switch(old, new, 41, deadline)
        assert not gateway.PAUSE.exists()
        assert gateway.read() == new and gateway.binding()[1] != original[1]
        return
    if case == "expired":
        clock.monotonic.return_value = float(deadline)
    if case == "unreserved":
        deadline = None
    if case == "replaced":
        clock.monotonic.return_value += 1
        gateway.pause(old)
    if case == "held":
        gateway.hold(old)
    with pytest.raises(ValueError):
        gateway.switch(old, new, 41, deadline)
    assert gateway.binding() == original


@pytest.mark.parametrize("fault", ["missing", "drift", "timeout"])
def test_failed_post_switch_observation_holds_the_new_route(monkeypatch, fault):
    backend, run = setup(monkeypatch)
    rt = backend.runtime
    if fault == "missing":
        rt.inspect.side_effect = KeyError("worker")
    if fault == "drift":
        rt.inspect.return_value["services"]["worker"]["image"] = "different"
    if fault == "timeout":
        rt.inspect.side_effect = TimeoutError
    assert run()["status"] == "manual-review"
    assert backend.alert and backend.actual is None
    rt.hold.assert_called_once_with(backend.target)
    rt.discard.assert_not_called()


@pytest.mark.parametrize("drift", ["none", "host", "allocation", "generation", "live_image"])
def test_lookup_uses_application_machine_and_exact_readback(monkeypatch, drift):
    backend, run = setup(monkeypatch)
    assert run()["status"] == "recovered"
    rt = backend.runtime
    rt.current_machine.return_value = "machine"
    rt.recovery_host.return_value = "here"
    allocation = {"vm": "machine", "host": "here"}
    scope = backend.binding
    request = dict(
        id="r",
        digest="d",
        project_id=scope[0],
        environment_id=scope[1],
        generation=scope[2],
        intent=dict(allocation=allocation),
    )
    receipt = dict(
        operation_id="r",
        digest="d",
        external_id="recovery/r",
        host_id="here",
        revision_id="previous",
        writer_generation=scope[2],
        allocation=allocation,
        actual=backend.actual,
    )
    db = Mock()
    db.connect.return_value = nullcontext(Mock())
    lookup = Mock(return_value=allocation)
    driver = response.Recovery(db, None, None, inventory=lookup, application_runtime=lambda _: rt)
    monkeypatch.setattr(response, "_manifest", lambda *_: backend.new)
    monkeypatch.setattr(driver, "_authorized", lambda *_: True)
    journal = Mock(state={"operations": {"r": {"result": receipt}}})
    monkeypatch.setattr(driver, "_journal", lambda *_: journal)
    if drift == "host":
        rt.recovery_host.return_value = "other"
    if drift == "allocation":
        lookup.return_value = {"vm": "different"}
    if drift == "generation":
        receipt["writer_generation"] += 1
    if drift == "live_image":
        rt.inspect.return_value["services"]["api"]["image"] = "other"
    assert driver.lookup(request) == (receipt if drift == "none" else None)
    rt.switch.assert_called_once()
