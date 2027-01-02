"""Boot role and fixed order protocol. No Docker daemon or cluster needed."""

import copy
import json

import pytest

from scripts import hub_virtax_base_disk as disk
from scripts import hub_virtax_base_guest as guest
from server.hub_build import digest, northwind_services, revision
from server.hub_host import HostingError

REFS = dict(api="sha256:" + digest("api"), web="sha256:" + digest("web"), worker=guest.WORKER_V17)
APPROVED = revision(northwind_services(REFS, 42))
SCOPE = ("northwind", "writer", 1)


def base(version=41):
    configs = {k: "sha256:" + digest(k) for k in guest.SERVICES | {"observer"}}
    configs.update(worker=guest.WORKER_CONFIG, cron=configs["api"])
    return dict(
        operation="op_base",
        scope=["northwind", "development", 1],
        plan=digest("plan"),
        release=revision(northwind_services(REFS, version)),
        configs=configs,
        archives={k: digest(k) for k in guest.ROLES},
    )


def launch(version=41):
    return guest.release_spec(base(version), SCOPE, "op_launch", APPROVED["id"])


@pytest.mark.parametrize("version", [41, 42])
def test_preserve_signed_build_inputs_and_rebind_only_the_lab_launch(version):
    before = base(version)
    spec = guest.release_spec(before, SCOPE, "op_launch", APPROVED["id"])
    assert guest.release_lab(spec) and not guest.release_lab(before)
    assert spec["scope"] == list(SCOPE) and spec["base_binding"] == digest(before)
    assert spec["release"] == APPROVED and spec["operation"] == "op_launch"
    spec["configs"]["api"] = "other"
    assert before == base(version)
    with pytest.raises(HostingError):
        guest.release_lab(spec)


@pytest.mark.parametrize(
    "scope,operation",
    [
        (("elsewhere", "writer", 1), "op_launch"),
        (("northwind", "development", 2), "op_launch"),
        (("northwind", "writer", True), "op_launch"),
        (SCOPE, "op_base"),
        (SCOPE, ""),
        (SCOPE, "other/file"),
    ],
)
def test_no_foreign_or_development_launch(scope, operation):
    with pytest.raises(HostingError):
        guest.release_spec(base(), scope, operation, APPROVED["id"])


def test_reject_wrong_revision_worker_and_nested_release():
    wrong = base()
    wrong["configs"]["worker"] = "sha256:" + digest("new")
    for source, rid in (
        (base(), base()["release"]["id"]),
        (wrong, APPROVED["id"]),
        (launch(), APPROVED["id"]),
        (base(43), APPROVED["id"]),
    ):
        with pytest.raises(HostingError):
            guest.release_spec(source, SCOPE, "op_launch", rid)


@pytest.mark.parametrize("fault", ["base_binding", "role", "base_operation", "base_version"])
def test_invalid_lab_receipt_is_rejected_before_disk_import(tmp_path, fault):
    spec = launch()
    spec[fault] = 42 if fault == "base_version" else "changed"
    (tmp_path / "base.json").write_text(json.dumps(spec))
    with pytest.raises(HostingError):
        disk._inputs(tmp_path, tmp_path, binding=digest(spec))
    assert list(tmp_path.iterdir()) == [tmp_path / "base.json"]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(
        guest.DockerHost,
        "__init__",
        lambda self, scope, directory, images, **kw: vars(self).update(
            scope=scope, directory=directory, images=images
        ),
    )
    host = guest.BaseHost(tmp_path, launch(), {})
    host.verify_network = lambda: True
    host.read_route = lambda: host.target(host.release)
    sql = {
        "SHOW synchronous_standby_names": "",
        "SELECT count(*) FROM pg_stat_replication": "0",
        "SELECT pg_is_in_recovery()": "f",
        "SELECT id,format,state FROM orders ORDER BY id LIMIT 2": "",
        "SELECT id,format,state FROM orders ORDER BY id LIMIT 4": "",
        "SELECT state FROM orders WHERE id=1105": "incompatible",
    }
    cache = {
        ("EXISTS", "status", "dispatch", "dead"): "0",
        ("LLEN", "dead"): "0",
        ("LLEN", "dispatch"): "0",
        ("HGET", "status", "1105"): "",
        ("DBSIZE",): "1",
        ("GET", "ticks"): "2",
        ("LINDEX", "dead", "0"): '{"format": 2, "shipment_id": 1105}',
        ("INFO", "replication"): "role:master\r\nconnected_slaves:0\r\n",
        ("PTTL", "status"): "-1",
        ("PTTL", "dead"): "7000",
    }
    host._sql = sql.__getitem__
    host.cache = lambda *args: cache[args]

    def execute(*args):
        assert args[:3] == ("redis", "redis-cli", "--json")
        return json.dumps(cache[args[3:]])

    host._exec = execute
    calls = []

    def submit(order):
        calls.append(order)
        marker = "lab-order" if order["id"] == 1105 else "lab-expand"
        assert (host.directory / marker).read_text() == host.binding
        ids = [str(o["id"]) for o in calls]
        rows = [f"{i}|2|incompatible" for i in ids]
        for limit in (2, 4):
            sql[f"SELECT id,format,state FROM orders ORDER BY id LIMIT {limit}"] = "\n".join(
                rows[:limit]
            )
        sql["SELECT count(*) FROM orders WHERE state='incompatible'"] = str(len(ids))
        cache[("HGET", "status", "1105")] = "pending"
        cache[("LLEN", "dead")] = cache[("HLEN", "status")] = str(len(ids))
        cache[("HMGET", "status", *ids)] = ["pending"] * len(ids)
        cache[("LRANGE", "dead", "0", "2")] = [
            json.dumps({"format": 2, "shipment_id": int(i)}) for i in ids
        ]
        return dict(id=order["id"], created=True)

    host.tls = submit
    return host, calls, sql, cache


def test_probe_reads_the_same_discrepancy_on_source_and_fork(lab):
    host, calls, _, _ = lab
    assert not host.handle(None, "lab-probe", host.binding)["result"]["ready"]
    assert not calls and not (host.directory / "lab-order").exists()
    receipt = host.handle(None, "lab-order", host.binding)
    assert receipt == dict(
        binding=host.binding,
        result=dict(
            revision_id=APPROVED["id"],
            api_image=REFS["api"],
            order_id=1105,
            postgres="incompatible",
            format=2,
            redis="pending",
            dead=1,
            dispatch=0,
            ready=True,
            mismatch=True,
        ),
    )
    for reader in (host, copy.copy(host)):
        assert reader.handle(None, "lab-probe", reader.binding) == receipt
        with pytest.raises(HostingError):
            reader.handle(None, "lab-order", reader.binding)
    assert calls == [dict(id=1105, shipping="express")]


def test_uncertain_dispatch_never_repeats_the_post(lab):
    host, calls, _, _ = lab

    def timeout(order):
        calls.append(order)
        raise TimeoutError()

    host.tls = timeout
    with pytest.raises(TimeoutError):
        host.handle(None, "lab-order", host.binding)
    with pytest.raises(FileExistsError):
        host.handle(None, "lab-order", host.binding)
    assert len(calls) == 1


def test_reject_cross_role_or_scope_commands(lab):
    host, calls, _, _ = lab
    dev = guest.BaseHost(host.directory, base(), {})
    for command in ("lab-order", "lab-probe", "lab-expand", "lab-diagnose"):
        with pytest.raises(ValueError):
            dev.handle(None, command, dev.binding)
        with pytest.raises(HostingError):
            host.handle(None, command, dev.binding)
    for command in ("base-seed", "prepare-base", "base-data", "run"):
        with pytest.raises(ValueError):
            host.handle(None, command, host.binding)
    host.scope = ("elsewhere", "writer", 1)
    with pytest.raises(HostingError):
        host.handle(None, "lab-order", host.binding)
    assert not calls and not (host.directory / "lab-order").exists()


def test_unrecognized_records_never_leave_the_guest(lab):
    host, calls, sql, cache = lab
    sql["SELECT id,format,state FROM orders ORDER BY id LIMIT 2"] = "1121|1|shipped"
    with pytest.raises(HostingError, match="Unrecognized synthetic order"):
        host.handle(None, "lab-order", host.binding)
    sql["SELECT id,format,state FROM orders ORDER BY id LIMIT 2"] = ""
    cache[("LLEN", "dead")] = "1"
    cache[("LINDEX", "dead", "0")] = "unrelated"
    with pytest.raises(HostingError, match="Unrecognized dead letter"):
        host.handle(None, "lab-probe", host.binding)
    assert not calls


def test_expand_requires_single_mismatch_and_preserves_order_evidence(lab, monkeypatch):
    host, calls, _, _ = lab
    monkeypatch.setattr(guest.time, "time_ns", lambda: 1234567890)

    def expected(ids):
        return dict(
            binding=host.binding,
            result=dict(
                revision_id=APPROVED["id"],
                api_image=REFS["api"],
                orders=ids,
                pending=ids,
                postgres={str(i): "incompatible" for i in ids},
                redis={str(i): "pending" for i in ids},
                ttl_ms={"status": -1, "dead": 7000},
                clock_ms=1234,
            ),
        )

    assert host.handle(None, "lab-diagnose", host.binding)["result"]["orders"] == []
    with pytest.raises(HostingError):
        host.handle(None, "lab-expand", host.binding)
    assert not calls and not (host.directory / "lab-expand").exists()
    host.handle(None, "lab-order", host.binding)
    assert host.handle(None, "lab-diagnose", host.binding) == expected([1105])
    ids = [1105, 1106, 1107]
    assert host.handle(None, "lab-expand", host.binding) == expected(ids)
    for reader in (host, copy.copy(host)):
        assert reader.handle(None, "lab-diagnose", reader.binding) == expected(ids)
        for command in ("lab-expand", "lab-order", "lab-probe"):
            with pytest.raises(HostingError):
                reader.handle(None, command, reader.binding)
    assert calls == [dict(id=i, shipping="express") for i in ids]


@pytest.mark.parametrize("lost", [1106, 1107])
def test_no_retry_after_partial_or_uncertain_expansion(lab, lost):
    host, calls, _, _ = lab
    host.handle(None, "lab-order", host.binding)
    submit = host.tls

    def uncertain(order):
        if order["id"] == lost:
            calls.append(order)
            raise TimeoutError()
        return submit(order)

    host.tls = uncertain
    with pytest.raises(TimeoutError):
        host.handle(None, "lab-expand", host.binding)
    with pytest.raises(FileExistsError if lost == 1106 else HostingError):
        host.handle(None, "lab-expand", host.binding)
    assert [c["id"] for c in calls] == list(range(1105, lost + 1))


@pytest.mark.parametrize(
    "key,value",
    [
        (("LLEN", "dispatch"), "1"),
        (("HLEN", "status"), "4"),
        (("LLEN", "dead"), "4"),
        (("HMGET", "status", "1105", "1106", "1107"), ["pending", "shipped", "pending"]),
        (("LRANGE", "dead", "0", "2"), ['{"format": 2, "shipment_id": 1105}'] * 3),
        (("INFO", "replication"), "role:master\r\nconnected_slaves:1"),
        (("PTTL", "status"), "-2"),
        (("PTTL", "dead"), str(1 << 63)),
        ("SHOW synchronous_standby_names", "standby"),
        ("SELECT count(*) FROM pg_stat_replication", "1"),
        ("SELECT pg_is_in_recovery()", "t"),
        (
            "SELECT id,format,state FROM orders ORDER BY id LIMIT 4",
            "1105|2|incompatible\n1106|2|incompatible\n1107|2|incompatible\n1108|2|incompatible",
        ),
    ],
)
def test_diagnosis_rejects_foreign_or_unsettled_records(lab, key, value):
    host, calls, sql, cache = lab
    host.handle(None, "lab-order", host.binding)
    host.handle(None, "lab-expand", host.binding)
    store = sql if isinstance(key, str) else cache
    store[key] = value
    with pytest.raises(HostingError):
        host.handle(None, "lab-diagnose", host.binding)
    assert len(calls) == 3
