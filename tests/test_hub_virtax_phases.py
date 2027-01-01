import json
import time
from types import SimpleNamespace as Obj

import pytest

from scripts import hub_virtax_phases as drills
from server.provider import ReviewRequired


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"connection": 0},
        {"cron": True},
        {"stage": "before"},
        {"nonce": "b" * 64},
        {"retry": True},
        {"extra": 0},
    ],
)
def test_exact_reply(change):
    nonce = "a" * 64
    row = dict(nonce=nonce, stage="waiting", cron=False, retry=False, connection=False)
    if not change:
        assert drills.verified_result(json.dumps(row), "waiting", nonce, False) == row
        return
    row.update(change)
    with pytest.raises(ReviewRequired):
        drills.verified_result(json.dumps(row), "waiting", nonce, False)


def lab():
    original = Obj(id="original", phase="stopped", wanted="stopped", on=None)
    machines = [original]
    api = Obj(
        list=lambda labels=None: [
            v for v in machines if labels is None or getattr(v, "labels", {}) == labels
        ],
        get=lambda i: next(v for v in machines if v.id == i),
    )
    t = Obj(
        client=Obj(port=Obj(list=lambda: []), machine=api),
        trial="trial",
        verify=lambda: None,
        intent=lambda _: None,
        layout=dict(subjects=[1, 2, 3], deadline=time.time() + 500),
    )
    state = dict(
        trial=t.trial,
        subjects=t.layout["subjects"],
        batch="abcd" * 6,
        inventory={"machine": ["original"]},
        resources=[],
    )
    events = []
    return drills.Session(t, state, lambda _, ev, s: events.append(ev)), machines, events


def test_known_guest_limit_and_pressure(monkeypatch):
    s, ms, _ = lab()
    hosts = {k: dict(used=1, limit=drills.DRILL_HEADROOM + 2) for k in (drills.TARGET, drills.SOURCE)}
    monkeypatch.setattr(drills, "pool", lambda _: dict(hosts=hosts))
    s.check(launch=True)
    hosts[drills.SOURCE]["used"] += 2
    with pytest.raises(ReviewRequired, match="headroom"):
        s.check(launch=True)
    hosts[drills.SOURCE]["used"] = 1
    for i in range(3):
        ms.append(Obj(id=str(i), phase="running", wanted="running"))
        with pytest.raises(ReviewRequired, match="Unexpected guests"):
            s.check()
        s.state["resources"].append(dict(kind="machine", id=str(i), removed=False))
    s.check()
    with pytest.raises(ReviewRequired, match="guest limit"):
        s.check(launch=True)


@pytest.mark.parametrize("running", [True, False])
def test_lost_create_receipt_does_not_adopt_original(running):
    s, ms, events = lab()
    row = dict(kind="machine", part="before", id=None, removed=False)
    s.state["resources"].append(row)
    ms[0].labels = s.labels("before")
    with pytest.raises(ReviewRequired, match="unowned"):
        s.release()
    ms[0].labels = {}
    with pytest.raises(ReviewRequired, match="uncertain"):
        s.release()
    vm = Obj(id="clone", phase="running", on=drills.TARGET, wanted="running", labels=s.labels("before"))
    if not running:
        vm.phase, vm.on = "stopped", None
    ms.append(vm)

    def stop(ident, force, wait):
        assert ident == "clone" and force and wait
        vm.phase = vm.wanted = "stopped"
        vm.on = None

    s.c.machine.stop = stop
    s.c.machine.remove = lambda i: ms.remove(s.c.machine.get(i))
    s.release()
    s.release()
    assert [m.id for m in ms] == ["original"]
    assert events == ["reconciled:before", "stop:before", "remove:before", "removed:before"]


def test_preflight_network_and_witness(monkeypatch):
    s, ms, _ = lab()
    net = Obj(id="test", extern=None, labels=s.labels("before-net"))
    s.c.network = Obj(get=lambda _: net)
    s.c.machine.list = lambda network: []
    s.network(net, set())
    net.extern = "attached"
    with pytest.raises(ReviewRequired, match="Network"):
        s.network(net, set())
    monkeypatch.setattr(drills, "access", lambda *_: '{"sample":"request"}\n{"sample":"retry"}\n')
    with pytest.raises(ReviewRequired, match="witness"):
        drills.witness(None, None, ["request"])
