"""Verify generated configuration and failure handling without privileged operations."""

import base64
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts.ha.pg import cluster

NODES = ["10.0.2.11", "10.0.2.12", "10.0.2.13"]


@pytest.mark.parametrize("third", ["10.0.2.12", "8.8.8.8", "127.0.0.1", "10.0.2.13/24"])
def test_nonpeer_nodes_refused(third):
    with pytest.raises((RuntimeError, ValueError)):
        cluster.validate([*NODES[:2], third])


def test_cluster_configuration():
    cluster.validate(NODES)
    router = cluster.router(NODES)
    assert "bind 127.0.0.1:5433" in router
    assert "OPTIONS /primary" in router and "status 200" in router
    assert router.count("shutdown-sessions") == 3
    for i, node in enumerate(NODES):
        command = cluster.etcd_command(i, NODES, "token")
        assert f"--listen-peer-urls=https://{node}:12380" in command
        assert "--peer-auto-tls" in command and f"--listen-client-urls={cluster.DCS}" in command
        assert f"server pg{i} {node}:5432 check port 18008" in router
        settings = cluster.patroni(i, NODES, lambda role: "placeholder")
        assert settings["restapi"]["connect_address"] == f"{node}:18008"
        assert settings["etcd3"] == {"proxy": cluster.DCS}
        dcs = settings["bootstrap"]["dcs"]
        assert dcs["loop_wait"] + 2 * dcs["retry_timeout"] <= dcs["ttl"]
        assert dcs["synchronous_mode"] and dcs["synchronous_mode_strict"]
        assert dcs["synchronous_node_count"] == 1 and dcs["check_timeline"]
        assert dcs["postgresql"]["parameters"]["synchronous_commit"] == "on"
        assert dcs["postgresql"]["use_pg_rewind"]
        hba = settings["postgresql"]["pg_hba"]
        assert all(
            rule.startswith("hostssl ") and rule.endswith("/32 scram-sha-256") for rule in hba[1:]
        )
        for peer in NODES:
            assert f"hostssl relay relay {peer}/32 scram-sha-256" in hba


@pytest.fixture
def standby(monkeypatch, tmp_path):
    monkeypatch.setattr(cluster, "CONF", tmp_path)
    monkeypatch.setattr(cluster, "WORKER", tmp_path)
    (tmp_path / "patroni.yml").write_text(json.dumps(cluster.patroni(1, NODES, lambda role: "test")))
    (tmp_path / "dsn").write_text("dsntest")

    def elected(url, body):
        assert url.startswith("http://127.0.0.1:12379/")
        if base64.b64decode(body["key"]) == b"/relay-ha/ledger/sync":
            state = json.dumps(dict(leader="pg1", sync_standby="pg2")).encode()
            return {"kvs": [{"value": base64.b64encode(state)}]}
        assert base64.b64decode(body["key"]) == b"/relay-ha/ledger/leader"
        return {"kvs": [{"value": base64.b64encode(b"pg1")}], "header": {"raft_term": "3"}}

    monkeypatch.setattr(cluster, "request", elected)
    connect = MagicMock()
    monkeypatch.setitem(sys.modules, "psycopg2", SimpleNamespace(connect=connect))
    cur = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cur.fetchone.side_effect = [
        (NODES[1], False, "00000002000000000000000A", "on", 123),
        (NODES[1], True, "on"),
    ]
    cur.fetchall.return_value = [("pg2", "streaming", "sync")]
    return cur


def test_two_survivors_and_new_timeline(standby):
    assert cluster.check(2, NODES, 2) == dict(
        local=2, leader=1, nodes=[1, 2], sync=[2], timeline=2, system_id="123", commit="on", term="3"
    )


def test_rejoining_node_must_also_stream(standby):
    standby.fetchall.return_value.append(("pg0", "streaming", "async"))
    assert cluster.check(2, NODES, 3)["nodes"] == [0, 1, 2]


def test_refuse_asynchronous_only(standby):
    standby.fetchall.return_value = [("pg2", "streaming", "async")]
    with pytest.raises(RuntimeError, match="synchronous"):
        cluster.check(1, NODES, 2)


def test_refuse_stale_proxy(standby):
    standby.fetchone.side_effect = [(NODES[0], False, "00000001000000000000000A", "on", 123)]
    with pytest.raises(RuntimeError, match="Leader mismatch"):
        cluster.check(2, NODES, 2)


def test_refuse_uncommitted_standby(standby):
    standby.fetchall.return_value = [("pg0", "streaming", "sync")]
    with pytest.raises(RuntimeError, match="committed standby"):
        cluster.check(1, NODES, 2)
