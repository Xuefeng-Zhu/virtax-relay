"""Measure the disk-only restart control with a real resident subprocess."""

import argparse
import datetime
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WORKLOAD = Path(__file__).resolve().parents[1] / "server" / "workload.py"


def sample() -> dict:
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        script = Path(directory) / "workload.py"
        shutil.copyfile(WORKLOAD, script)
        artifact = script.parent / ".relay" / "duration.py"
        command = [sys.executable, "-I", "-B", str(script)]
        observations = {}

        def observe(step, request, started):
            raw = subprocess.check_output([*command, request], timeout=10)
            elapsed = time.perf_counter_ns() - started
            state = json.loads(raw)
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            if digest != state["sha256"]:
                raise RuntimeError(f"{step}: disk and reported hashes disagree")
            observations[step] = {
                "elapsed_ms": round(elapsed / 1_000_000, 3),
                "sha256": digest,
                "marker": state["marker"],
                "progress": state["progress"],
                "strategy": state["strategy"],
            }
            return state

        started = time.perf_counter_ns()
        with subprocess.Popen([*command, "serve"]) as first:
            try:
                initial = observe("cold_start", "status", started)
                patched = observe("patch", "quick", time.perf_counter_ns())
                live = observe("same_process", "status", time.perf_counter_ns())
            finally:
                first.terminate()

        started = time.perf_counter_ns()
        with subprocess.Popen([*command, "serve"]) as second:
            try:
                reboot = observe("restart", "status", started)
                observe("reset", "baseline", time.perf_counter_ns())
                regenerated = observe("regenerate", "quick", time.perf_counter_ns())
            finally:
                second.terminate()

        checks = {
            "same_process_preserved": initial["marker"] == patched["marker"] and patched == live,
            "disk_preserved": patched["sha256"] == reboot["sha256"] == regenerated["sha256"],
            "marker_changed": reboot["marker"] != patched["marker"],
            "progress_reset": patched["progress"] == 2 and reboot["progress"] == 1,
        }
        return {"checks": checks, "steps": observations}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    args = parser.parse_args(argv)
    if args.samples < 1:
        parser.error("at least one sample is required")
    report = {
        "kind": "local_process_restart",
        "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "system": platform.system(),
        "release": platform.release(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "samples": [],
    }
    try:
        report["workload_sha256"] = hashlib.sha256(WORKLOAD.read_bytes()).hexdigest()
        for number in range(1, args.samples + 1):
            try:
                result = sample()
            except (Exception, KeyboardInterrupt) as error:
                # Subprocess diagnostics may contain private file names or arguments.
                result = {"error": type(error).__name__}
            report["samples"].append(result)
            if "error" in result or not all(result["checks"].values()):
                report["failure"] = f"Sample {number} failed"
                break
    except (Exception, KeyboardInterrupt) as error:
        report["failure"] = type(error).__name__
    finally:
        print(json.dumps(report, indent=2))
    return int("failure" in report)


if __name__ == "__main__":
    sys.exit(main())
