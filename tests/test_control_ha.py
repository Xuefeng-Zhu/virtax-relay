"""Three Relay schedulers, private PostgreSQL and a simulated control/worker election.

This tests dispatch and fencing. The fixture switches a writer identity over a
single local ledger and uses the in-database SDK double, without native hosts.
"""

import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import virtax
from test_pair_pool import Adapter

from scripts.ha import controller
from server import control_ha as ha
from server import ha_writer, native
from server.controller import Conflict
from server.db import DB
from server.local import postgres
from server.provider import ReviewRequired

LAYOUT = ha.Placement(
    controls=("10.4.0.1", "10.4.0.2", "10.4.0.3"),
    workers=("10.4.0.4", "10.4.0.5", "10.4.0.6"),
    origin=2,
)


def cluster():
    return SimpleNamespace(
        leader="ctl-2",
        controls=[
            SimpleNamespace(name=name, at=ip, held=False) for name, ip in LAYOUT.control_map.items()
        ],
        members=[
            SimpleNamespace(
                kind="worker",
                name=name,
                at=ip,
                health="alive",
                membership="serving",
                placement="included",
                held=False,
            )
            for name, ip in LAYOUT.worker_map.items()
        ],
    )


@pytest.fixture
def connect(monkeypatch):
    def create(nodes, index=0, layout=LAYOUT, provider=ha.QuorumAdapter):
        local = LAYOUT.controls[index]
        client = Mock()
        client.cluster.nodes.return_value = nodes
        monkeypatch.setenv("VIRTAX_API_KEY", "local-test-fixture")
        monkeypatch.setattr(native, "configuration", lambda: "cluster:local-test@" + local)
        monkeypatch.setattr(virtax, "Client", lambda *a, **kw: client)
        return provider() if provider is native.NativeProvider else provider(layout)

    return create


@pytest.mark.parametrize(
    "changes",
    [
        {"origin": True},
        {"origin": 3},
        {"origin": -1},
        {"controls": LAYOUT.controls[:2]},
        {"workers": LAYOUT.workers + ("10.4.0.7",)},
        {"workers": LAYOUT.controls},
        {"controls": ("10.4.0.1", "10.4.0.1", "10.4.0.2")},
        *[
            {"workers": LAYOUT.workers[:2] + (bad,)}
            for bad in ("127.0.0.1", "8.8.8.8", "169.254.0.1", "::1", "invalid")
        ],
    ],
)
def test_layout_refuses_unpinned_or_ambiguous_topology(changes):
    with pytest.raises(ValueError):
        replace(LAYOUT, **changes)


@pytest.mark.parametrize(
    "change",
    [
        lambda n: setattr(n, "leader", None),
        lambda n: setattr(n, "leader", "ctl-9"),
        lambda n: setattr(n.controls[2], "held", True),
        lambda n: setattr(n.controls[1], "at", LAYOUT.controls[0]),
        lambda n: setattr(n.members[2], "at", LAYOUT.workers[1]),
        lambda n: setattr(n.members[1], "name", "worker-0"),
        lambda n: n.controls.pop(),
        lambda n: n.members.append(n.members[0]),
    ],
)
def test_unconfirmed_membership_cannot_authorize_dispatch(change, connect):
    nodes = cluster()
    adapter = connect(nodes)
    change(nodes)
    with pytest.raises(ReviewRequired):
        adapter.health()


def test_recovery_needs_a_new_leader_and_an_eligible_target(connect):
    nodes = cluster()
    adapter = connect(nodes)
    assert adapter.source == "worker-2" and adapter.target == "worker-0"
    with pytest.raises(ReviewRequired):
        adapter._verify_topology("restore", {})
    nodes.leader = "ctl-1"
    nodes.members[2].health = "dead"
    assert adapter._verify_topology("restore", {}) == "ctl-1"
    assert adapter.health() == {"worker-0": "alive", "worker-1": "alive", "worker-2": "dead"}
    nodes.members[0].held = True
    with pytest.raises(Conflict):
        adapter.health()


def test_single_control_provider_still_rejects_a_quorum(connect):
    nodes = cluster()
    single = connect(nodes, 2, provider=native.NativeProvider)
    with pytest.raises(ReviewRequired, match="single elected"):
        single._verify_topology("inspect", {})
    nodes.controls = nodes.controls[2:]
    single._verify_topology("inspect", {})
    with pytest.raises(ReviewRequired):
        connect(nodes, 2)._verify_topology("inspect", {})


def test_eligibility_requires_a_consistent_snapshot_and_converged_failover(connect):
    nodes = cluster()
    origin, standby = connect(nodes, 2), connect(nodes, 1)
    assert origin.eligible() and not standby.eligible()
    origin.client.cluster.nodes.assert_called_once()
    standby.client.cluster.nodes.assert_called_once()
    nodes.leader = "ctl-0"
    assert not origin.eligible() and not standby.eligible()
    nodes.members[2].health = "suspect"
    assert not standby.eligible()
    nodes.members[2].health = "dead"
    assert standby.eligible() and not origin.eligible()
    nodes.members[1].health = "dead"
    assert not standby.eligible()
    nodes.members[1].health = "alive"
    nodes.leader = "ctl-2"
    assert not standby.eligible() and not origin.eligible()


def test_cached_registry_rechecks_election_and_target_before_each_claim(connect):
    nodes = cluster()
    adapter = connect(nodes, 1)
    replica = ha.Replica(MagicMock(), adapter, "ctl-1")
    replica.registry = {ha.ACTIVITY: Mock()}
    replica.engine = Mock()
    nodes.members[2].health = "dead"
    assert not replica.tick()
    nodes.leader = None
    assert not replica.tick()
    nodes.leader = "ctl-0"
    nodes.members[0].held = True
    assert not replica.tick()
    replica.engine.tick.assert_not_called()
    nodes.members[0].held = False
    assert replica.tick()
    replica.engine.tick.assert_called_once()


def test_endpoint_binds_the_installation_and_routes_machines_across_leader_changes(connect):
    nodes = cluster()
    initial = connect(nodes, 2)
    initial.client.machine.create(virtax.FromOci(disk="dsk_1"), labels={"relay-kind": "start"})
    assert initial.client.client.machine.create.call_args.kwargs["on"] == "worker-2"
    nodes.leader = "ctl-1"
    nodes.controls.reverse()
    nodes.members.reverse()
    replacement = connect(nodes, 1)
    assert replacement._verify_topology("restore", {}) == "ctl-1"
    assert replacement.endpoint == initial.endpoint
    assert connect(nodes, 0, replace(LAYOUT, origin=1)).endpoint != initial.endpoint
    replacement.client.machine.create(
        virtax.FromPoint(point="pnt_1", disk="dsk_2"),
        labels={"relay-kind": "restore", "relay-point": "pnt_1"},
    )
    assert replacement.client.client.machine.create.call_args.kwargs["on"] == "worker-0"
    with pytest.raises(ValueError):
        connect(nodes, 0, replace(LAYOUT, controls=("10.4.0.40", *LAYOUT.controls[1:])))


@pytest.mark.parametrize(
    "address,writable",
    [(None, True), (LAYOUT.controls[0], False), (LAYOUT.controls[1], True)],
)
def test_wrong_or_read_only_postgres_is_closed(monkeypatch, address, writable):
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = dict(address=address, writable=writable)
    monkeypatch.setattr(DB, "connect", lambda self: connection)
    with pytest.raises(ha_writer.Standby):
        ha_writer.LocalWriter("unused", LAYOUT.controls[0]).connect()
    connection.close.assert_called_once()


def test_local_writable_postgres_returns_the_checked_connection(monkeypatch):
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = dict(
        address=LAYOUT.controls[1], writable=True
    )
    monkeypatch.setattr(DB, "connect", lambda self: connection)
    assert ha_writer.LocalWriter("unused", LAYOUT.controls[1]).connect() is connection
    connection.close.assert_not_called()


class AbruptExit(BaseException):
    """Leave the original lease outstanding without a failure confirmation."""


def test_promoted_writer_recovers_the_same_point_after_an_independent_control_election(
    tmp_path, monkeypatch, connect
):
    nodes = cluster()
    with postgres(tmp_path / "ledger") as url:
        # Local PostgreSQL listens only on a private Unix socket, with no server IP.
        with DB(url).connect() as db, pytest.raises(ha_writer.Standby):
            ha_writer.writer(db)
        primary = LAYOUT.controls[2]
        monkeypatch.setattr(ha_writer, "writer", lambda db: primary)
        monkeypatch.setattr(controller, "writer", lambda db: primary)
        sdk = Adapter(DB(url))
        replicas = []
        for index, address in enumerate(LAYOUT.controls):
            adapter = connect(nodes, index)
            adapter.inspect_pool = sdk.inspect_pool
            adapter.check_points = sdk.check_points
            adapter.empty = sdk.empty

            def invoke(kind, *args, adapter=adapter, **kwargs):
                adapter._verify_topology(kind, {})
                sdk.active = adapter.active
                return sdk.apply(kind, *args, **kwargs)

            adapter.apply = invoke
            replicas.append(
                ha.Replica(
                    ha_writer.LocalWriter(url, address), adapter, f"ctl-{index}", lease_seconds=1.5
                )
            )
        target, promoted, source = replicas
        source.engine.migrate()
        rid = ha.submit(source.engine, "atlas", "request", drill=True)
        for standby in (target, promoted):
            with pytest.raises(ha_writer.Standby):
                standby.tick()
        assert not sdk.calls
        with monkeypatch.context() as fault:
            # Interrupt only the drill's parked continuation after the Point commits.
            fault.setattr(ha, "time", SimpleNamespace(sleep=Mock(side_effect=AbruptExit)))
            with pytest.raises(AbruptExit):
                source.tick()
        before = source.engine.describe("atlas", rid)
        receipt = before["steps"][ha.CAPTURE]["output"]
        assert before["steps"][ha.STEP]["status"] == "running"
        assert receipt["worker_id"] == "worker-2" and receipt["ready"]
        armed = controller.observe(DB(url), target.adapter, rid)
        assert armed["armed"] and armed["source"] == receipt
        assert armed["primary"] == 2 and armed["control"] == "ctl-2"
        # The PostgreSQL election can finish before Virtax has a leader.
        primary = LAYOUT.controls[1]
        nodes.members[2].health = "dead"
        nodes.leader = None
        assert not promoted.tick()
        assert promoted.registry is None
        for standby in (source, target):
            with pytest.raises(ha_writer.Standby):
                standby.tick()
        assert "restore" not in sdk.calls
        nodes.leader = "ctl-0"
        deadline = time.monotonic() + 10
        while not promoted.tick():
            assert time.monotonic() < deadline, "Lease did not become eligible"
            time.sleep(0.05)
        run = promoted.engine.describe("atlas", rid)
        assert run["status"] == "succeeded"
        assert ha.submit(promoted.engine, "atlas", "request", drill=True) == rid
        assert run["steps"][ha.CAPTURE]["output"] == receipt
        restored = run["steps"][ha.RESTORE]["output"]
        assert restored["state"] == receipt["state"]
        assert restored["worker_id"] == "worker-0" and restored["generation"] == 2
        assert run["output"]["state"]["progress"] == 3
        assert run["output"]["state"]["passed"] == run["output"]["state"]["total"] == 8
        assert sdk.calls == ["start", "mutate", "inspect", "checkpoint", "restore", "mutate"]
        history = promoted.engine.history("atlas", rid)
        assert [e["detail"]["worker"] for e in history if e["kind"] == "claimed"] == ["ctl-2", "ctl-1"]
        assert [e["path"] for e in history if e["kind"] == "reused"] == [ha.CAPTURE]
        after = controller.observe(DB(url), target.adapter, rid)
        assert after["primary"] == 1 and after["control"] == "ctl-0"
        assert after["source"] == receipt and after["restored"] == restored
        assert after["final"] == run["output"] and after["history"] == history
        assert [op["kind"] for op in after["operations"]] == [
            "start",
            "policy",
            "mutate",
            "checkpoint",
            "restore",
            "mutate",
        ]
        assert not promoted.tick()


def test_preflight_checks_all_voters_workers_and_storage(connect):
    nodes = cluster()
    adapter = connect(nodes)
    client = adapter.client.client
    client.cluster.version.return_value = SimpleNamespace(build=ha.CLUSTER_BUILD, rules=12, differing=[])
    pool = SimpleNamespace(reserve=0, volumes=[SimpleNamespace(size=40 << 30, used=0)])
    client.cluster.pool.return_value = pool
    for ctl in nodes.controls:
        ctl.build = ha.CLUSTER_BUILD
    for w in nodes.members:
        w.build = ha.CLUSTER_BUILD
        w.has = SimpleNamespace(architecture="x86-64")
        w.applies = SimpleNamespace(from_=5, to=13)
        w.cpus, w.memory_total, w.memory_in_use = 2, 8 << 30, 0
    for item in (client.machine, client.disk, client.point):
        item.list.return_value = []
    assert adapter.inspect_pool()["pool_bytes"] == 40 << 30
    client.cluster.nodes.assert_called_once()
    for obj, key, value in (
        (nodes.controls[0], "build", "other"),
        (nodes.controls[1], "held", True),
        (client.cluster.version.return_value, "rules", 14),
        (nodes.members[2], "held", True),
        (nodes.members[1], "cpus", 0),
        (pool, "reserve", 36 << 30),
    ):
        original = getattr(obj, key)
        setattr(obj, key, value)
        with pytest.raises(Conflict):
            adapter.inspect_pool()
        setattr(obj, key, original)


def test_topology_maps_three_local_paths_to_one_image():
    import tomllib
    from uuid import uuid4

    from scripts.ha.topology import cluster as spec

    args = dict(
        public=["198.51.100.1", "198.51.100.2", "198.51.100.3"],
        controls=LAYOUT.controls,
        workers=LAYOUT.workers,
        devices=["ens5"] * 3,
        ids=[str(uuid4()) for _ in range(4)],
    )
    data = tomllib.loads(spec(**args))
    assert data["cluster"]["worker"]["storage"]["pools"]["relay"]["nguid"] == args["ids"][0]
    assert [c["at"] for c in data["control"]] == list(LAYOUT.controls)
    assert [w["at"] for w in data["worker"]] == list(LAYOUT.workers)
    spans = ["0..12GiB", "12GiB..24GiB", "24GiB..40GiB"]
    for i, worker in enumerate(data["worker"]):
        target = worker["storage"]["target"]
        assert worker["ssh"] == data["control"][i]["ssh"]
        assert worker["stretches"] == ["relay:" + spans[i]]
        assert target["paths"] == [LAYOUT.controls[i] + ":4420"]
        assert target["host_id"] == args["ids"][1 + i]
        assert target["host_nqn"].endswith(target["host_id"])
        assert target["subsystem"].endswith(args["ids"][0])
    for changes in [
        dict(controls=LAYOUT.workers),
        dict(controls=["127.0.0.1", *LAYOUT.controls[1:]]),
        dict(ids=[args["ids"][0]] * 4),
        dict(devices=["ens5", "ens5", 'ens5"']),
        dict(public=[1, 2, 3]),
        dict(workers=LAYOUT.workers[:2]),
    ]:
        with pytest.raises(ValueError):
            spec(**{**args, **changes})
