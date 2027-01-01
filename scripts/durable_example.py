"""Run two local workers and simulate a release review without sending anything."""

import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from durable import Engine, UnknownOutcome

TENANT = "studio"
SOURCE = {"version": "v7", "files": ["readme", "app"], "suites": [True, True]}
REVIEW = "decision/then/review"
ARCHIVE = "decision/then/archive"


def ref(path):
    return {"$ref": path}


def activity(name, **options):
    return {"kind": "activity", "name": name, **options}


# Join the independent manifest and test checks before accepting the QA signal.
TESTS = {
    "steps": {
        "scan": {
            "kind": "repeat",
            "times": len(SOURCE["suites"]),
            "input": {"suites": ref("input"), "passed": 0},
            "body": {"steps": {"count": activity("count")}, "output": ref("steps.count")},
        }
    },
    "output": ref("steps.scan.passed"),
}
RELEASE = {
    "steps": {
        "files": activity("manifest", input=ref("input.files"), attempts=2, backoff=0.05),
        "tests": {"kind": "child", "workflow": TESTS, "input": ref("input.suites")},
        "window": {"kind": "sleep", "seconds": 0.1, "after": ["files", "tests"]},
        "qa": {"kind": "signal", "name": "qa.version", "after": ["window"]},
        "decision": {
            "kind": "if",
            "after": ["qa"],
            "condition": {
                "$eq": [
                    [ref("steps.qa"), ref("steps.tests")],
                    [ref("input.version"), len(SOURCE["suites"])],
                ]
            },
            "input": {"version": ref("input.version"), "files": ref("steps.files")},
            "then": {
                "steps": {
                    "review": {"kind": "approval", "name": "owner"},
                    "archive": activity("archive", after=["review"]),
                },
                "output": ref("steps.archive"),
            },
            "else": {"steps": {}, "output": {"status": "changes requested"}},
        },
    },
    "output": ref("steps.decision"),
}


def manifest(ctx, files):
    names = ctx.checkpoint("sorted", files, lambda: sorted(files))
    if ctx.attempt == 1:
        raise TimeoutError("Simulated interruption after the checkpoint")
    return names


def count(ctx, iteration):
    state = iteration["value"]
    passed = state["suites"][iteration["index"]]
    return {**state, "passed": state["passed"] + int(passed)}


def run(dsn):
    engine = Engine(dsn, queue="release-example-" + uuid4().hex)
    engine.migrate()
    rid = engine.start(TENANT, "release-v7", RELEASE, SOURCE)
    engine.signal(TENANT, rid, "qa.version", "qa-7", "v7")  # Arrives before the wait.
    print(f"Run {rid} on {engine.queue}")

    # Read-only fixture for an independent receiver. No real archive is written.
    records = {f"{rid}/{ARCHIVE}": {"version": "v7", "files": ["app", "readme"]}}

    def archive(ctx, bundle):
        if records.get(ctx.key) != bundle:
            raise ValueError("Unexpected release request")
        raise UnknownOutcome("Simulated missing archive acknowledgement")

    stop = Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        packaging = {"manifest": manifest, "archive": archive}
        workers = [
            pool.submit(engine.serve, "packaging", packaging, stop, poll_seconds=0.03),
            pool.submit(engine.serve, "testing", {"count": count}, stop, poll_seconds=0.03),
        ]
        try:
            deadline = monotonic() + 20
            while monotonic() < deadline:
                state = engine.describe(TENANT, rid)
                if state["status"] != "running":
                    break
                if state["steps"].get(REVIEW, {}).get("status") == "waiting":
                    # A scripted decision for the example. Real apps authenticate the reviewer.
                    engine.approve(TENANT, rid, REVIEW, "review-7", "sample-owner", True)
                    print("Approved the reviewed bundle")
                sleep(0.03)
            else:
                raise TimeoutError("Example did not reach the simulated hold")
        finally:
            stop.set()
            for worker in workers:
                worker.result()

    if state["status"] != "held":
        raise RuntimeError(f"Unexpected workflow status {state['status']}")
    step = state["steps"][ARCHIVE]
    receipt = records.get(f"{rid}/{ARCHIVE}")
    if step["status"] != "held" or receipt is None or receipt != step["input"]:
        raise RuntimeError("Cannot confirm the simulated archive")
    engine.reconcile(TENANT, rid, ARCHIVE, "receipt-7", "sample-verifier", receipt)
    final = engine.describe(TENANT, rid)
    events = engine.history(TENANT, rid)
    if (
        final["status"] != "succeeded"
        or final["output"] != receipt
        or step["attempt"] != 1
        or not any(event["kind"] == "reused" for event in events)
    ):
        raise RuntimeError("Unexpected final state")
    print("Checkpoint reused. Simulated receipt reconciled after one archive attempt.")
    print("Succeeded", final["output"])


if __name__ == "__main__":
    dsn = os.environ.get("DURABLE_EXAMPLE_DSN")
    if dsn is None:
        from server.local import postgres

        with tempfile.TemporaryDirectory(prefix="durable-example-") as tmp, postgres(Path(tmp)) as url:
            run(url)
    elif dsn.strip():
        run(dsn)
    else:
        raise SystemExit("Unset DURABLE_EXAMPLE_DSN for a disposable database.")
