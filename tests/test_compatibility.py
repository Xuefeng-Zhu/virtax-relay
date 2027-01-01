"""The catalog and checker never need a live Virtax service in CI."""

import json
import re
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, call, create_autospec

import pytest
import virtax
from virtax._sync.cluster import Cluster

from scripts import compute_check as cli
from server import native
from server.compatibility import GIB, SDK, catalog, host_checks


def test_fixture_is_scoped_deterministic_and_offline(monkeypatch):
    monkeypatch.setattr(native, "NativeProvider", lambda: pytest.fail("unexpected probe"))
    ids = set()
    for tenant in ("atlas", "cedar"):
        data = catalog(tenant)
        assert [c["id"] for c in data] == ["cluster", "linux", "incompatible"]
        assert [c["compatible"] for c in data] == [True, True, False]
        assert [len(c["nodes"]) for c in data] == [2, 1, 0]
        for c in data:
            assert c["checks"] and all(row["ok"] for row in c["checks"]) == c["compatible"]
            for node in c["nodes"]:
                assert node["id"].startswith(tenant + "-")
                assert re.fullmatch("[a-z0-9-]{1,40}", node["id"]) and node["id"] not in ids
                ids.add(node["id"])
        assert json.loads(json.dumps(data)) == catalog(tenant)
        data[0]["nodes"].clear()
        assert len(catalog(tenant)[0]["nodes"]) == 2
    with pytest.raises(ValueError):
        catalog("other")


def test_host_requirements_and_explicit_cli(monkeypatch, capsys):
    baseline = ["6.17.0-10-generic", "arm64", 4096, 6 * GIB, True, True]
    assert all(row["ok"] for row in host_checks(*baseline))
    for i, bad in enumerate(["6.16", "other", 16384, GIB, False, False]):
        args = baseline.copy()
        args[i] = bad
        assert not all(row["ok"] for row in host_checks(*args))
    monkeypatch.setattr(native, "NativeProvider", lambda: pytest.fail("unexpected probe"))
    monkeypatch.setattr(cli.os, "uname", lambda: SimpleNamespace(sysname="Darwin"))
    for args in ([], ["--configured", "private"], ["--host", "--configured"]):
        assert cli.main(args) == 2
        streams = capsys.readouterr()
        assert streams.out == "" and "private" not in streams.err
    assert cli.main(["--host"]) == 1
    assert json.loads(capsys.readouterr().out)["source"] == "local_host"


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.setenv("VIRTAX_API", "10.0.0.1")
    monkeypatch.setenv("RELAY_ONE_SERVER_ID", "fixture-install")
    monkeypatch.delenv("RELAY_CLUSTER_ID", raising=False)
    cluster = create_autospec(Cluster, instance=True, spec_set=True)
    rules = virtax.Applies(from_=7, to=9)
    worker = virtax.Worker(
        name="private-worker",
        at="private-address",
        cpus=2,
        memory_total=8 * GIB,
        memory_in_use=2 * GIB,
        memory_reclaimable=None,
        memory_given=None,
        pool=None,
        pool_free=None,
        disk=None,
        disk_used=None,
        disk_unpushed=None,
        disk_cached=None,
        memory_put_away=None,
        put_away_room=None,
        overcommit=None,
        endpoint=None,
        has=virtax.Has(architecture="x86-64", interrupt_controllers=()),
        membership="serving",
        placement="included",
        health="alive",
        build=SDK,
        applies=rules,
        held=None,
    )
    control = virtax.Control(
        name="private-control",
        at="private-address",
        build=SDK,
        applies=rules,
        cpus=2,
        memory_total=8 * GIB,
        architecture="x86-64",
        held=None,
    )
    cluster.version.return_value = virtax.VersionAnswer(build=SDK, differing=(), rules=8, raise_=None)
    cluster.nodes.return_value = virtax.NodesAnswer(
        controls=(control,), leader=control.name, members=(worker,)
    )
    volume = virtax.PoolVolumeSeen(volume="private-pool", size=10 * GIB, used=GIB, handed=0, by=())
    cluster.pool.return_value = virtax.PoolAnswer(volumes=(volume,), reserve=GIB)
    provider = Mock(endpoint="one-server:private", client=SimpleNamespace(cluster=cluster))
    monkeypatch.setattr(native, "NativeProvider", Mock(return_value=provider))
    return cluster, provider


def report(capsys, expected):
    assert cli.main(["--configured"]) == expected
    streams = capsys.readouterr()
    assert not streams.err and "private" not in streams.out and "10.0.0.1" not in streams.out
    return json.loads(streams.out)


def test_only_public_read_methods_and_redacted_report(lab, capsys):
    cluster, provider = lab
    result = report(capsys, 0)
    assert result["assessment"] == "checks_passed" and "move" in result["unverified"]
    assert cluster.method_calls == [call.version(), call.nodes(), call.pool()]
    provider._verify_topology.assert_called_once_with("inspect", {})
    provider.close.assert_called_once()


@pytest.mark.parametrize(
    "build,rules,expected",
    [
        ("14b855de77d891b0", 13, True),
        ("14b855de77d891b0", 5, True),
        ("14b855de77d891b0", 4, False),
        ("14b855de77d891b0", 14, False),
        ("14b855de77d891b1", 13, None),
        ("v0.1.25", 13, True),
    ],
)
def test_release_build_and_single_observation(lab, build, rules, expected):
    cluster, _ = lab
    nodes = cluster.nodes.return_value
    # A matching node alone cannot enlarge the release's supported rules.
    applies = virtax.Applies(from_=4, to=14)
    cluster.version.return_value = replace(cluster.version.return_value, build=build, rules=rules)
    cluster.nodes.return_value = replace(
        nodes,
        controls=(replace(nodes.controls[0], build=build, applies=applies),),
        members=(replace(nodes.members[0], build=build, applies=applies),),
    )
    checks, version, snapshot, pool = cli.cluster_report(cluster, single=True)
    assert cluster.method_calls == [call.version(), call.nodes(), call.pool()]
    assert version is cluster.version.return_value and snapshot is cluster.nodes.return_value
    assert pool is cluster.pool.return_value
    assert all(c["ok"] is True for c in checks if c["label"] != "Version")
    assert next(c["ok"] for c in checks if c["label"] == "Version") is expected


@pytest.mark.parametrize(
    "change,code",
    [
        (dict(health="dead"), 1),
        (dict(held="private fault"), 1),
        (dict(placement="excluded"), 1),
        (dict(membership="draining"), 1),
        (dict(memory_in_use=8 * GIB), 1),
        (dict(applies=virtax.Applies(from_=4, to=7)), 1),
        (dict(has=virtax.Has(architecture="arm64", interrupt_controllers=())), 1),
        (dict(memory_total=None), 2),
        (dict(has=None), 2),
        (dict(build=None), 2),
        (dict(build="14b855de77d891b0"), 1),
    ],
)
def test_restricted_or_unconfirmed_worker(lab, change, code, capsys):
    cluster, _ = lab
    nodes = cluster.nodes.return_value
    cluster.nodes.return_value = replace(nodes, members=(replace(nodes.members[0], **change),))
    assert report(capsys, code)["assessment"] != "checks_passed"


def test_topology_build_and_pool(lab, capsys):
    cluster, provider = lab
    nodes = cluster.nodes.return_value
    provider.endpoint = "cluster:private"
    report(capsys, 1)
    cluster.nodes.return_value = replace(
        nodes, members=nodes.members + (replace(nodes.members[0], name="b"),)
    )
    report(capsys, 0)
    cluster.version.return_value = replace(cluster.version.return_value, differing=("private",))
    cluster.pool.return_value = replace(cluster.pool.return_value, reserve=9 * GIB)
    checks = report(capsys, 1)["checks"]
    assert {c["label"] for c in checks if not c["ok"]} == {"Version", "Storage"}


@pytest.mark.parametrize("build,code", [("0.1.24", 1), (None, 2)])
def test_control_build_must_be_confirmed(lab, build, code, capsys):
    cluster, _ = lab
    nodes = cluster.nodes.return_value
    cluster.nodes.return_value = replace(nodes, controls=(replace(nodes.controls[0], build=build),))
    report(capsys, code)


def test_failed_or_remote_configuration_never_leaks(lab, capsys, monkeypatch):
    cluster, provider = lab
    monkeypatch.setenv("VIRTAX_API", "https://private.example")
    report(capsys, 2)
    native.NativeProvider.assert_not_called()
    monkeypatch.setenv("VIRTAX_API", "10.0.0.1")
    cluster.version.side_effect = TimeoutError("private fault")
    report(capsys, 2)
    provider.close.assert_called_once()
    cluster.nodes.assert_not_called()
    cluster.pool.assert_not_called()
