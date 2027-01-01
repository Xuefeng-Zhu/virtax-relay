"""Pinned Python SDK over gRPC to the official TS test control. No VM, no KVM.

Only exec output is scripted. The fake handles disk, Point and machine RPCs.
"""

import json
import multiprocessing
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from unittest.mock import patch

import grpc
import pytest
import uvicorn
import virtax
from fastapi.testclient import TestClient
from virtax._dial import dialing  # Same loopback override as upstream Python tests.

from scripts import relay_move
from scripts.evidence import Experiment
from server import native, runner
from server.app import application
from server.local import postgres
from server.provider import Pending, ReviewRequired
from server.workload import INVALID_ARTIFACT, execute

CONTROL = """
import {control} from 'virtax/testing';
const fixtures = JSON.parse(process.env.FIXTURES);
const states = new Map();
const snapshots = new Map();
const cluster = await control({address: '127.0.0.1', exec({machine, command, env}) {
    if (Object.keys(env).length || command[0] !== '/usr/local/bin/python' ||
        command[1] !== '/opt/relay/workload.py' || command.length !== 3) return {code: 1};
    // Simulate guest output from the fixed fixtures without ever executing RPC input.
    for (const p of cluster.state.points.values()) {
        if (!snapshots.has(p.id)) snapshots.set(p.id, states.get(p.of) ?? fixtures.baseline);
    }
    const point = cluster.state.machines.get(machine).labels['relay-point'];
    if (!states.has(machine)) states.set(machine, snapshots.get(point) ?? fixtures.baseline);
    const previous = states.get(machine);
    if (command[2] !== 'status' && command[2] !== previous.strategy) {
        states.set(machine, {...fixtures[command[2]], progress: previous.progress + 1});
    }
    return {output: JSON.stringify(states.get(machine))};
}});
console.log(cluster.server.port);
process.on('SIGTERM', async () => {await cluster.close(); process.exit(0)});
"""


@pytest.fixture()
def provider(monkeypatch):
    baseline = execute("baseline")
    states = {key: execute(key, baseline) for key in ("baseline", "quick", "robust")}
    server = subprocess.Popen(
        ["node", "--input-type=module", "-e", CONTROL],
        cwd=Path(__file__).resolve().parents[1] / "web",
        env={"PATH": os.environ["PATH"], "FIXTURES": json.dumps(states)},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        monkeypatch.setattr(dialing, "outside_fake", "127.0.0.1")
        monkeypatch.setattr(dialing, "outside_port", int(server.stdout.readline()))
        monkeypatch.setenv("VIRTAX_API", "https://control.invalid")
        monkeypatch.setenv("VIRTAX_API_KEY", "loopback-proof-only")
        adapter = native.NativeProvider()
        try:
            yield adapter
        finally:
            adapter.close()
    finally:
        server.terminate()
        server.wait(timeout=10)


def settle(adapter, kind, op, recover=False, **args):
    """Iterate the same pending → lookup path as the worker."""
    until = time.monotonic() + 5
    while True:
        try:
            return adapter.apply(kind, op, {"run_id": "trial", **args}, recover=recover)
        except Pending:
            if time.monotonic() >= until:
                raise
            time.sleep(0.025)
            recover = True


def test_native_requires_explicit_https_and_proof(monkeypatch):
    monkeypatch.delenv("VIRTAX_API_KEY", raising=False)
    monkeypatch.setenv("VIRTAX_API", "https://control.invalid")
    with pytest.raises(ValueError):
        native.NativeProvider()
    monkeypatch.setenv("VIRTAX_API_KEY", "test-only")
    monkeypatch.setenv("VIRTAX_API", "plain.invalid")
    with pytest.raises(ValueError):
        native.NativeProvider()
    for host in (
        "127.0.0.1",
        "host.invalid:443",
        "secret@host.invalid",
        "host.invalid/path",
        "bad..test",
    ):
        monkeypatch.setenv("VIRTAX_API", "https://" + host)
        with pytest.raises(ValueError) as failure:
            native.configuration()
        assert host not in str(failure.value)
    monkeypatch.setenv("VIRTAX_API", "https://CTRL.example.invalid")
    assert native.configuration() == "https://ctrl.example.invalid"
    monkeypatch.setenv("VIRTAX_API_KEY", "  ")
    with pytest.raises(ValueError):
        native.configuration()


@pytest.fixture()
def one_server(monkeypatch):
    address = "10.255.255.251"
    monkeypatch.setenv("RELAY_ONE_SERVER_ID", "dedicated-test-01")
    monkeypatch.setenv("VIRTAX_API", address)
    monkeypatch.setenv("VIRTAX_API_KEY", "loopback-proof-only")
    for name in list(os.environ):
        if name.lower() in {"grpc_proxy", "https_proxy", "http_proxy", "all_proxy"}:
            monkeypatch.delenv(name)
    monkeypatch.setattr(native.platform, "system", lambda: "Linux")
    addresses = [{"addr_info": [{"local": address}]}]
    routes = [{"type": "local", "dev": "lo", "dst": address}]

    def ip(command, **kwargs):
        assert command[:3] == ["ip", "-j", "-4"]
        assert set(kwargs["env"]) == {"PATH", "LC_ALL"}
        assert kwargs["check"] and kwargs["timeout"] == 3
        if command[3:] == ["address", "show"]:
            data = addresses
        else:
            assert command[3:5] == ["route", "get"]
            data = routes
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(data))

    monkeypatch.setattr(native.subprocess, "run", ip)
    return addresses, routes


def test_one_server_requires_explicit_opt_in_and_binds_installation(one_server, monkeypatch):
    assert native.configuration() == "one-server:dedicated-test-01@10.255.255.251"
    monkeypatch.setenv("RELAY_ONE_SERVER_ID", "dedicated-test-02")
    assert native.configuration() == "one-server:dedicated-test-02@10.255.255.251"
    for bad_id in ("", "short", "id/value@invalid", "loopback-proof-only"):
        monkeypatch.setenv("RELAY_ONE_SERVER_ID", bad_id)
        with pytest.raises(ValueError):
            native.configuration()
    monkeypatch.delenv("RELAY_ONE_SERVER_ID")
    with pytest.raises(ValueError, match="HTTPS"):
        native.configuration()


def test_one_server_rejects_nonlocal_or_unverifiable_control(one_server, monkeypatch):
    addresses, routes = one_server
    for host in ("127.0.0.1", "169.254.169.254", "8.8.8.8", "ctrl.invalid", "::1", "10.0.0.1:7400"):
        monkeypatch.setenv("VIRTAX_API", host)
        with pytest.raises(ValueError, match="assigned private"):
            native.configuration()
    monkeypatch.setenv("VIRTAX_API", "10.255.255.251")
    for bad in (
        {"type": "unicast"},
        {"dev": "eth0"},
        {"dst": "10.0.0.15"},
        {"gateway": "10.0.0.1"},
        {"via": "10.0.0.1"},
    ):
        with patch.dict(routes[0], bad), pytest.raises(ValueError, match="local route"):
            native.configuration()
    addresses.clear()
    with pytest.raises(ValueError, match="local route"):
        native.configuration()
    with patch("server.native.subprocess.run", side_effect=FileNotFoundError), pytest.raises(ValueError):
        native.configuration()


def test_one_server_requires_pinned_sdk_linux_no_proxy_and_proof(one_server, monkeypatch):
    for key, value in (("VIRTAX_API_KEY", ""), ("grpc_proxy", "proxy"), ("HTTPS_PROXY", "proxy")):
        with patch.dict(os.environ, {key: value}), pytest.raises(ValueError):
            native.configuration()
    with patch.object(virtax, "__version__", "0.1.26"), pytest.raises(ValueError):
        native.configuration()
    monkeypatch.setattr(native.platform, "system", lambda: "Darwin")
    with pytest.raises(ValueError):
        native.configuration()
    monkeypatch.setenv("VIRTAX_API", "https://control.invalid")
    assert native.configuration() == "https://control.invalid"


def test_one_server_rpc_pins_control_and_checks_topology(provider, one_server, monkeypatch):
    # Every bare SDK connection is intercepted before gRPC dials. The official
    # control double supplies the real cluster response and simulated VM.
    channel = grpc.insecure_channel
    targets = []

    def loopback(target, **kwargs):
        targets.append(target)
        assert target == "10.255.255.251:7400"
        return channel(f"127.0.0.1:{dialing.outside_port}", **kwargs)

    monkeypatch.setattr(grpc, "insecure_channel", loopback)
    adapter = native.NativeProvider()
    try:
        client = adapter.client
        wire = client._wire
        with patch.object(wire, "unary", wraps=wire.unary) as calls:
            actual = client.cluster.nodes()
            wire.found_again()
            assert calls.call_count == 1  # No implicit leader discovery, even on reconnect.
        with pytest.raises(ReviewRequired, match="destination changed"):
            wire._channel_to("10.255.255.250")
        with patch.object(dialing, "port", 80), pytest.raises(ReviewRequired, match="destination"):
            wire._channel()
        control = replace(actual.controls[0], at="10.255.255.251")
        worker = next(m for m in actual.members if m.kind == "worker")
        nodes = replace(actual, controls=(control,), members=(worker,), leader=control.name)
        with patch.object(client.cluster, "nodes") as read:
            for suspect in (
                replace(nodes, leader=None),
                replace(nodes, leader="other"),
                replace(nodes, members=(worker, worker)),
                replace(nodes, controls=(control, control)),
                replace(nodes, controls=(replace(control, at="10.255.255.248"),)),
                replace(nodes, controls=(replace(control, at="other.invalid"),)),
            ):
                read.return_value = suspect
                with pytest.raises(ReviewRequired):
                    settle(adapter, "start", "suspect")
            assert not client.disk.list()
            read.return_value = nodes
            vm = settle(adapter, "start", "one-server")
            assert vm["state"]["strategy"] == "baseline"
            with pytest.raises(ReviewRequired, match="cannot move"):
                settle(adapter, "move", "forbidden", machine_id=vm["machine_id"])
        assert targets == ["10.255.255.251:7400"]
    finally:
        adapter.close()


def _loopback_execute(port, pipe, endpoint, kind, oid, args, recover):
    # Spawned processes import a fresh SDK. Apply its test-only override there.
    dialing.outside_fake = "127.0.0.1"
    dialing.outside_port = port
    runner._execute(pipe, endpoint, kind, oid, args, recover)


def test_multi_server_preserves_local_pin_and_requires_two_workers(provider, one_server, monkeypatch):
    monkeypatch.setenv("RELAY_CLUSTER_ID", "dedicated-test-01")
    with pytest.raises(ValueError, match="Choose either"):
        native.configuration()
    monkeypatch.delenv("RELAY_ONE_SERVER_ID")
    assert native.configuration() == "cluster:dedicated-test-01@10.255.255.251"
    adapter = native.NativeProvider()
    try:
        with pytest.raises(ReviewRequired, match="destination changed"):
            adapter.client._wire._channel_to("10.255.255.250")
        actual = provider.client.cluster.nodes()
        control = replace(actual.controls[0], at="10.255.255.251")
        worker = next(node for node in actual.members if node.kind == "worker")
        nodes = replace(actual, controls=(control,), leader=control.name)
        with patch.object(adapter.client.cluster, "nodes") as read:
            read.return_value = replace(nodes, members=(worker,))
            with pytest.raises(ReviewRequired, match="at least two"):
                adapter._verify_topology("start", {})
            nodes = replace(nodes, members=(worker, replace(worker, name="worker-b")))
            read.return_value = nodes
            adapter._verify_topology("move", {"worker_id": "worker-b"})
            with pytest.raises(ReviewRequired, match="not a member"):
                adapter._verify_topology("move", {"worker_id": "worker-c"})
            read.return_value = replace(nodes, controls=(replace(control, at="external.invalid"),))
            with pytest.raises(ReviewRequired, match="not local"):
                adapter._verify_topology("start", {})
        monkeypatch.setenv("VIRTAX_API", "10.0.0.15")
        with pytest.raises(ValueError, match="local route"):
            native.configuration()
    finally:
        adapter.close()


def test_isolated_runner_commits_before_create_and_recovers(provider, monkeypatch):
    monkeypatch.setattr(runner, "_execute", partial(_loopback_execute, dialing.outside_port))
    isolated = runner.NativeRunner()
    args = {"run_id": "trial"}
    changes = []

    def save(change):
        # The child must wait for the controller's acknowledgement before writing.
        if not change.get("machine_id"):
            assert not provider.client.machine.list()
        changes.append(change)

    vm = isolated.apply("start", "isolated", args, recover=False, record=save)
    disk, mid = vm["disk_id"], vm["machine_id"]
    assert changes == [
        {"disk_id": disk, "disk_intent": True},
        {"disk_id": disk, "machine_requested": True},
        {"disk_id": disk, "machine_id": mid, "machine_requested": True},
    ]
    assert vm["state"]["strategy"] == "baseline"
    resumed = isolated.apply(
        "start", "isolated", dict(args, allocation=changes[-1]), recover=True, record=changes.append
    )
    assert resumed == vm
    assert [m.id for m in provider.client.machine.list()] == [mid]
    assert [d.id for d in provider.client.disk.list()] == [disk]
    with pytest.raises(Pending, match="none visible"):
        isolated.apply("start", "missing", args, recover=True, record=changes.append)
    with pytest.raises(ReviewRequired, match="Point"):
        isolated.apply("fork", "no-point", args, recover=False, record=changes.append)
    monkeypatch.setenv("VIRTAX_API", "https://other.invalid")
    with pytest.raises(ReviewRequired, match="no longer matches"):
        isolated.apply("start", "different", args, recover=False, record=changes.append)
    monkeypatch.setenv("VIRTAX_API", "127.0.0.1")
    with pytest.raises(ReviewRequired, match="no longer valid"):
        isolated.apply("start", "invalid", args, recover=False, record=changes.append)


def _unresponsive_worker(_pipe):
    time.sleep(60)


def test_runner_timeout_reaps_child_and_interrupt_prevents_dispatch(monkeypatch):
    monkeypatch.setenv("VIRTAX_API", "https://control.invalid")
    monkeypatch.setenv("VIRTAX_API_KEY", "test-only")
    isolated = runner.NativeRunner()
    spawned = []
    process = multiprocessing.get_context("spawn").Process
    start = process.start

    def remember_pid(child):
        start(child)
        spawned.append(child.pid)

    monkeypatch.setattr(process, "start", remember_pid)
    with pytest.raises(Pending, match="interrupted"):
        isolated._run(_unresponsive_worker, (), record=None, timeout=0.1)
    (pid,) = spawned
    # waitpid would return immediately with (0, 0) for a live child, or return
    # its exit status for a zombie. Neither may remain after _run returns.
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
    isolated.interrupt()
    with pytest.raises(Pending, match="stopping"):
        isolated._run(_unresponsive_worker, (), record=None, timeout=0.1)
    assert spawned == [pid]


def test_create_requires_consistent_point_intent(provider):
    for kind in ("start", "fork", "restore"):
        invalid = [{"point_id": value} for value in ("", " ", None, 1)]
        invalid.append({"point_id": "pnt_other"} if kind == "start" else {})
        for request in invalid:
            for recover in (False, True):
                with pytest.raises(ReviewRequired, match="Point"):
                    provider.apply(kind, "invalid", {"run_id": "trial", **request}, recover=recover)
    assert not provider.client.machine.list()
    assert not provider.client.disk.list()


def test_sdk_lifecycle(provider):
    assert virtax.__version__ == "0.1.25"
    vm = settle(provider, "start", "s")
    mid = vm["machine_id"]
    concrete = provider.client.machine.get(mid)
    assert concrete.inside.command == (native.PYTHON,)
    assert concrete.inside.args == ("-c", native._bootstrap())
    assert "loopback-proof-only" not in repr(concrete)
    point = settle(provider, "checkpoint", "c", machine_id=mid)
    assert settle(provider, "checkpoint", "c", recover=True, machine_id=mid) == point
    # Snapshot disks may share the source's labels. Recover only a writable boot disk.
    assert settle(provider, "start", "s", recover=True) == vm
    child = settle(provider, "fork", "f", **point)
    changed = settle(provider, "mutate", "u", machine_id=mid, strategy="quick")
    assert changed["state"]["strategy"] == "quick"
    assert settle(provider, "mutate", "u", recover=True, machine_id=mid, strategy="quick") == changed
    with pytest.raises(ReviewRequired, match="unconfirmed"):
        settle(provider, "mutate", "lost", recover=True, machine_id=mid, strategy="robust")
    restored = settle(provider, "restore", "r", **point)
    machines = [vm, child, restored]
    assert len({m["machine_id"] for m in machines}) == 3
    assert len({m["disk_id"] for m in machines}) == 3
    assert len(provider.client.machine.list()) == 3
    target = {"source_worker_id": vm["worker_id"], "worker_id": "worker-2"}
    moved = settle(provider, "move", "m", machine_id=mid, **target)
    assert moved["worker_id"] == "worker-2" and moved["safe_to_drain"] is False
    assert settle(provider, "move", "m", recover=True, machine_id=mid, **target) == moved
    assert settle(provider, "inspect", "i", machine_id=mid)["state"] == changed["state"]
    with pytest.raises(ReviewRequired, match="source"):
        settle(provider, "move", "m2", machine_id=mid, **target)
    with pytest.raises(ReviewRequired, match="Ownership"):
        settle(provider, "destroy", "d", owner_op_id="s", machine_id=mid, disk_id=child["disk_id"])
    with pytest.raises(ReviewRequired, match="Ownership"):
        settle(provider, "destroy", "d", run_id="other", owner_op_id="c", **point)
    for i, machine in enumerate(machines):
        ids = {k: machine[k] for k in ("machine_id", "disk_id")}
        ids["owner_op_id"] = ("s", "f", "r")[i]
        assert settle(provider, "destroy", f"d{i}", **ids) == {}
        assert settle(provider, "destroy", f"d{i}", recover=True, **ids) == {}
    assert settle(provider, "destroy", "p", owner_op_id="c", **point) == {}
    assert settle(provider, "destroy", "p", recover=True, owner_op_id="c", **point) == {}
    assert not provider.client.machine.list()
    assert not provider.client.point.list()
    assert not provider.client.disk.list(frozen=False)


def test_lost_create_reply_reconnects_without_repetition(provider, monkeypatch):
    create = provider.client.machine.create

    def lose_reply(*args, **kwargs):
        create(*args, **kwargs)
        raise virtax.Unavailable(virtax.ConnectionLost(), "must not leak")

    monkeypatch.setattr(provider.client.machine, "create", lose_reply)
    with pytest.raises(Pending, match="with disk") as failure:
        provider.apply("start", "lost", {"run_id": "trial"}, recover=False)
    assert "leak" not in str(failure.value)
    provider.close()
    resumed = native.NativeProvider()
    try:
        found = settle(resumed, "start", "lost", recover=True)
        assert [m.id for m in resumed.client.machine.list()] == [found["machine_id"]]
        assert [d.id for d in resumed.client.disk.list()] == [found["disk_id"]]
    finally:
        resumed.close()


def test_api_experiment_against_sdk_control(provider, tmp_path):
    """Connect the evidence client to FastAPI, PostgreSQL and the SDK test control."""

    class InProcess(Experiment):
        def request(self, path, body=None, key=None, *, raw=False):
            if body is None:
                app.state.worker.tick()
                response = client.get(path)
            else:
                response = client.post(path, json=body, headers={"Idempotency-Key": key})
            response.raise_for_status()
            return response.content if raw else response.json()

    with postgres(tmp_path) as url:
        app = application(url, provider="virtax", adapter=provider, background=False)
        with TestClient(app) as client:
            trial = InProcess(port=None, provider="virtax")
            trial.execute()
            trial.cleanup()
            assert all(check["passed"] for check in trial.report["checks"])
            assert not provider.client.machine.list()
            assert not provider.client.point.list()
            assert not provider.client.disk.list(frozen=False)


def test_relay_move_client_reconciles_same_start_on_postgres(provider, tmp_path, monkeypatch):
    """Lose the controller after committing the real SDK double's allocation.

    No process is signalled in this test. The interrupted worker abandons its
    session and a fresh worker observes the same VM on the same database.
    """
    from server import controller

    class Interrupted(BaseException):
        pass

    record = controller.record_allocation
    interruptions = []

    def after_record(db, op, observed):
        record(db, op, observed)
        if observed.get("machine_id") and not interruptions:
            interruptions.append(observed)
            raise Interrupted

    monkeypatch.setattr(controller, "record_allocation", after_record)
    monkeypatch.setattr(relay_move, "controller_handle", lambda *_: os.open(os.devnull, os.O_RDONLY))
    signals = []
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, sig: signals.append(sig), raising=False)

    def request(self, path, body=None, key=None, *, raw=False):
        if body is None:
            try:
                app.state.worker.tick()
            except Interrupted:
                app.state.worker = controller.Worker(app.state.worker.database, "virtax", provider)
            response = client.get(path)
        else:
            response = client.post(path, json=body, headers={"Idempotency-Key": key})
        response.raise_for_status()
        value = response.json()
        if path == "/api/controller" and signals:
            value["pid"] += 1
        return value

    monkeypatch.setattr(Experiment, "request", request)
    with postgres(tmp_path) as url:
        app = application(url, provider="virtax", adapter=provider, background=False)
        with TestClient(app) as client:
            trial = relay_move.MoveTrial(
                None, "virtax", tmp_path / "move.json", ["worker-2"], os.getpid()
            )
            trial.execute()
            assert signals == [signal.SIGKILL]
            assert len(interruptions) == len(provider.client.machine.list()) == 1
            assert trial.report["steps"][0]["attempts"] >= 2
            assert (
                trial.report["interruption"]["allocation"]["machine_id"]
                == interruptions[0]["machine_id"]
            )
            assert trial.report["steps"][3]["safe_to_drain"] is False
            assert trial.report["steps"][3]["worker_id"] == "worker-2"
            trial.cleanup()
            assert not provider.client.machine.list()
            assert not provider.client.disk.list(frozen=False)


def test_move_trial_rejects_foreign_pid():
    with pytest.raises(ValueError, match="controller"):
        relay_move.controller_handle(os.getpid(), {"pid": os.getpid(), "provider": "virtax"})
    with pytest.raises(ValueError, match="controller"):
        relay_move.controller_handle(123, {"pid": 456, "provider": "virtax"})


def test_move_trial_cli_over_http(provider, tmp_path):
    """The actual CLI talks to a loopback-only app with the SDK test control."""
    output = tmp_path / "move.json"
    with postgres(tmp_path) as url, socket.socket() as listener:
        app = application(url, provider="virtax", adapter=provider)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < until
                time.sleep(0.025)
            command = [
                sys.executable,
                "scripts/relay_move.py",
                "--port",
                str(port),
                "--native",
                "--target-worker",
                "worker-1",
                "--target-worker",
                "worker-2",
                "--output",
                str(output),
                "--cleanup",
            ]
            env = {"PATH": os.environ["PATH"]}
            subprocess.run(command, check=True, timeout=45, env=env)
            report = json.loads(output.read_text())
            assert report["passed"] and report["interruption_requested"] is False
            assert report["provider"] == "virtax"
            assert all(r["destroyed"] for r in report["resources"])
            assert not provider.client.machine.list()
            assert not provider.client.disk.list(frozen=False)
            assert subprocess.run(command, timeout=5, env=env).returncode != 0
            assert json.loads(output.read_text()) == report
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def test_incomplete_inventory_never_creates(provider):
    args = {"run_id": "trial"}
    with pytest.raises(Pending, match="none visible"):
        provider.apply("start", "uncertain", args, recover=True)
    assert provider.client.disk.list() == []
    labels = {"relay-run": "trial", "relay-kind": "start", "relay-op": "uncertain"}
    disk = provider.client.disk.from_image(native.IMAGE, labels=labels)
    with pytest.raises(Pending, match=disk.id):
        provider.apply("start", "uncertain", args, recover=True)
    provider.client.disk.from_image(native.IMAGE, labels=labels)
    with pytest.raises(ReviewRequired, match="Ambiguous"):
        provider.apply("start", "uncertain", args, recover=True)
    assert provider.client.machine.list() == []


def test_recovery_rejects_bad_storage_and_unsettled_placement(provider):
    vm = settle(provider, "start", "vm")
    args = {"machine_id": vm["machine_id"], "run_id": "trial"}
    checkpoint = settle(provider, "checkpoint", "point", machine_id=vm["machine_id"])
    point = provider.client.point.get(checkpoint["point_id"])
    for field in ("failed", "doubtful"):
        invalid = replace(point, **{field: "test-only storage issue"})
        with patch.object(provider.client.point, "list", return_value=[invalid]):
            with pytest.raises(ReviewRequired, match=point.id):
                provider.apply("checkpoint", "point", args, recover=True)
    with patch.object(provider.client.point, "list", return_value=[replace(point, ready=False)]):
        with pytest.raises(Pending, match=point.id):
            provider.apply("checkpoint", "point", args, recover=True)

    machine = provider.client.machine.get(vm["machine_id"])
    move = dict(args, source_worker_id=machine.on, worker_id="worker-2")
    arriving = replace(machine, on="worker-2", arriving=virtax.Arriving(from_=machine.on))
    called_off = virtax.LastCalledOff(doing="move", why="test", at=datetime.now(timezone.utc))
    with patch.object(provider.client.machine, "move") as write:
        for status, expected in (
            (arriving, Pending),
            (replace(machine, called_off=called_off), ReviewRequired),
            (replace(machine, on="worker-2", called_off=called_off), ReviewRequired),
        ):
            with patch.object(provider.client.machine, "get", return_value=status):
                with pytest.raises(expected):
                    provider.apply("move", "move", move, recover=True)
        write.assert_not_called()


def test_destroy_refuses_stopped_machine_during_start(provider):
    vm = settle(provider, "start", "vm")
    args = {"machine_id": vm["machine_id"], "disk_id": vm["disk_id"], "owner_op_id": "vm"}
    machines = provider.client.machine
    starting = replace(machines.get(vm["machine_id"]), phase="stopped", wanted="running", on=None)
    with (
        patch.object(machines, "get", return_value=starting),
        patch.object(machines, "stop") as stop,
        patch.object(machines, "remove") as remove,
        patch.object(provider.client.disk, "remove") as remove_disk,
    ):
        with pytest.raises(ReviewRequired, match="transition"):
            settle(provider, "destroy", "cleanup", **args)
        stop.assert_not_called()
        remove.assert_not_called()
        remove_disk.assert_not_called()


def test_rejected_file_and_noncanonical_guest_evidence_require_review(provider):
    vm = settle(provider, "start", "vm")
    state = vm["state"]
    # Python equality would allow both substitutes. The guest contract uses JSON types.
    noncanonical = dict(state, passed=float(state["passed"]))
    assert noncanonical == state
    for payload, code, reason in (
        (state, INVALID_ARTIFACT, "Resident rejected"),
        (noncanonical, 0, "Invalid guest evidence"),
        (dict(state, progress=True), 0, "Invalid guest evidence"),
        (dict(state, extra="unexpected"), 0, "Invalid guest evidence"),
    ):
        with patch.object(provider.client.inside, "exec") as execute_rpc:
            stream = execute_rpc.return_value.__enter__.return_value
            stream.__iter__.return_value = [
                virtax.Errors(bytes=b"private guest diagnostic"),
                virtax.Output(bytes=json.dumps(payload).encode()),
                virtax.Exited(code=code),
            ]
            with pytest.raises(ReviewRequired, match=reason) as failure:
                settle(provider, "inspect", "read", machine_id=vm["machine_id"])
            assert "private guest diagnostic" not in str(failure.value)


def test_oci_entrypoint_runs_as_local_process(monkeypatch):
    # Run the same command locally, substituting a temp path for the VM boot path.
    # macOS Unix sockets have a 104-byte path limit.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        script = Path(directory) / "relay" / "workload.py"
        monkeypatch.setattr(native, "SCRIPT", str(script))
        resident = subprocess.Popen([sys.executable, "-c", native._bootstrap()])
        try:
            for _ in range(100):
                if (script.parent / ".relay" / "agent.sock").exists():
                    break
                time.sleep(0.02)
            result = subprocess.check_output([sys.executable, script, "status"], timeout=10)
            state = json.loads(result)
            assert state["source"] == (script.parent / ".relay" / "duration.py").read_text()
            assert state["progress"] == 1
        finally:
            resident.terminate()
            resident.wait(timeout=10)


def test_sdk_power(provider):
    vm = settle(provider, "start", "s")
    mid, disk = vm["machine_id"], vm["disk_id"]
    args = {"machine_id": mid, "disk_id": disk, "owner_op_id": "s"}
    with (
        patch.object(
            provider.client.machine, "hibernate", wraps=provider.client.machine.hibernate
        ) as hibernate,
        patch.object(provider.client.machine, "wake", wraps=provider.client.machine.wake) as wake,
    ):
        down = settle(provider, "hibernate", "h", **args)
        assert down == {"phase": "hibernated", "machine_id": mid, "worker_id": None}
        assert provider.client.machine.get(mid).phase == "hibernated"
        assert provider.client.machine.get(mid).labels["relay-op"] == "s"
        assert hibernate.call_count == 1
        assert settle(provider, "hibernate", "h", recover=True, **args) == down
        assert hibernate.call_count == 1
        up = settle(provider, "wake", "w", **args)
        assert up["phase"] == "running" and up["machine_id"] == mid and up["worker_id"]
        assert "state" in up
        assert provider.client.machine.get(mid).phase == "running"
        assert provider.client.machine.get(mid).labels["relay-op"] == "s"
        assert wake.call_count == 1
        assert up["state"] == vm["state"]
        assert settle(provider, "wake", "w", recover=True, **args) == up
        assert wake.call_count == 1
        with pytest.raises(ReviewRequired, match="Unexpected machine"):
            settle(provider, "hibernate", "bad", **dict(args, disk_id="wrong"))
        assert hibernate.call_count == 1
        settle(provider, "hibernate", "again", **args)
        assert settle(provider, "destroy", "remove", **args) == {}


def test_allocation_recorded_before_guest_verification(provider, tmp_path):
    from server.controller import Command, Start, submit
    from server.db import DB

    with postgres(tmp_path) as url:
        app = application(url, provider="virtax", adapter=provider, background=False)
        with TestClient(app) as http, DB(url).connect() as db:
            op = submit(db, "virtax", "trial-start", Start(provider="virtax"))

            def fail(machine):
                row = db.execute("SELECT * FROM resources WHERE operation_id=%s", (op["id"],)).fetchone()
                assert row["id"] == machine.id
                assert row["disk_id"] == native._boot(machine)
                raise ReviewRequired("Guest refused")

            with patch.object(provider, "_guest", side_effect=fail):
                assert app.state.worker.tick()
            state = http.get("/api/runs/" + op["run_id"]).json()
            assert state["operations"][0]["status"] == "review"
            assert not state["branches"]
            (resource,) = state["resources"]
            assert resource["id"] == state["operations"][0]["allocation"]["machine_id"]
            submit(
                db,
                "virtax",
                "remove-owned",
                Command(kind="destroy", resource_id=resource["id"]),
                op["run_id"],
            )
            assert app.state.worker.tick()
            assert not provider.client.machine.list() and not provider.client.disk.list(frozen=False)


def test_recover_disk_only_if_create_not_yet_dispatched(provider):
    args = {"run_id": "trial"}
    saved = {}

    class Interrupted(BaseException):
        pass

    def interrupt(data):
        saved.update(data)
        raise Interrupted

    with patch.object(provider.client.machine, "create", wraps=provider.client.machine.create) as create:
        with pytest.raises(Interrupted):
            provider.apply("start", "disk-stage", args, recover=False, record=interrupt)
        assert not create.called and saved["disk_intent"]
        with pytest.raises(Pending):
            provider.apply(
                "start",
                "disk-stage",
                dict(args, allocation=dict(saved, machine_requested=True)),
                recover=True,
            )
        assert not create.called
        found = provider.apply(
            "start", "disk-stage", dict(args, allocation=dict(saved)), recover=True, record=saved.update
        )
        assert saved["machine_id"] == found["machine_id"] and create.call_count == 1
        assert provider.apply("start", "disk-stage", dict(args, allocation=saved), recover=True) == found
        assert create.call_count == 1


def test_isolated_create_requires_commit_ack(provider, monkeypatch):
    monkeypatch.setattr(runner, "_execute", partial(_loopback_execute, dialing.outside_port))
    isolated = runner.NativeRunner()
    saved = {}

    def reject_dispatch(change):
        if change.get("machine_requested"):
            raise ReviewRequired("Cannot commit dispatch")
        saved.update(change)

    with pytest.raises(ReviewRequired, match="Cannot commit dispatch"):
        isolated.apply(
            "start", "uncommitted", {"run_id": "trial"}, recover=False, record=reject_dispatch
        )
    assert saved["disk_intent"]
    assert [d.id for d in provider.client.disk.list()] == [saved["disk_id"]]
    assert not provider.client.machine.list()


def test_single_server_move_rejected_before_branch_lock(provider, tmp_path, monkeypatch):
    from server.controller import Start, submit
    from server.db import DB

    monkeypatch.setattr(provider, "endpoint", "one-server:isolated-test@10.0.0.1")
    with postgres(tmp_path) as url:
        app = application(url, provider="virtax", adapter=provider, background=False)
        with TestClient(app) as client, DB(url).connect() as db:
            created = submit(db, "virtax", "test-local-start", Start(provider="virtax"))
            assert app.state.worker.tick()
            path = "/api/runs/" + created["run_id"]
            before = client.get(path).json()
            assert before["single_server"] and before["branches"][0]["phase"] == "running"
            response = client.post(
                path + "/operations",
                headers={"Idempotency-Key": "test-local-move"},
                json=dict(
                    kind="move",
                    branch_id=before["branches"][0]["id"],
                    generation=1,
                    worker_id="unavailable",
                ),
            )
            assert response.status_code == 409
            assert client.get(path).json() == before
            assert not app.state.worker.tick()
