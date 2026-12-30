"""No cloud. Fake SDK, real command ledger and recovery decisions."""

import time
import uuid
from unittest.mock import Mock

import pytest
import virtax
from fastapi.testclient import TestClient

from scripts.pair_service import application
from server.controller import Conflict
from server.db import DB
from server.local import postgres
from server.pair_pool import NODES, SOURCE, TARGET, PinnedMachines, Trial
from server.provider import Emulator, ReviewRequired


class Adapter:
    endpoint = "cluster:local-only@loopback"
    active = SOURCE
    failed = False

    def __init__(self, db):
        self.calls = []
        self.emulator = Emulator(db)

    def apply(self, kind, oid, args, *, recover, record=None):
        self.calls.append(kind)
        data = self.emulator.apply(kind, oid, args, recover=recover)
        if kind == "checkpoint":
            return {"point_id": data["point_id"]}
        if data.get("machine_id"):
            data["disk_id"] = "fake-" + oid
        if data.get("worker_id"):
            data["worker_id"] = self.active
        return data

    def inspect_pool(self):
        return dict(
            version="0.1.25",
            pool_bytes=30 << 30,
            nodes=[dict(id=name, health="alive", cpu=4, memory_mib=7774) for name in NODES],
        )

    def health(self):
        return {SOURCE: "dead" if self.failed else "alive", TARGET: "alive"}

    def check_points(self, branch, rows):
        assert all(r["branch_id"] == branch["id"] for r in rows)

    def empty(self):
        return dict(machines=0, points=0, writable=0, frozen=0)


@pytest.fixture
def lab(tmp_path):
    with postgres(tmp_path / "pg") as url:
        database = DB(url)
        yield Trial(database, Adapter(database), tmp_path)


def wait(lab, stage):
    for _ in range(260):
        state = lab.read()
        if state["stage"] == stage:
            return state
        assert state["stage"] != "blocked", state
        time.sleep(0.04)
    raise AssertionError(stage)


def test_standby_restores_only_after_dead_and_replays_the_missing_edit(lab):
    h = {"Host": "127.0.0.1", "X-Relay-Profile": "atlas-owner"}
    with TestClient(application(lab), headers=h) as client:

        def send(name, payload, key=None, code=202):
            r = client.post(
                "/api/" + name, json=payload, headers={"Idempotency-Key": key or str(uuid.uuid4())}
            )
            assert r.status_code == code
            return r.json()

        job = {"task": "duration"}
        assert client.get("/api/state", headers={"X-Relay-Profile": "cedar-owner"}).status_code == 403
        send("run", job, code=409)
        send("link", {"nodes": [TARGET]}, code=422)
        send("link", {"nodes": NODES})
        send("failover", {}, code=422)
        key = str(uuid.uuid4())
        rid = send("run", job, key)["run_id"]
        assert send("run", job, key)["run_id"] == rid
        send("run", job, code=409)
        send("release", {}, code=409)
        armed = wait(lab, "armed")
        assert armed["source"]["progress"] == 3 and [p["progress"] for p in armed["points"]] == [1, 2]
        assert "restore" not in lab.adapter.calls
        lab.adapter.failed = True
        done = wait(lab, "complete")
        assert done["chosen"] == armed["points"][-1]["id"]
        assert done["restored"]["progress"] == 2 and done["final"]["progress"] == 3
        assert done["final"]["sha256"] == armed["source"]["sha256"]
        assert done["final"]["marker"] == armed["source"]["marker"]
        assert done["generation"] == 2 and done["worker"] == TARGET and done["safe_to_drain"] is False
        assert lab.adapter.calls.count("mutate") == 3 and lab.adapter.calls.count("restore") == 1
        lab.adapter.failed = False
        wait(lab, "rejoined")
        send("release", {})
        wait(lab, "released")
        with lab.db.connect() as db:
            assert not db.execute("SELECT 1 FROM resources WHERE NOT destroyed").fetchone()
            assert (
                db.execute("SELECT status FROM operations WHERE request_key='deny-stale'").fetchone()[
                    "status"
                ]
                == "denied"
            )
            assert not db.execute("SELECT allowed FROM policies WHERE version=2").fetchone()["allowed"]


def test_no_implicit_placement_or_fork():
    api = Mock()
    machine = PinnedMachines(api)
    start = virtax.FromOci(disk="dsk_1")
    restore = virtax.FromPoint(point="pnt_1", disk="dsk_2")
    machine.create(start, labels={"relay-kind": "start"})
    assert api.create.call_args.kwargs["on"] == SOURCE
    machine.create(restore, labels={"relay-kind": "restore", "relay-point": "pnt_1"})
    assert api.create.call_args.kwargs["on"] == TARGET
    for wrong in ["start", "restore", "fork"]:
        with pytest.raises(ReviewRequired):
            machine.create(restore, labels={"relay-kind": wrong, "relay-point": "other"})
    assert api.create.call_count == 2


def test_changed_point_inventory_cannot_arm_a_replacement(lab):
    lab.command("link", "1")
    lab.command("run", "2")
    wait(lab, "armed")

    def unavailable(*_):
        raise Conflict("Point no longer ready")

    lab.adapter.check_points = unavailable
    lab.adapter.failed = True
    wait(lab, "blocked")
    assert "restore" not in lab.adapter.calls
