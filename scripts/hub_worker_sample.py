"""Passive Linux lab worker counters, sampled at 20 Hz on a dedicated host.

Read aggregate counters only. Use the minimum round-trip of five "clock"
exchanges to map monotonic timestamps to the controller clock, then send
"go". Send "stop" and repeat calibration to check for drift. An interrupted
run has no trailing calibration. Counters are cumulative, including guest
time in user time. Missing kernel metrics stay absent.
"""

import json
import os
import select
import sys
import time

PERIOD_NS = 50_000_000
LIMIT_NS = 420_000_000_000
CPU_FIELDS = (
    "user",
    "nice",
    "system",
    "idle",
    "iowait",
    "irq",
    "softirq",
    "steal",
    "guest",
    "guest_nice",
)


def read_file(path):
    with open(path, "r", encoding="ascii") as handle:
        return handle.read()


def counters(read):
    row = {}

    def lines(path):
        try:
            return [line.split() for line in read(path).splitlines()]
        except OSError:
            return []

    for parts in lines("/proc/stat"):
        if parts and parts[0] == "cpu":
            for name, value in zip(CPU_FIELDS, parts[1:]):
                row["cpu_" + name] = int(value)
            break
    for parts in lines("/proc/vmstat"):
        if len(parts) == 2 and parts[0] in ("pgfault", "pgmajfault"):
            row[parts[0]] = int(parts[1])
    for resource in ("cpu", "io", "memory"):
        for parts in lines("/proc/pressure/" + resource):
            if not parts or parts[0] not in ("some", "full"):
                continue
            for item in parts[1:]:
                key, _, value = item.partition("=")
                if key == "total":
                    row[f"psi_{resource}_{parts[0]}_total"] = int(value)
    return row


def emit(record):
    sys.stdout.write(json.dumps(record, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def sample_loop():
    next_ns = time.monotonic_ns()
    end_ns = next_ns + LIMIT_NS
    while True:
        now = time.monotonic_ns()
        if now >= end_ns:
            return
        timeout = max(0, min(next_ns, end_ns) - now) / 1_000_000_000
        if select.select([sys.stdin.buffer], [], [], timeout)[0]:
            line = sys.stdin.buffer.readline()
            return line.rstrip(b"\r\n") == b"stop"
        start = time.monotonic_ns()
        if start < next_ns or start >= end_ns:
            continue
        values = counters(read_file)
        span = time.monotonic_ns() - start
        emit({"mono_ns": start, "span_ns": span, **values})
        next_ns += PERIOD_NS
        now = time.monotonic_ns()
        if next_ns <= now:
            next_ns += ((now - next_ns) // PERIOD_NS + 1) * PERIOD_NS


def calibrate():
    for _ in range(5):
        if sys.stdin.buffer.readline().rstrip(b"\r\n") != b"clock":
            raise SystemExit("expected clock")
        emit({"mono_ns": time.monotonic_ns()})


def main():
    emit({"clock_ticks": os.sysconf("SC_CLK_TCK"), "cpus": os.cpu_count()})
    calibrate()
    if sys.stdin.buffer.readline().rstrip(b"\r\n") != b"go":
        raise SystemExit("expected go")
    if sample_loop():
        emit({"stopped": True})
        calibrate()


if __name__ == "__main__":
    main()
