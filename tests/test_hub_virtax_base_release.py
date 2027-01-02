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
        "SELECT state FROM orders WHERE id=1105": "incompatible",
    }
    cache = {
        ("LLEN", "dead"): "0",
        ("LLEN", "dispatch"): "0",
        ("HGET", "status", "1105"): "",
        ("DBSIZE",): "1",
        ("GET", "ticks"): "2",
        ("LINDEX", "dead", "0"): '{"format": 2, "shipment_id": 1105}',
    }
    host._sql = sql.__getitem__
    host.cache = lambda *args: cache[args]
    calls = []

    def submit(order):
        calls.append(order)
        assert (host.directory / "lab-order").read_text() == host.binding
        sql["SELECT id,format,state FROM orders ORDER BY id LIMIT 2"] = "1105|2|incompatible"
        cache[("HGET", "status", "1105")] = "pending"
        cache[("LLEN", "dead")] = "1"
        return dict(id=1105, created=True)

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
    for command in ("lab-order", "lab-probe"):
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
