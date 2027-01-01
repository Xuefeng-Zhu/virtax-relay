"""No VM or API. Exercise the native Fleet gate with the existing synthetic provider."""

import time
from unittest.mock import Mock

import pytest

from server.access import Access
from server.compute import CloudManifest
from server.controller import Conflict, Worker
from server.db import DB
from server.fleet import Fleet
from server.jobs import Action
from server.local import postgres
from server.native_pool import NativePool
from server.provider import Emulator, ReviewRequired

OWNER = Access("atlas", "owner", True)
OPERATOR = Access("atlas", "operator", True)
JOB = CloudManifest(
    title="Native test",
    task="duration",
    model="fixture",
    budget=1,
    deadline_seconds=600,
    pool_id="linux",
    pool_generation=1,
)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    with postgres(tmp_path / "native") as url:
        database = DB(url)
        database.migrate()
        adapter = Mock(endpoint="one-server:one-trial@local")
        database.bind_native(adapter.endpoint)
        pool = NativePool(adapter, "worker-0", "one-trial")

        def observe():
            pool.last_good = time.monotonic()
            pool.observed = dict(
                id="linux",
                name="Only node",
                compatible=True,
                pool_bytes=25 << 30,
                nodes=[dict(id=pool.node, memory_mib=8000, in_use_mib=950)],
            )
            return pool.observed

        def apply(kind, oid, args, *, recover, record=None):
            result = Emulator(database).apply(kind, oid, args, recover=recover)
            if result.get("worker_id"):
                result["worker_id"] = pool.node
            if kind == "checkpoint":
                result = {"point_id": result["point_id"]}
            return result

        adapter.apply.side_effect = apply
        monkeypatch.setattr(pool, "observe", observe)
        fleet = Fleet(Worker(database, "virtax", pool), 1, 1, cloud=True, native_pool=pool)
        fleet.migrate()
        yield fleet, pool, database


def test_native_fleet_cannot_import_emulator_or_unauthorized_jobs(lab):
    fleet, pool, db = lab
    for actor in (OPERATOR, Access("cedar", "owner", True)):
        with pytest.raises(Conflict):
            pool.configure(db, actor, "bad-link", "link", 0)
    pool.configure(db, OWNER, "grant", "link", 0)
    with pytest.raises(Conflict):
        fleet.post(Access("cedar", "operator", True), "job", JOB)
    for fields in [
        dict(task="invoice"),
        dict(priority="batch"),
        dict(pool_generation=None),
        dict(pool_id="cluster"),
    ]:
        with pytest.raises(Conflict):
            fleet.post(OPERATOR, "job", JOB.model_copy(update=fields))
    rid = fleet.post(OPERATOR, "job", JOB)["id"]
    assert fleet.post(OPERATOR, "job", JOB)["id"] == rid
    with pytest.raises(Conflict):
        fleet.post(OPERATOR, "second", JOB)
    with pytest.raises(Conflict):
        fleet.post(OPERATOR, "forbidden", Action(action="grant"), rid)
    with pytest.raises(RuntimeError, match="dedicated native"):
        other = Worker(db, "emulator", Emulator(db))
        other.ci_folder = "unused"
        Fleet(other, 1, 1, cloud=True).migrate()
    with pytest.raises(ReviewRequired):
        pool.apply("start", "not-issued", {"run_id": rid})


def test_native_heartbeat_reconnect_and_cleanup(lab):
    fleet, pool, db = lab

    def link(action, generation):
        return pool.configure(db, OWNER, f"link-{generation}", action, generation)

    def read():
        with db.connect() as conn:
            return fleet.listing(conn, OPERATOR, rid)

    link("link", 0)
    rid = fleet.post(OPERATOR, "job", JOB)["id"]
    assert fleet.tick()
    assert read()["placement"]["node_id"] == "worker-0"
    with db.connect() as conn:
        conn.execute("UPDATE compute_pools SET last_seen=now()-interval '50 seconds'")
    assert not fleet.tick() and read()["placement"]["status"] == "stale"
    link("disconnect", 1)
    assert not fleet.tick()
    link("reconnect", 2)
    fleet.post(OPERATOR, "pause", Action(action="pause"), rid)
    for _ in range(3):
        fleet.tick()
    assert read()["status"] == "paused"
    fleet.post(OPERATOR, "resume", Action(action="resume"), rid)
    for _ in range(14):
        fleet.tick()
    assert read()["status"] == "review"
    assert read()["actions"] == ["cancel", "revoke", "pause", "select"]
    link("disconnect", 3)
    fleet.post(OPERATOR, "cancel", Action(action="cancel"), rid)
    assert not fleet.tick() and read()["status"] == "cleaning"
    link("reconnect", 4)
    for _ in range(9):
        fleet.tick()
    assert read()["status"] == "cancelled"
    link("disconnect", 5)
    assert link("unlink", 6)["status"] == "unlinked"


def test_both_controller_stages(lab, monkeypatch):
    from scripts.byoc_native import Trial

    fleet, pool, db = lab
    adapter = pool.adapter
    original = adapter.apply.side_effect

    def with_disk(kind, oid, args, **kw):
        result = original(kind, oid, args, **kw)
        if kind in {"start", "fork"}:
            result["disk_id"] = "synthetic"
        return result

    adapter.apply.side_effect = with_disk

    def counts(_):
        with db.connect() as conn:
            n = conn.execute(
                "SELECT count(*) AS n FROM resources WHERE NOT destroyed AND kind='machine'"
            ).fetchone()["n"]
        return dict(machines=n, points=0, writable=n, frozen=0)

    monkeypatch.setattr("scripts.byoc_native.inventory", counts)
    first = Trial(db, pool).start()
    with db.connect() as conn:
        conn.execute("UPDATE compute_pools SET last_seen=now()-interval '48 seconds'")
    final = Trial(db, pool).finish()
    assert final["run"]["id"] == first["run"]["id"]
    assert final["pool"]["generation"] == 5
    assert final["loss"]["operations_after"] == 1
    assert final["selected"]["selected"]["sha256"] == final["run"]["selected"]["sha256"]


@pytest.mark.parametrize("assigned", [True, False])
def test_worker_alias_requires_local_route_and_assignment(monkeypatch, assigned):
    """One-server uses separate control and worker addresses on the same host."""
    from types import SimpleNamespace

    from scripts import compute_check
    from server import native

    control = "10.0.0.1"
    worker_ip = "10.0.0.2"
    adapter = Mock(endpoint="one-server:one-trial@" + control, _local=control)
    member = SimpleNamespace(
        name="worker-0",
        at=worker_ip,
        kind="worker",
        cpus=4,
        memory_total=8 << 30,
        memory_in_use=1 << 30,
        has=SimpleNamespace(architecture="x86-64"),
        membership="serving",
        health="alive",
        placement="included",
    )
    monkeypatch.setattr(
        compute_check,
        "cluster_report",
        lambda *args: (
            [dict(ok=True)],
            SimpleNamespace(build=compute_check.CLUSTER_BUILD, rules=10),
            SimpleNamespace(members=[member]),
            SimpleNamespace(volumes=[], reserve=0),
        ),
    )

    def local(*args):
        if args == ("address", "show"):
            return [
                dict(
                    addr_info=[
                        dict(local=ip) for ip in ([control, worker_ip] if assigned else [control])
                    ]
                )
            ]
        assert args == ("route", "get", worker_ip)
        return [dict(type="local", dev="lo", dst=worker_ip)]

    monkeypatch.setattr(native, "_ip", local)
    pool = NativePool(adapter, "worker-0", "one-trial")
    if assigned:
        assert pool.observe()["nodes"][0]["id"] == "worker-0"
        assert adapter._local == control
    else:
        with pytest.raises(Conflict, match="assigned"):
            pool.observe()
        assert pool.last_good is None
