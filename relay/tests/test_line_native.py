"""Protocol doubles only. No native evidence, privileged operations or credentials."""

import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts import line_native as bench
from scripts.verify_workstream import read_record
from server import line_runtime
from server.line_driver import LocalDriver, cold_text, guest_text, sha
from server.provider import ReviewRequired

SAMPLE = line_runtime._EXAMPLES / "workstream/draft.zip"


@pytest.fixture
def host(monkeypatch):
    m = MagicMock()
    instance = MagicMock(return_value=m)
    monkeypatch.setattr(bench, "Native", instance)
    monkeypatch.setattr(bench, "check_host", lambda: None)
    monkeypatch.setattr(bench, "_require_local_address", lambda addr: None)
    monkeypatch.setattr(bench, "host_counters", lambda: dict(MemAvailable=6 * bench.GIB))
    worker = SimpleNamespace(
        kind="worker",
        at="local",
        health="alive",
        membership="serving",
        placement="included",
        held=False,
        cpus=4,
        memory_total=8 * bench.GIB,
        memory_in_use=bench.GIB,
        disk=20 * bench.GIB,
        disk_used=0,
    )
    m.client.cluster.nodes.return_value.members = [worker]
    m.client.cluster.pool.return_value = SimpleNamespace(
        volumes=[SimpleNamespace(size=10 * bench.GIB, used=0)], reserve=0
    )
    m.client.machine.list.return_value = m.client.disk.list.return_value = (
        m.client.point.list.return_value
    ) = []
    m.items = {n: dict(disk_id=n) for n in ("launch", "restore", "restart")}
    m.launch.return_value = "A"
    m.restore.return_value = "B"
    m.restart.return_value = "cold"
    m.capture.return_value = "point"
    return m, worker, instance


def test_default_dry_run_cannot_create_provider(host, tmp_path):
    m, _, init = host
    bench.run(SAMPLE, tmp_path / "test", None)
    with pytest.raises(ReviewRequired):
        bench.run(SAMPLE, tmp_path / "test", "wrong")
    init.assert_not_called()
    assert not (tmp_path / "test").exists()


@pytest.mark.parametrize(
    "fault", ["other_disk", "memory", "held", "capture_lost", "fork_mismatch", "duplicate_disk"]
)
def test_abort_and_release_only_own_trial(host, fault):
    m, w, _ = host
    if fault == "other_disk":
        m.client.disk.list.return_value = ["foreign"]
    if fault == "memory":
        w.memory_in_use = 7 * bench.GIB
    if fault == "held":
        w.held = True
    if fault == "capture_lost":
        m.capture.side_effect = TimeoutError()
    if fault == "duplicate_disk":
        m.items["restore"] = m.items["launch"]
    start = dict(seq=0, nonce="", opening="", marker="0" * 64, sha256="1" * 64)
    m.read.side_effect = [start, start | dict(seq=1) if fault == "fork_mismatch" else start, start]
    drv = bench.PointDriver(lambda _: None)
    with pytest.raises((ReviewRequired, TimeoutError)):
        drv.prepare("test fixture")
    if fault in {"other_disk", "memory", "held"}:
        m.launch.assert_not_called()
    else:
        m.capture.assert_called_once()
    m.close.assert_called_once()


def test_adapter_messages_drive_independent_local_workers(host):
    """Feed a double the local helper outputs, keeping the native transport contract under test."""
    m, _, _ = host
    version = read_record(SAMPLE)[1]["version"]
    d = bench.PointDriver(lambda _: None)
    # No VM exists here. Only the substitute does real process and filesystem work.
    local = LocalDriver()
    local.trial = d.trial
    text = guest_text(line_runtime.repo_patch.base(), line_runtime._load_sources())
    try:
        prepared, cold = local._prepare(text)
        start = prepared | dict(branch="")
        fresh = cold | dict(branch="")
        initial = iter([start, start, start, start, fresh])
        selected = []
        responses = {}
        sent = []

        def read():
            if not sent:
                return next(initial)
            return responses[selected[-1]]

        def deliver(msg):
            assert msg["branch"] == selected[-1]
            assert len(bench.json.dumps(msg).encode()) <= 4096
            sent.append((msg["branch"], msg["number"], msg["op"]))
            responses.update(local._exchange({selected[-1]: msg}))

        def cold_boot():
            assert m.source == cold_text(start["sha256"])
            assert repr(line_runtime.repo_patch.base()) not in m.source
            return "cold"

        m.read.side_effect = read
        m.restart.side_effect = cold_boot
        m.select.side_effect = selected.append
        m.deliver.side_effect = deliver
        calls = []
        report = line_runtime.execute(version, lambda *x: calls.append(x), d)
        line_runtime.validate_report(version, report)
        assert calls == [("A", 1), ("B", 1), ("B", 2)]
        assert [n for n, _, op in sent if op == "check"] == ["A", "B", "cold"]
        assert [n for n, _, op in sent if op == "apply"] == ["A", "B", "B"]
        assert report["branches"] == version["report"]["branches"]
        m.hibernate.assert_called_once()
        m.wake.assert_called_once()
        m.close.assert_called_once()
        assert d.point_id == "point"
    finally:
        local.close()


def test_real_guest_reads_disk_again_before_evidence():
    options = line_runtime._load_sources()
    d = LocalDriver()
    try:
        d.prepare(guest_text(line_runtime.repo_patch.base(), options))
        d.apply({"A": (1, options["A1"]), "B": (1, options["B1"])})
        path = d._root / "A" / "index.js"
        assert sha(path.read_text()) == sha(options["A1"])
        assert (d._root / "cold" / "index.js").read_text() == line_runtime.repo_patch.base()
        d.apply({"B": (2, options["B2"])})
        report = d.finish()
        assert report["branches"][0]["sha256"] == sha(path.read_text())
        assert report["branches"][1]["sha256"] == sha(options["B2"])
        assert len({o["nonce"] for o in report["observations"] + report["branches"]}) == 6
    finally:
        d.close()
    assert d._root is None and not d._procs


@pytest.mark.parametrize("disk", [None, "changed", "line\r\n", "line\n"])
def test_cold_command_cannot_rebuild_the_disk(tmp_path, disk):
    directory = tmp_path / "cold"
    directory.mkdir()
    index = directory / "index.js"
    if disk is not None:
        index.write_bytes(disk.encode())
    (directory / "input.json").write_text('{"op":"stop"}')
    code = cold_text(sha("line\n"))
    p = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code, "test", "cold"],
        cwd=tmp_path,
        capture_output=True,
        timeout=5,
        env={"LC_ALL": "C"},
    )
    if disk == "line\n":
        assert p.returncode == 0
        assert json.loads((directory / "status.json").read_text())["source"] == disk
    else:
        assert p.returncode != 0 and b"cold baseline" in p.stderr
        assert not (directory / "status.json").exists()
    assert (index.read_bytes().decode() if index.exists() else None) == disk


def test_edited_branch_cannot_be_overwritten_by_first_proposal(tmp_path):
    worker = LocalDriver()
    worker._root = tmp_path
    try:
        worker._spawn(
            [sys.executable, "-I", "-S", "-c", guest_text("base", {"A1": "proposal"}), "test", "local"]
        )
        worker._wait_status("A", lambda s: s["seq"] == 0)
        path = tmp_path / "A" / "index.js"
        path.write_text("unrelated change")
        worker._post(
            path.parent,
            dict(op="apply", number=1, nonce="a" * 64, branch="A", source="proposal"),
        )
        assert worker._procs[0].wait(timeout=5) != 0
        assert path.read_text() == "unrelated change"
        assert worker._read_status("A")["seq"] == 0
    finally:
        worker.close()
