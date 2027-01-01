"""Exercise the opt-in live driver with local PostgreSQL and the disconnected SDK inventory."""

import json
from dataclasses import replace

import pytest
import virtax
from test_hub_controller import database as database
from test_hub_controller import hub as hub
from test_hub_workspace_points import Inventory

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
