"""Run the offline Relay compatibility gate. Never accept an existing database URL."""

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
BASE = "38bd93e5e093e8f52340e64aabb2e54b004593c8"
LEGACY = [
    "tests/test_launcher.py::test_relaunch_migrates_older_branches_and_preserves_existing_lock",
    "tests/test_cloud.py",
    "tests/test_workstreams.py",
    "tests/test_task_view.py",
    "tests/test_task_workflow.py",
    "tests/test_verify_workstream.py",
    "tests/test_durable_engine.py",
    "tests/test_durable_points.py",
]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).rstrip("\n")


def revision():
    return {
        "head": git("rev-parse", "HEAD"),
        "changes": git("status", "--short", "--untracked-files=all").splitlines(),
        "diff_stat": git("diff", "--stat", "HEAD").splitlines(),
    }


def read_report(path):
    results, snapshots = {}, {}
    for case in ElementTree.parse(path).iter("testcase"):
        key = f"{case.get('classname')}::{case.get('name')}"
        status = next((s for s in ("error", "failure", "skipped") if case.find(s) is not None), "passed")
        results[key] = status
        item = case.find("./properties/property[@name='snapshot']")
        if item is not None:
            snapshots[key] = json.loads(item.attrib["value"])
    return results, snapshots


def changes(before, after):
    return {
        key: [before.get(key), after.get(key)]
        for key in sorted(before.keys() | after.keys())
        if before.get(key) != after.get(key)
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", type=Path, metavar="PRIOR_JUNIT_XML")
    parser.add_argument("--quick", action="store_true", help="Run only the two ledger replays")
    args = parser.parse_args()
    previous, prior_snapshots = read_report(args.compare) if args.compare else ({}, {})
    root = ROOT / "output"
    root.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="hub-w1-c01-", dir=root))
    print(output, flush=True)
    report = output / "pytest.xml"
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-o",
        "junit_family=legacy",
        "-q",
        "-ra",
        "--tb=short",
        f"--junitxml={report}",
        "tests/test_hub_w1_c01.py",
        *([] if args.quick else LEGACY),
    ]
    summary = {
        "baseline_commit": BASE,
        "before": revision(),
        "python": platform.python_version(),
        "node": subprocess.check_output(["node", "--version"], text=True).strip(),
        "command": command,
    }
    env = dict(os.environ, PYTEST_ADDOPTS="", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    with (output / "pytest.log").open("w") as log:
        result = subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    tests, snapshots = read_report(report) if report.exists() else ({}, {})
    counts = dict(Counter(tests.values()))
    summary.update(
        after=revision(),
        pytest_exit_code=result.returncode,
        counts=counts,
        not_passed={k: v for k, v in tests.items() if v != "passed"},
        snapshots=snapshots,
    )
    if args.compare:
        summary.update(
            compared_to=str(args.compare),
            test_changes=changes(previous, tests),
            snapshot_changes=changes(prior_snapshots, snapshots),
        )
    summary["passed"] = (
        result.returncode == 0
        and counts.get("passed") == len(tests)
        and previous.keys() <= tests.keys()
        and len(snapshots) == 2
        and len({json.dumps(s, sort_keys=True) for s in snapshots.values()}) == 1
        and all(snapshots.get(k) == v for k, v in prior_snapshots.items())
    )
    (output / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(counts, "PASS" if summary["passed"] else "FAIL", flush=True)
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
