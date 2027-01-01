"""Nonproduction host controller, including crash recovery after actual route changes."""

import copy
import json
import secrets
from dataclasses import replace

import pytest

from server.hub_build import SERVICES, northwind_services, revision
from server.hub_host import HostingError, HostIntent, HostManager, Unhealthy


def rev(version):
    images = {k: "sha256:" + c * 64 for k, c in zip(("web", "api", "worker"), "abc", strict=True)}
    return revision(northwind_services(images, version))


def op():
    return HostIntent(secrets.token_hex(10), "northwind", "dev", 1, "owner", "private-lease")


class Runtime:
    scope = ("northwind", "dev", 1)

    def __init__(self):
        self.current = None
        self.started_count = 0
        self.launched = []
        self.switched = []
        self.retired = []
        self.unhealthy = set()

    @staticmethod
    def target(desired):
        return desired["id"]

    def read_route(self):
        return self.current

    def ensure(self, desired):
        self.launched.append(self.target(desired))
        self.current = self.target(desired)

    def prepare(self, desired):
        if self.target(desired) in self.unhealthy:
            raise Unhealthy
        self.launched.append(self.target(desired))

    def switch(self, expected, new):
        assert self.current == expected
        self.switched.append(new)
        self.current = new

    def discard(self, target):
        assert self.current != target
        self.retired.append(target)

    def inspect(self, desired):
        if self.target(desired) in self.unhealthy:
            raise Unhealthy
        return dict(ready=True, target=self.current, services={s: {"ready": True} for s in SERVICES})

    def started(self, service):
        return self.started_count

    def restart(self, service):
        self.started_count += 1

    def logs(self, service):
        return [{"version": self.current}]

    def verify_point(self, point, desired):
        return point["kind"] == "development" and point["revision_id"] == desired["id"]


@pytest.fixture
def manager():
    def journal(intent, event, data):
        assert intent.lease not in json.dumps(data)

    return HostManager(Runtime(), state={}, journal=journal, guard=lambda _, action: True)


def test_replay_identity_revision_and_generation_fence(manager):
    first = op()
    manager.ensure(first, rev(41))
    manager.ensure(first, rev(41))
    assert manager.runtime.launched == [rev(41)["id"]]
    manager.restart(op(), "web")
    for stale in (replace(op(), generation=2), replace(op(), project_id="other")):
        assert manager.logs(stale, "web") == []
        with pytest.raises(HostingError):
            manager.restart(stale, "web")
    assert manager.runtime.started_count == 1
    changed = rev(42)
    changed["services"]["api"]["command"] = ["changed"]
    with pytest.raises(HostingError):
        manager.deploy(op(), changed)
    with pytest.raises(HostingError):
        manager.restart(first, "web")
    assert manager.logs(op(), "web")[0]["environment_id"] == "dev"


def test_interrupted_worker_rechecks_inventory(manager, monkeypatch):
    manager.ensure(op(), rev(41))
    delivery = op()
    switch = manager.runtime.switch

    def lost(old, new):
        switch(old, new)
        raise InterruptedError

    monkeypatch.setattr(manager.runtime, "switch", lost)
    with pytest.raises(InterruptedError):
        manager.deploy(delivery, rev(42))
    with pytest.raises(HostingError, match="pending"):
        manager.restart(op(), "api")
    manager.state = json.loads(json.dumps(manager.state))
    assert manager.deploy(delivery, rev(42)) == manager.deploy(delivery, rev(42))
    assert manager.runtime.switched == [rev(42)["id"]]
    assert manager.runtime.retired == [rev(41)["id"]]


def test_failed_candidate_does_not_change_baseline(manager):
    manager.ensure(op(), rev(42))
    point = dict(kind="development", point_id="pt", revision_id=rev(42)["id"], seed="lab")
    base = manager.publish_base(op(), 42, point)
    manager.runtime.unhealthy.add(rev(43)["id"])
    assert manager.deploy(op(), rev(43))["rejected"] == rev(43)["id"]
    assert manager.runtime.switched == [] and manager.recommended("northwind") == base
    with pytest.raises(HostingError):
        manager.publish_base(op(), 43, point | {"kind": "production"})
    manager.runtime.unhealthy.clear()
    manager.deploy(op(), rev(43))
    v43 = point | {"revision_id": rev(43)["id"], "point_id": "pt43"}
    with pytest.raises(HostingError):
        manager.publish_base(op(), 42, v43)
    assert manager.recommended("northwind") == base
    manager.publish_base(op(), 43, v43)
    assert manager.recommended("northwind")["version"] == 43


def test_post_switch_failure_restores_prior_target(manager):
    manager.ensure(op(), rev(41))
    switch = manager.runtime.switch

    def degraded(old, new):
        switch(old, new)
        manager.runtime.unhealthy.add(rev(42)["id"])

    manager.runtime.switch = degraded
    result = manager.deploy(op(), rev(42))
    assert result["rejected"] == rev(42)["id"] and result["target"] == rev(41)["id"]
    assert manager.runtime.switched == [rev(42)["id"], rev(41)["id"]]


def test_stale_lease_at_switch_and_wrong_inventory(manager):
    manager.ensure(op(), rev(41))
    manager.guard = lambda _, action: action != "switch"
    delivery = op()
    with pytest.raises(HostingError, match="lease"):
        manager.deploy(delivery, rev(42))
    assert manager.runtime.switched == []
    manager.runtime.current = "foreign"
    with pytest.raises(HostingError, match="route"):
        manager.deploy(delivery, rev(42))


def test_lost_restart_does_not_repeat(manager):
    manager.ensure(op(), rev(41))
    delivery = op()

    def interrupted(service):
        manager.runtime.started_count += 1
        raise TimeoutError

    manager.runtime.restart = interrupted
    with pytest.raises(TimeoutError):
        manager.restart(delivery, "api")
    manager.state = copy.deepcopy(manager.state)
    assert manager.restart(delivery, "api")["ready"]
    assert manager.runtime.started_count == 1
