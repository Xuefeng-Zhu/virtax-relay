"""No daemon, sockets, credentials or live project required."""

import io
import json
import queue
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import hub_host_docker as docker
from scripts import hub_host_gateway as gateway
from server.hub import gateway_evidence as evidence
from server.hub import telemetry
from server.hub_build import digest, northwind_services, revision
from server.hub_host import HostingError

EPOCH = "1" * 32
SCOPE = ("project", "prod", 2)
NAME = "relay-h-" + "d" * 16
REV = revision(northwind_services({k: "sha256:" + digest(k) for k in ("api", "worker", "web")}))
TARGET = docker.DockerHost.target(REV)


def row(n=1, **changes):
    return json.dumps(
        dict(
            method="POST",
            status=201,
            timeout=False,
            target=TARGET,
            epoch=EPOCH,
            observed_at=99,
            duration_ms=11,
            trace_id=f"{n:032x}",
            span_id=f"{n:016x}",
        )
        | changes
    )


def deployed():
    return dict(
        ready=True,
        tls=True,
        project_id="project",
        environment_id="prod",
        generation=2,
        revision_id=REV["id"],
        services={
            k: dict(
                version=digest(spec),
                image=spec["image"],
                ready=True,
                container_id=digest(k),
                started="start",
            )
            for k, spec in REV["services"].items()
        },
        target=TARGET,
        gateway=dict(epoch=EPOCH),
    )


@pytest.mark.parametrize("status,timeout", [(200, False), (502, False), (503, True)])
def test_gateway_samples_only_bounded_metadata(monkeypatch, status, timeout):
    samples = queue.Queue(maxsize=1)
    monkeypatch.setattr(gateway, "SAMPLES", samples)
    conn = Mock()
    monkeypatch.setattr(gateway, "HTTPConnection", lambda *a, **k: conn)
    proxy = object.__new__(gateway.Proxy)
    proxy.command, proxy.path, proxy.wfile = "POST", "/orders", io.BytesIO()
    proxy.send_response = proxy.send_header = proxy.end_headers = Mock()
    if timeout:
        conn.getresponse.side_effect = TimeoutError("private")
    else:
        conn.getresponse.return_value = Mock(status=status)
        conn.getresponse.return_value.read.return_value = b"private response"
    with pytest.raises(TimeoutError) if timeout else nullcontext():
        proxy.forward(TARGET, 8000, b"private payload", EPOCH)
    assert conn.request.call_count == 1 and conn.close.called
    # A full queue drops a new sample without blocking or overwriting the request.
    gateway.sample("other", EPOCH, "GET", 200, gateway.time.monotonic_ns(), False, {})
    request = samples.get_nowait()
    assert request.keys() == evidence.FIELDS
    assert (request["status"], request["timeout"]) == (status, timeout)
    assert request["duration_ms"] >= 0 and request["observed_at"] > 0
    assert request["epoch"] == EPOCH and "private" not in json.dumps(request)


def test_one_live_parent_per_web_request_even_when_hops_overlap():
    supplied = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    with (
        gateway.trace("web", EPOCH, "GET", [supplied]) as (first, one),
        gateway.trace("web", EPOCH, "GET") as (second, two),
    ):
        assert one != two and one["traceparent"] != supplied
        assert first["trace_id"] != second["trace_id"]
        for web, headers in ((second, two), (first, one)):
            header = headers["traceparent"]
            assert header == f"00-{web['trace_id']}-{web['span_id']}-01"
            for epoch, method, incoming in (
                ("2" * 32, "GET", [header]),
                (EPOCH, "POST", [header]),
                (EPOCH, "GET", [header, header]),
                (EPOCH, "GET", [supplied]),
                (EPOCH, "GET", []),  # Frozen W1 Web does not forward trace context.
            ):
                with gateway.trace(TARGET, epoch, method, incoming) as (independent, _):
                    assert "parent_span_id" not in independent
                    assert independent["trace_id"] != web["trace_id"]
            with gateway.trace(TARGET, EPOCH, "GET", [header]) as (api, _):
                assert api["trace_id"] == web["trace_id"]
                assert api["parent_span_id"] == web["span_id"] != api["span_id"]
            with gateway.trace(TARGET, EPOCH, "GET", [header]) as (retry, _):
                assert retry["trace_id"] != web["trace_id"]
                assert "parent_span_id" not in retry
    assert not gateway.PARENTS


def test_expired_or_unregistered_context_never_joins(monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: 100)
    monkeypatch.setattr(gateway, "time", clock)
    monkeypatch.setattr(gateway, "SAMPLES", queue.Queue(maxsize=1))
    with pytest.raises(TimeoutError), gateway.trace("web", EPOCH, "POST") as (_, first):
        with gateway.trace("web", EPOCH, "POST") as (_, over_limit):
            assert len(gateway.PARENTS) == 1
            with gateway.trace(TARGET, EPOCH, "POST", [over_limit["traceparent"]]) as (api, _):
                assert "parent_span_id" not in api
        raise TimeoutError
    assert not gateway.PARENTS
    with gateway.trace("web", EPOCH, "POST") as (_, second):
        clock.monotonic = lambda: 104
        for headers in (first, second):
            with gateway.trace(TARGET, EPOCH, "POST", [headers["traceparent"]]) as (api, _):
                assert "parent_span_id" not in api
    assert not gateway.PARENTS


@pytest.mark.parametrize("path", ["/take", "/finish"])
def test_worker_polling_does_not_allocate_traces_or_consume_a_web_parent(path, monkeypatch):
    proxy = object.__new__(gateway.Proxy)
    proxy.command, proxy.path = "POST", path
    proxy._forward = Mock()
    with gateway.trace("web", EPOCH, "POST") as (_, headers):
        monkeypatch.setattr(gateway, "trace", Mock(side_effect=AssertionError))
        proxy.forward(TARGET, 8000, b"worker", EPOCH, [headers["traceparent"]])
        proxy._forward.assert_called_once_with(TARGET, 8000, b"worker", EPOCH, None, {})
        assert len(gateway.PARENTS) == 1


def test_gateway_rollbacks_have_distinct_epochs(tmp_path, monkeypatch):
    route = tmp_path / "route"
    monkeypatch.setattr(gateway, "ROUTE", route)
    monkeypatch.setattr(gateway, "check", lambda *_: None)
    monkeypatch.setattr(gateway, "lock", lambda *a, **k: nullcontext())
    route.write_text(TARGET)
    assert gateway.binding() == (TARGET, None)
    other = "api-" + "0" * 16
    epochs = []
    for _ in range(2):
        gateway.switch(TARGET, other, 42)
        gateway.switch(other, TARGET, 41)
        with gateway.selected() as (name, epoch):
            assert name == TARGET
            epochs.append(epoch)
    assert len(set(epochs)) == 2


def test_gateway_manager_pins_the_launch_code_and_refuses_foreign_control(tmp_path, monkeypatch):
    source = tmp_path / "gateway.py"
    source.write_text("original gateway")
    monkeypatch.setattr(docker, "local_endpoint", lambda: "unix:///unused")
    monkeypatch.setattr(docker, "GATEWAY", source)
    old = object.__new__(docker.DockerHost)
    docker.GatewayReader.__init__(old, SCOPE, NAME)
    source.write_text("new gateway")
    new = object.__new__(docker.DockerHost)
    docker.GatewayReader.__init__(new, SCOPE, NAME)
    assert old._gateway_version != new._gateway_version
    tags = old._gateway_version + " " + digest(SCOPE)
    old.inventory = new.inventory = lambda: {"gateway": "container"}
    old.docker = new.docker = Mock(side_effect=[tags, "done", tags])
    assert old._gateway("switch", "previous", TARGET, 41) == "done"
    assert old.docker.call_args.args[6] == "original gateway"
    with pytest.raises(HostingError):
        new._gateway("switch", "previous", TARGET, 41)
    assert old.docker.call_count == 3


@pytest.mark.parametrize("epoch", [None, EPOCH])
def test_legacy_log_projection_keeps_only_matching_target_and_epoch(epoch):
    live = object.__new__(docker.DockerHost)
    live.alias = lambda _: TARGET
    live.started = lambda _: "now"
    live.inventory = lambda: {TARGET: "container", "gateway": "gateway"}
    live._route = lambda _: (TARGET, epoch)
    legacy = json.dumps(dict(target=TARGET, method="GET", status=200))
    lines = "\n".join([legacy, row(), row(target="web"), row(epoch="3" * 32)])
    live.docker = Mock(side_effect=["v", lines])
    assert live.logs("api") == [
        dict(event="started", at="now", version="v"),
        dict(
            target=TARGET,
            method="GET" if epoch is None else "POST",
            version="v",
            status=200 if epoch is None else 201,
        ),
    ]


@pytest.fixture
def feed(monkeypatch):
    actual = deployed()
    env = dict(
        generation=2,
        id="prod",
        revision_id="release",
        status="ready",
        observed={"web-id": actual["services"]["web"], "api-id": actual["services"]["api"]},
    )
    db = Mock()
    connection = SimpleNamespace(connect=lambda: nullcontext(db))
    services = [dict(id=name + "-id", name=name) for name in ("api", "web")]
    db.execute.side_effect = lambda query, args: (
        services if "FROM hub_service" in query else Mock(fetchone=lambda: dict(actual=actual))
    )
    monkeypatch.setattr(evidence, "environment", lambda *_: env)
    monkeypatch.setattr(evidence, "_manifest", lambda *_: REV)
    clock = SimpleNamespace(time=lambda: 100)
    monkeypatch.setattr(evidence, "time", clock)
    reader = SimpleNamespace(scope=SCOPE, request_samples=Mock(return_value=[row()]))
    return evidence.GatewayEvidence(connection, reader), actual, env, clock


def test_provider_projects_logs_and_spans_without_refreshing_a_retry(feed):
    provider, _, _, clock = feed
    provider.reader.request_samples.return_value = [
        row(),
        row(),
        row(2, status=404, target="web"),
        row(3, status=503, timeout=True),
    ]
    result = provider.evidence("project")
    assert len({r["id"] for r in result}) == len(result) == 6
    assert [r["service_id"] for r in result[::2]] == ["api-id", "web-id", "api-id"]
    assert [r["code"] for r in result[::2]] == ["request_ok", "request_failed", "request_timeout"]
    assert [r["status"] for r in result[1::2]] == ["ok", "error", "timeout"]
    for log, span in zip(result[::2], result[1::2], strict=True):
        assert all(log[k] == span[k] for k in ("trace_id", "span_id", "observed_at"))
        for event in (log, span):
            assert event["revision_id"] == "release" and event["observed_at"] == 99
            detail = {k: v for k, v in event.items() if k not in telemetry.FIELDS}
            assert telemetry._project(event["kind"], detail, "app") == detail
    clock.time = lambda: 112
    assert provider.evidence("project") == result
    clock.time = lambda: 161
    assert provider.evidence("project") == []


def test_only_api_spans_can_have_a_valid_distinct_parent(feed):
    provider, *_ = feed
    parent = "a" * 16
    provider.reader.request_samples.return_value = [
        row(parent_span_id=parent),
        row(2, parent_span_id=parent, target="web"),
        row(3, parent_span_id=f"{3:016x}"),
        row(4, parent_span_id="0" * 16),
        row(5, parent_span_id="x" * 16),
        row(6, parent_span_id=None),
        row(7, parent_span_id=parent, epoch="2" * 32),
    ]
    log, span = provider.evidence("project")
    assert log["kind"] == "log" and "parent_span_id" not in log
    assert span["kind"] == "span" and span["parent_span_id"] == parent
    assert log["trace_id"] == span["trace_id"] == f"{1:032x}"
    detail = {k: v for k, v in span.items() if k not in telemetry.FIELDS}
    assert telemetry._project("span", detail, "app") == detail


def test_reserves_recovery_space_and_excludes_foreign_or_unsafe_rows(feed):
    provider, *_ = feed
    provider.reader.request_samples.return_value = [row(n) for n in range(1, 150)] + [
        row(150, epoch="2" * 32),
        row(151, target="api-" + "3" * 16),
        row(152, observed_at=101),
        row(153, duration_ms=True),
        row(154, path="/private"),
        row(155, span_id="0" * 16),
        row(156, target="web", epoch=None),
        row(157, timeout=True),
        '{"epoch":"old",' + row(158)[1:],
        '{"observed_at":0,' + row(159)[1:],
        "x" * 512,
        "[]",
        '{"target":"web","method":"GET","status":200}',
    ]
    result = provider.evidence("project")
    assert len(result) == 98
    assert [int(r["span_id"], 16) for r in result[::2]] == list(range(101, 150))


@pytest.mark.parametrize(
    "drift", ["environment", "generation", "release", "project", "observed", "race"]
)
def test_no_attribution_across_runtime_changes(feed, drift):
    provider, actual, env, _ = feed
    if drift == "environment":
        env["id"] = "other"
    if drift == "generation":
        actual["generation"] = 1
    if drift == "release":
        actual["revision_id"] = "old"
    if drift == "observed":
        env["observed"]["web-id"] = {}
    if drift == "race":

        def read(*_):
            env["revision_id"] = "new"
            return [row()]

        provider.reader.request_samples.side_effect = read
    assert provider.evidence("other" if drift == "project" else "project") == []
    assert provider.reader.request_samples.call_count == int(drift == "race")


@pytest.mark.parametrize("drift", ["none", "epoch", "route", "scope", "image", "container", "restart"])
def test_read_only_container_checks_before_and_after_logs(monkeypatch, drift):
    monkeypatch.setattr(docker, "local_endpoint", lambda: "unix:///unused")
    reader = docker.GatewayReader(SCOPE, NAME)
    actual = deployed()
    changed = False

    def inspect(command, *args, timeout):
        nonlocal changed
        assert timeout == 3
        if command == "logs":
            assert args == ("--tail", "200", digest("gateway"))
            changed = True
            return row()
        fault = drift if changed else None
        if command == "exec":
            assert args == (digest("gateway"), "cat", "/tmp/active")
            return json.dumps(
                dict(
                    target="other" if fault == "route" else TARGET,
                    epoch="2" * 32 if fault == "epoch" else EPOCH,
                )
            )
        assert command == "inspect" and args[-3:] == tuple(
            NAME + "-" + n for n in ("gateway", TARGET, "web")
        )
        lines = []
        for name in ("gateway", "api", "web"):
            scope = digest("other" if fault == "scope" else SCOPE)
            cid = digest("other" if fault == "container" else name)
            version = (
                reader._gateway_version if name == "gateway" else actual["services"][name]["version"]
            )
            image = "old" if fault == "image" else "image"
            start = "new" if fault == "restart" else "start"
            lines.append(f"{cid} true {start} {image} {version} {scope}")
        return "\n".join(lines)

    reader.docker = inspect
    actual["gateway"] = reader.gateway_binding(TARGET, actual["services"])
    with pytest.raises(HostingError) if drift != "none" else nullcontext():
        assert reader.request_samples(actual) == [row()]
