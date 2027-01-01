"""Synthetic clock, HTTP and allocation events. No cloud calls."""

import json
from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts import hub_performance as q02
from scripts import hub_virtax_peer_http as peer
from scripts import hub_virtax_rolling as rolling
from server.provider import ReviewRequired


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(ns=0)
    monkeypatch.setattr(
        rolling,
        "time",
        SimpleNamespace(monotonic_ns=lambda: clock.ns, time_ns=lambda: 100_000_000_000 + clock.ns),
    )

    def wait(start, target):
        clock.ns = max(start + target * 1_000_000, clock.ns)

    monkeypatch.setattr(rolling, "wait_until", wait)
    return clock


TRIAL = SimpleNamespace(
    layout={"subjects": ["observer", "source", "dev"]}, client=None, intent=lambda name: name
)


def test_real_first_attempts_no_rounding_timeout_or_exception_payload(clock, monkeypatch):
    values = iter([2_999_999_999, 3_000_000_000, None])

    def web(t):
        delta = next(values)
        if delta is None:
            raise OSError("private detail")
        clock.ns += delta
        return {"orders": rolling.INCIDENT, "ticks": 2}

    monkeypatch.setattr(rolling, "web", web)
    clock.ns = 1_900_000
    rows = [rolling.request(TRIAL, 0, i, 200 * i, rolling.INCIDENT) for i in range(3)]
    assert rows[0]["elapsed_us"] == 2_999_999
    assert rows[0]["lag_ms"] == 1
    assert [row["timeout"] for row in rows] == [False, True, True]
    assert rows[2]["error"] == "OSError" and "private" not in json.dumps(rows)
    first, _ = q02.requests(rows, 10_000, rolling.TIMEOUT)
    stats = q02.latency(first, rolling.TIMEOUT)
    assert (stats["first"], stats["timeouts"], stats["no_reply"]) == (3, 2, 1)


def test_schedule_diagnostics_and_full_grid(clock, monkeypatch, tmp_path):
    checks = iter([(0, 12_500_000_001), (10_000, 10), (0, 10), (0, 10)])

    def pool(c):
        duration, used = next(checks)
        clock.ns += duration * 1_000_000
        return {"hosts": {"worker-0": {"used": used, "limit": 20 << 30}}}

    def capture(t, a, start, row):
        ms = clock.ns // 1_000_000
        row.update(
            status="ready",
            point_id=str(row["slot"]),
            start_ms=ms,
            capture_from_ms=ms,
            capture_to_ms=ms,
            ready_ms=ms + 1,
            storage_ok=True,
            source="source",
            disks=rolling.SPEC["disks"],
        )
        clock.ns += 30_000_000_000

    retired = []
    monkeypatch.setattr(rolling, "pool", pool)
    monkeypatch.setattr(rolling, "sample_point", capture)
    adapter = SimpleNamespace(retire=lambda op, point: retired.append(point))
    run = rolling.plan(TRIAL, "incident", "rolling", 60, 5, 0, {"used": 0}, degraded=True)
    slots = tmp_path / "slots.json"
    assert rolling.schedule(TRIAL, adapter, 0, run, slots) == ["2"]
    assert retired == ["5"]
    assert run["load"] == "degraded" and run["Q02"] == "unverified"
    rows = json.loads(slots.read_text())
    assert [r.get("reason") for r in rows] == [
        "capacity",
        "pool_delay",
        None,
        "backlog",
        "backlog",
        None,
    ]
    assert rows[0]["used_bytes"] > rows[0]["max_used_bytes"]
    coverage, _ = q02.captures(run, rolling.SPEC, [])
    assert coverage["planned"] == 6 and coverage["missing_slots"] == [0, 1, 3, 4]


def test_ambiguous_capture_preserves_all_slots_without_retry(clock, monkeypatch, tmp_path):
    def lost(t, a, start, row):
        row["capture_from_ms"] = 1
        raise TimeoutError("private detail")

    monkeypatch.setattr(
        rolling, "pool", lambda c: {"hosts": {"worker-0": {"used": 1, "limit": 20 << 30}}}
    )
    monkeypatch.setattr(rolling, "sample_point", lost)
    run = rolling.plan(TRIAL, "rolling", "rolling", 30, 1, 0, {"used": 0})
    path = tmp_path / "slots.json"
    with pytest.raises(TimeoutError):
        rolling.schedule(TRIAL, None, 0, run, path)
    rows = json.loads(path.read_text())
    assert [r["reason"] for r in rows] == ["capture_error", "aborted", "aborted"]
    assert rows[0]["status"] == "failed" and rows[0]["capture_from_ms"] == 1
    assert "private" not in path.read_text()


def test_partial_run_consumed_by_q02_without_synthetic_witness(clock):
    run = rolling.plan(TRIAL, "base", "baseline", 10, 1, 0, {"used": 1})
    assert not run["snapshots"] and not run["observation"]
    run["storage_end_bytes"] = 1
    run["requests"] = [
        dict(id=str(i), route=rolling.ROUTE, attempt=1, sent_ms=i * 1000, reply_ms=i * 1000 + 1)
        for i in range(10)
    ]
    rolling.validate_reads(run)
    report = q02.analyze(dict(trial_id="local", revision="a" * 40, spec=run["spec"], runs=[run]))
    assert report["verdict"] == "unverified"
    assert report["runs"][0]["requests"]["first"] == 10
    assert report["runs"][0]["points"]["planned"] == 0
    run["requests"][0].update(dataset_ok=False)
    with pytest.raises(ReviewRequired, match="Dataset changed"):
        rolling.validate_reads(run)
    run["requests"].pop()
    with pytest.raises(ReviewRequired, match="Incomplete request plan"):
        rolling.validate_reads(run)


def test_incident_files_include_skips_and_real_request_rows(clock, monkeypatch, tmp_path):
    # Freeze every read at trial start. The schedule alone drives no real time.
    monkeypatch.setattr(rolling, "wait_until", lambda start, target: setattr(clock, "ns", start))
    monkeypatch.setattr(rolling, "web", lambda t: dict(ticks=42, orders=rolling.INCIDENT))
    monkeypatch.setattr(
        rolling,
        "pool",
        lambda c: {"used": 1, "hosts": {"worker-0": {"used": 13_000_000_000, "limit": 20 << 30}}},
    )
    runs = rolling.incident(TRIAL, tmp_path)
    for mode, sample in runs.items():
        assert sample == json.loads((tmp_path / f"{mode}.json").read_text())
        raw = (tmp_path / f"{mode}-http.jsonl").read_text().splitlines()
        assert [json.loads(line) for line in raw] == sample["requests"]
        assert sample["stats"]["first"] == sample["planned_requests"] == len(raw) == 300
    assert runs["baseline"]["metrics"]["planned"] == 0
    assert runs["rolling"]["metrics"]["missing_slots"] == list(range(6))
    assert [s["reason"] for s in runs["rolling"]["snapshots"]] == ["capacity"] * 6


SOURCE, PEER = "10.116.4.2", "10.116.4.3"


@pytest.mark.parametrize("case", ["ok", "changed", "timeout", "redirect"])
def test_direct_http_phases_and_no_replay(monkeypatch, case):
    sock = MagicMock()
    sock.__enter__.return_value = sock
    monkeypatch.setattr(
        peer, "socket", SimpleNamespace(socket=lambda *_: sock, AF_INET=2, SOCK_STREAM=1)
    )
    status = b"302 Found" if case == "redirect" else b"200 OK"
    data = dict(orders=[] if case == "changed" else rolling.HEALTHY, version=42, ticks=3)
    sock.recv.side_effect = (
        TimeoutError("sensitive")
        if case == "timeout"
        else [b"HTTP/1.0 " + status + b"\r\n\r\n", json.dumps(data).encode(), b""]
    )
    row = peer.request(SOURCE, PEER, rolling.HEALTHY, peer.time.monotonic_ns(), 0, 0)
    sock.bind.assert_called_once_with((PEER, 0))
    sock.connect.assert_called_once_with((SOURCE, 8080))
    sock.sendall.assert_called_once_with(
        b"GET /orders HTTP/1.0\r\nHost: web\r\nConnection: close\r\n\r\n"
    )
    assert row["attempt"] == 1 and row["dataset_ok"] == (case == "ok")
    assert "sensitive" not in json.dumps(row)
    if case == "timeout":
        assert row["error"] == "TimeoutError" and row["stage"] == "first_byte" and row["timeout"]
    else:
        assert row["reply_us"] >= row["sent_us"] and not row["timeout"]
        assert all(row[name + "_us"] >= 0 for name in ("connect", "send", "first_byte", "receive"))
        assert row["status"] == (302 if case == "redirect" else 200)


@pytest.mark.parametrize("source,other", [("127.0.0.1", PEER), ("host", PEER), (SOURCE, "10.116.4.4")])
def test_rejects_foreign_destination(source, other):
    with pytest.raises(ValueError):
        peer.check_pair(source, other)


def test_peer_cli_follows_the_same_grid_with_independent_clocks(monkeypatch, capsys):
    now = SimpleNamespace(ns=0)
    clock = SimpleNamespace(
        monotonic_ns=lambda: now.ns, sleep=lambda s: setattr(now, "ns", now.ns + round(s * 1e9))
    )
    commands = iter(["clock", "1000000000", "clock"])
    monkeypatch.setattr(peer, "time", clock)
    monkeypatch.setattr(peer, "input", lambda: next(commands), raising=False)

    def observe(source, bound, expected, start, i, scheduled):
        assert (source, bound, expected, start) == (SOURCE, PEER, rolling.INCIDENT, 1_000_000_000)
        return [i, scheduled]

    monkeypatch.setattr(peer, "request", observe)
    peer.main(SOURCE, PEER, "10", "3", "degraded")
    output = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert output[0] == 0 and output[-1] == 10_666_000_000
    assert output[1:-1] == [[i, i * 1000 // 3] for i in range(30)]


@pytest.mark.parametrize("case", ["ok", "lost", "rebound"])
def test_peer_diagnostic_uses_bound_exec_and_separate_schedule(monkeypatch, tmp_path, case):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lan.json").write_text(json.dumps(dict(source=SOURCE, peer=PEER)))
    monkeypatch.setattr(rolling, "read", lambda role: "trial-peer")
    clock = SimpleNamespace(host=0, peer=9_000_000_000)
    monkeypatch.setattr(
        rolling,
        "time",
        SimpleNamespace(time=lambda: 0, time_ns=lambda: 0, monotonic_ns=lambda: clock.host),
    )
    monkeypatch.setattr(rolling, "wait_until", lambda *_: None)
    monkeypatch.setattr(rolling, "web", lambda _: dict(orders=rolling.HEALTHY, ticks=10))
    command = MagicMock()
    messages = []
    command.__iter__.return_value = iter(messages)

    def send(chunk):
        if chunk.bytes == b"clock\n":
            clock.host += 2_000_000
            raw = f"{clock.host + clock.peer - 1_000_000}\n".encode()
        else:
            assert int(chunk.bytes) == clock.host + clock.peer + 1_000_000_000
            raw = b""
            for i in range(1 if case == "lost" else 10):
                row = dict(
                    id=f"r{i}",
                    route=rolling.ROUTE,
                    attempt=1,
                    scheduled_ms=i * 1000,
                    sent_us=i * 1_000_000 + 500,
                    dataset_ok=True,
                    timeout=False,
                    connect_us=100 + i,
                    elapsed_us=200 + i,
                )
                raw += json.dumps(row).encode() + b"\n"
        messages.extend(rolling.virtax.Output(bytes=part) for part in (raw[:2], raw[2:]))
        if case == "lost" and chunk.bytes != b"clock\n":
            messages.append(rolling.virtax.Exited(code=1))

    command.send.side_effect = send
    command.end.side_effect = lambda: messages.append(rolling.virtax.Exited(code=0))
    execute = MagicMock(return_value=nullcontext(command))

    class Trial:
        docker, source_id, layout = True, "source-vm", TRIAL.layout
        client = SimpleNamespace(inside=SimpleNamespace(exec=execute))
        intent = staticmethod(TRIAL.intent)

        def __call__(self, intent, action):
            assert (intent, action) == ("peer-http", "inspect")
            if case == "rebound":
                (tmp_path / "lan.json").write_text("{}")
            return SimpleNamespace(source_id=self.source_id, valid_until=60)

    if case == "rebound":
        with ExitStack() as stack, pytest.raises(ReviewRequired):
            rolling._peer(Trial(), stack, 10, 1, "normal")
        execute.assert_not_called()
        return
    with rolling.measurement(
        Trial(), tmp_path, "trial", "baseline", 10, 1, {"used": 1}, peer_http=True
    ) as (_, sample):
        pass
    ident, argv = execute.call_args.args
    assert ident == "trial-peer" and argv[-5:] == [SOURCE, PEER, "10", "1", "normal"]
    assert sample["Q02"] == "excluded" and sample["mode"] == "diagnostic-baseline"
    meta = sample["diagnostic"]
    assert meta["aggregate_gets_per_second"] == 2 and not meta["physical_attribution"]
    assert meta["complete"] == (case == "ok")
    assert meta["clock_before"] == dict(offset_ns=clock.peer, rtt_ns=2_000_000)
    assert meta["timeouts"] == 0
    assert meta["observed_stages"]["connect_us"] == dict(
        count=meta["observed"], p99=99 + meta["observed"]
    )
    assert meta["observed_stages"]["receive_us"] == dict(count=0, p99=None)
    assert meta["observed"] == (1 if case == "lost" else 10)
    assert len((tmp_path / meta["file"]).read_text().splitlines()) == meta["observed"]
    assert len(sample["requests"]) == 10 and all("sent_us" not in row for row in sample["requests"])
    assert "estimated_first_skew_us" in meta and meta["clock_and_rounding_uncertainty_us"] == 2000
    assert meta["estimated_first_skew_us"] == 500 - meta["tunnel_first_ms"] * 1000
    if case == "ok":
        assert meta["estimated_offset_change_ns"] == 0
    report = q02.analyze(dict(trial_id="local", revision="a" * 40, spec=sample["spec"], runs=[sample]))
    assert report["verdict"] == "unverified" and report["runs"] == []
