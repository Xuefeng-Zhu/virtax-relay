"""Verify recorded trials offline and measure a fresh disk-only Python restart control."""

import argparse
import fcntl
import hashlib
import json
import math
import platform
import resource
import signal
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts import restart, verify_native, verify_resident  # noqa: E402
from server import workload  # noqa: E402

MAX_SAMPLES = 10
MAX_SECONDS = 60
MAX_OUTPUT = 65_536
MAX_INPUT = 1_048_576


def require(ok, message):
    if not ok:
        raise ValueError(message)


@contextmanager
def admission(seconds):
    """Single CLI runner per checkout. The lock disappears on descriptor close."""
    require(1 <= seconds <= MAX_SECONDS, "Invalid wall limit")
    with Path(__file__).open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Benchmark already running in this checkout") from None

        def timeout(*_):
            raise TimeoutError("Benchmark wall limit reached")

        previous = signal.signal(signal.SIGALRM, timeout)
        try:
            signal.alarm(seconds)
            yield
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)


def timings(values):
    require(all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in values), "Elapsed time")
    return dict(count=len(values), samples_ms=values, median_ms=round(median(values), 3))


def native(trial, run, after, host):
    verify_native.verify(trial, run, after)
    artifacts = {}
    for branch in run["branches"]:
        state = branch["state"]
        strategy = state["strategy"]
        require(workload.same_state(workload.execute(strategy, state), state), "Duration fixture drift")
        artifacts[strategy] = dict(
            bytes=len(state["source"].encode()),
            sha256=state["sha256"],
            passed=state["passed"],
            total=state["total"],
        )
    times = {}
    for kind in ("start", "checkpoint", "fork", "restore"):
        steps = [s for s in trial["steps"] if s["kind"] == kind]
        for step in steps:
            elapsed = datetime.fromisoformat(step["finished_at"]) - datetime.fromisoformat(
                step["created_at"]
            )
            require(abs(step["elapsed_ms"] - elapsed.total_seconds() * 1000) < 0.006, "Ledger timing")
        times[kind] = dict(
            timings([s["elapsed_ms"] for s in steps]),
            operation_ids=[s["operation_id"] for s in steps],
            client_observed_ms=[s["observed_ms"] for s in steps],
        )
    resources = trial["resources"]
    points = {cp["id"]: cp["state"] for cp in run["checkpoints"]}
    continuity = [
        dict(
            operation_id=op["id"],
            kind=op["kind"],
            checkpoint_id=op["params"]["checkpoint_id"],
            progress=op["result"]["state"]["progress"],
            sha256=op["result"]["state"]["sha256"],
            exact_state=workload.same_state(
                op["result"]["state"], points[op["params"]["checkpoint_id"]]
            ),
        )
        for op in run["operations"]
        if op["kind"] in ("fork", "restore")
    ]
    require(all(row["exact_state"] for row in continuity), "FromPoint state mismatch")
    return dict(
        workload="duration.py",
        run_id=trial["run_id"],
        started=trial["started_at"],
        host=host["instance_type"],
        cpu=host["cpu"],
        root_volume_gib=host["root_volume"]["Size"],
        image=trial["steps"][0]["image"],
        architecture=trial["steps"][0]["architecture"],
        scope="One recorded run. Operation creation through controller completion includes queue and guest checks.",
        operations=times,
        artifacts=artifacts,
        from_point_comparisons=continuity,
        resources=dict(
            machines=sum(r["kind"] == "machine" for r in resources),
            points=sum(r["kind"] == "point" for r in resources),
            boot_disks=len({r["disk_id"] for r in resources if r["disk_id"]}),
            destroyed=sum(r["destroyed"] for r in resources),
            snapshot_bytes=None,
            transfer_bytes=None,
        ),
    )


def resident(record):
    verified = verify_resident.verify(record)
    require(verified["live"], "Live resident trial required")
    events = record["events"]
    requests = {e["request_id"]: e["ms"] for e in events if e["kind"] == "model_request"}
    calls = [e for e in events if e["kind"] == "model_result"]
    complete = next(e for e in events if e.get("label") == "complete")
    return dict(
        verified,
        workload="fee.py",
        started=record["started"],
        completion_ms=complete["ms"],
        elapsed_including_cleanup_ms=events[-1]["ms"],
        source_bytes=len(record["artifact"]["source"].encode()),
        model_request_to_result=timings([round(e["ms"] - requests[e["request_id"]], 3) for e in calls]),
        tokens=None,
        scope="Recorded coding trial with model requests and a separate cold control.",
    )


def local(count, artifacts):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter()
    samples = []
    for _ in range(count):
        sample = restart.sample()
        require(all(sample["checks"].values()), "Restart continuity control failed")
        steps = sample["steps"]
        for step, strategy in (("cold_start", "baseline"), ("patch", "quick"), ("restart", "quick")):
            observed = steps[step]
            require(
                observed["strategy"] == strategy and observed["sha256"] == artifacts[strategy]["sha256"],
                "Restart artifact mismatch",
            )
        samples.append(sample)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(
        workload="duration.py",
        workload_sha256=hashlib.sha256(restart.WORKLOAD.read_bytes()).hexdigest(),
        system=platform.system(),
        architecture=platform.machine(),
        python=platform.python_version(),
        scope="Python subprocess start through first status reply. Same file survives. Marker and progress reset.",
        elapsed_ms=round((time.perf_counter() - start) * 1000, 3),
        child_user_cpu_ms=round((after.ru_utime - before.ru_utime) * 1000, 3),
        child_system_cpu_ms=round((after.ru_stime - before.ru_stime) * 1000, 3),
        operations={
            name: timings([sample["steps"][name]["elapsed_ms"] for sample in samples])
            for name in ("cold_start", "restart", "regenerate")
        },
        samples=samples,
    )


def report(count, seconds):
    require(1 <= count <= MAX_SAMPLES, "Invalid sample count")
    sources = {}

    def read(name):
        with (ROOT / "results" / name).open("rb") as stream:
            raw = stream.read(MAX_INPUT + 1)
        require(len(raw) <= MAX_INPUT, "Oversized archive")
        sources[name] = dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        return json.loads(raw, object_pairs_hook=verify_resident.unique)

    started = datetime.now(UTC).isoformat()
    trial = native(*(read("aws/" + name) for name in (*verify_native.FILES, "ec2.json")))
    agent = resident(read("resident/trial.json"))
    return dict(
        started_utc=started,
        admission=dict(
            concurrent_per_checkout=1,
            max_samples=MAX_SAMPLES,
            wall_seconds=seconds,
            max_output_bytes=MAX_OUTPUT,
        ),
        recorded_sources=sources,
        recorded_virtax=trial,
        recorded_resident=agent,
        measured_python=local(count, trial["artifacts"]),
        limitations=[
            "The single fresh VM start uses image-based boot. Cache state was not controlled.",
            "Fork and restore require a previously captured Point. Capture time is reported separately.",
            "VM and local Python clocks cover different operations on different hosts. No cross-host speedup.",
            "The fee trial is separate. Token usage, savings, snapshot bytes and transfer bytes were not observed.",
            "Archive checks establish internal consistency only. No cloud or model call is made by this command.",
        ],
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, choices=range(1, MAX_SAMPLES + 1), default=5)
    parser.add_argument("--seconds", type=int, default=30, help="Wall limit in seconds (1–60)")
    parser.add_argument("--output", type=Path, help="Create a new JSON file. Defaults to stdout.")
    args = parser.parse_args(argv)
    try:
        with admission(args.seconds):
            if args.output and args.output.exists():
                raise FileExistsError
            data = (
                json.dumps(report(args.samples, args.seconds), allow_nan=False, indent=2).encode()
                + b"\n"
            )
            require(len(data) <= MAX_OUTPUT, "Report exceeds output limit")
            if args.output:
                with args.output.open("xb") as output:
                    output.write(data)
            else:
                sys.stdout.buffer.write(data)
    except FileExistsError:
        print("Refusing to replace an existing file.", file=sys.stderr)
        return 1
    except (RuntimeError, TimeoutError) as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:
        print(
            f"Benchmark failed ({type(error).__name__}). Check evidence and local runtime.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
