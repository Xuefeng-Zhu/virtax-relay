"""Offline checks for worker-only Q02 diagnostics."""

import io

from scripts import hub_worker_sample as worker


def test_counter_scope_units_and_missing_metrics():
    data = {
        "/proc/stat": "cpu  20 1 2 3 4 5 6 7 8 9\ncpu0 1 2 3\nctxt 99\n",
        "/proc/vmstat": "pgfault 77\npgmajfault 4\nother 21\n",
        "/proc/pressure/cpu": "some avg10=0.00 total=32\n",
        "/proc/pressure/io": "some total=2\nfull total=0\n",
    }

    def read(path):
        if path == "/proc/pressure/memory":
            raise FileNotFoundError
        return data[path]

    assert worker.counters(read) == {
        **dict(zip(("cpu_" + k for k in worker.CPU_FIELDS), [20, *range(1, 10)])),
        "pgfault": 77,
        "pgmajfault": 4,
        "psi_cpu_some_total": 32,
        "psi_io_some_total": 2,
        "psi_io_full_total": 0,
    }


def test_handshake_drift_and_skipping_missed_samples(monkeypatch):
    class Input:
        buffer = io.BytesIO(b"clock\n" * 5 + b"go\nstop\n" + b"clock\n" * 5)

    log, delays = [], []
    now = 0

    def wait(read, write, err, timeout):
        nonlocal now
        delays.append(timeout)
        now += round(1e9 * timeout)
        return (read if len(delays) > 1 else [], [], [])

    def slow_sample(_):
        nonlocal now
        now += 125_000_000
        return {"pgfault": 34}

    monkeypatch.setattr(worker.sys, "stdin", Input())
    monkeypatch.setattr(worker, "emit", log.append)
    monkeypatch.setattr(worker.select, "select", wait)
    monkeypatch.setattr(worker.time, "monotonic_ns", lambda: now)
    monkeypatch.setattr(worker, "counters", slow_sample)
    worker.main()
    assert delays == [0, 0.025]
    assert log[1:6] == [{"mono_ns": 0}] * 5
    assert log[6] == {"mono_ns": 0, "span_ns": 125_000_000, "pgfault": 34}
    assert log[7] == {"stopped": True}
    assert log[8:] == [{"mono_ns": 150_000_000}] * 5
