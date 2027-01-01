"""Exercise the opt-in live driver with local PostgreSQL and the disconnected SDK inventory."""

import json
import time
from dataclasses import replace

import pytest
import virtax
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workspace_points import Inventory

from scripts import hub_virtax_development as dev
from scripts.hub_virtax_workspace import _plan_worker, run
from server.hub.identity import digest
from server.hub.jobs import Runner
from server.hub_build import northwind_services
from server.provider import ReviewRequired


class Lab(Inventory):
    trial = "lab"
    commit_sha = "e" * 40
    services = northwind_services({k: "sha256:" + digest(k) for k in ("web", "api", "worker")}, 42)
    services["cron"]["config_refs"]["API_VERSION"] = "config://api-version/42"

    def __init__(self, fault=None):
        super().__init__()
        self.fault = fault
        self.events = []
        self.unbound, self.source = self.source, None

    def bind(self, oid):
        assert self.source is None
        self.source = self.unbound
        self.source.labels.update(
            {"hub-op": "other" if self.fault == "owner" else oid, "hub-role": "source"}
        )
        self.placement = replace(self.placement, nics=frozenset({"lan"}))
        self.source.shape.devices = [
            d for d in self.source.shape.devices if isinstance(d, virtax.BlockDevice)
        ]
        self.client.network.add(id="source-net", extern=None, labels={})
        self.source.shape.devices.append(
            virtax.NetDevice(name="lan", network="source-net", egress=self.fault == "egress")
        )
        self.guests[self.source.id]["sync"] = self.fault == "sync"

    def record(self, event, data):
        self.events.append((event, json.loads(json.dumps(data))))

    def inventory(self):
        return {
            k: sorted(getattr(self.client, k).items) for k in ("machine", "network", "disk", "point")
        } | {"port": []}

    def guest(self, key, action, arg):
        if self.fault == "leak" and action == "write":
            self.guests[self.source.id]["value"] = arg
        return super().guest(key, action, arg)


def archive_fixture(monkeypatch, fault=None, *, factory=dev.Development):
    backend = Lab()
    backend.verify = lambda: None
    backend.layout = dict(deadline=int(time.time() + 3000), subjects=["ctl", "host-one", "host-two"])
    backend.client.port.list = lambda **kw: []
    machines = backend.client.machine.list
    backend.client.machine.list = lambda **kw: machines(**({"labels": {}} | kw))
    state = dict(
        batch="archive", base_node="worker-1", inventory={"machine": []}, events=[], archive_trial=True
    )
    lab = factory(backend, state, None)
    lab.save = lambda event: None

    def bind(oid):
        backend.bind(oid)
        state["owner"] = oid
        lab.source = backend.source
        lab.source.on = state["base_node"]
        lab.source.labels = lab.labels("source")

    def console(client, mid, action, arg):
        assert client is backend.client
        if action == "advance":
            assert mid != lab.source.id and backend.guests[mid]["orders"] == [1105]
            if fault != "missing":
                backend.guests[mid]["orders"].append(1106)
            return {"ok": True}
        return backend.guest(mid, action, arg)

    lab.bind = bind
    monkeypatch.setattr(
        dev, "pool", lambda c: {"hosts": {h: dict(limit=21 << 30, used=1) for h in dev.WORKERS}}
    )
    monkeypatch.setattr(dev, "guest", console)
    return lab


def test_wake_once_and_share_on_new_worker(hub, monkeypatch):
    from fastapi.testclient import TestClient

    from scripts.hub_virtax_preview import SETTINGS
    from server.hub.api import create_app

    hub.client.close()
    hub.client = TestClient(create_app(hub.database, preview=SETTINGS), base_url=SETTINGS.control_origin)
    lab = archive_fixture(monkeypatch)
    lab.state["wake_trial"] = True
    result = run(hub, lab, wake=True)
    wake = result["wake"]
    assert wake["restored"] and wake["revoked"] and wake["shared_write"]
    assert len(lab.t.requests) == 4 and len(lab.t.cuts) == 3
    assert lab.t.guests[wake["machine_id"]]["orders"] == [1105, 1106]
    assert lab.t.guests[wake["machine_id"]]["value"] == "a"
    assert lab.t.guests[result["machine_id"]]["orders"] == [1105]
    assert lab.t.cuts[wake["point_id"]]["value"] == "b"
    assert len(lab.inventory()["machine"]) == 4
    assert not any(
        secret in json.dumps(lab.state) for secret in (hub.token, hub.dev, hub.dev2, '"ticket"')
    )


def test_archive_restore(hub, monkeypatch):
    lab = archive_fixture(monkeypatch)
    result = run(hub, lab, archive=True)
    archive = result["archive"]
    assert archive["source_released"] and archive["sample_only"]
    assert len(lab.t.cuts) == 4 and len(lab.t.requests) == 5
    assert len(lab.inventory()["machine"]) == 4
    assert len(set(archive["restored"].values())) == len(set(archive["points"].values())) == 2
    for eid, mid in archive["restored"].items():
        guest = lab.t.guests[mid]
        assert guest == lab.t.cuts[archive["points"][eid]]
        assert (guest["value"], guest["orders"]) == (
            ("a", [1105]) if eid == result["environment_id"] else ("b", [1105, 1106])
        )
    for secret in (hub.token, hub.dev, hub.dev2):
        assert secret not in json.dumps(lab.state)


def test_archive_without_qa_write(hub, monkeypatch):
    lab = archive_fixture(monkeypatch, "missing")
    with pytest.raises(ReviewRequired, match="Unconfirmed archive step"):
        run(hub, lab, archive=True)
    assert lab.state["events"][-1]["event"] == "qa-advance"
    assert len(lab.t.requests) == 2 and len(lab.t.cuts) == 2


@pytest.mark.parametrize("resume", [True, False])
def test_workspace(hub, resume):
    lab = Lab()
    result = run(hub, lab, resume=resume)
    assert result["plan_requests"] == 10 and result["resumed"] == resume
    assert len(lab.requests) == 1 + int(resume)
    assert len(lab.cuts) == 2 + int(resume)
    assert lab.guests[lab.source.id]["value"] == "base"
    assert lab.guests[result["machine_id"]]["value"] == "a"
    assert [e for e, _ in lab.events].count("task-held") == 1
    assert lab.events[-1][0] == "verified"
    for secret in (hub.token, hub.dev, hub.dev2):
        assert secret not in json.dumps(lab.events)


@pytest.mark.parametrize("fault", ["sync", "egress", "owner", "leak"])
def test_workspace_refuses_unsafe_input(hub, fault):
    lab = Lab(fault)
    with pytest.raises(ReviewRequired):
        run(hub, lab)
    assert len(lab.requests) == int(fault == "leak")
    assert not any(e == "verified" for e, _ in lab.events)


def test_expired_exploration_cannot_rerun(hub):
    class Abandoned(BaseException):
        pass

    def abandon():
        raise Abandoned()

    def crash(h, lab, oid, *args):
        worker = _plan_worker(h, lab, *args, drop=True, on_explored=abandon)
        worker.runner = Runner(h.database, seconds=0.6)
        with pytest.raises(Abandoned):
            worker.tick(oid)
        with h.database.connect() as db:
            assert (
                db.execute("SELECT status FROM hub_operation WHERE id=%s", (oid,)).fetchone()["status"]
                == "running"
            )

    lab = Lab()
    result = run(hub, lab, crash=crash)
    assert result["worker_crash"] is True
    assert len(lab.requests) == 1 and len(lab.cuts) == 2
    events = [name for name, _ in lab.events]
    assert (
        events.index("task-worker-exited") < events.index("task-held") < events.index("task-reconciled")
    )
