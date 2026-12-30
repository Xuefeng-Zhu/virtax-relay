"""Measure four fixture jobs through the real local jobs API at one and two slots."""

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import receiver  # noqa: E402
from server.app import application  # noqa: E402
from server.db import DB  # noqa: E402
from server.local import postgres  # noqa: E402

POLL_MS = 25
INPUTS = [
    dict(title=f"{title} {i}", task=task, model="fixture", budget=2, deadline_seconds=300)
    for i in (1, 2)
    for task, title in (("duration", "Duration parser"), ("fee", "Parking fee"))
]


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def pick(record, *keys):
    return {key: record[key] for key in keys}


def review(detail):
    """Retain the tested candidate, branch identities and operation history once."""
    run = detail["run"]
    branches = []
    for branch in run["branches"]:
        state = branch["state"]
        branches.append(
            dict(
                **pick(branch, "name", "id", "generation", "machine_id", "checkpoint_id"),
                state=state
                if branch["name"] == "candidate-b"
                else pick(state, "marker", "progress", "sha256", "passed", "total"),
            )
        )
    checkpoints = [
        dict(
            **pick(cp, "id", "branch_id", "generation", "point_id", "simulated"),
            sha256=cp["state"]["sha256"],
        )
        for cp in run["checkpoints"]
    ]
    operations = [
        pick(op, "id", "run_id", "kind", "status", "attempts", "params") for op in run["operations"]
    ]
    return dict(
        job=detail["job"],
        events=detail["events"],
        branches=branches,
        checkpoints=checkpoints,
        operations=operations,
        **pick(run, "id", "task", "provider", "budget", "receipts", "reservations", "resources"),
    )


def exercise(client):
    def post(path, body):
        response = client.post(path, json=body, headers={"Idempotency-Key": uuid4().hex})
        require(response.status_code in (200, 201, 202), f"{path} returned {response.status_code}")
        return response.json()["id"]

    def get(path):
        response = client.get(path)
        require(response.status_code == 200, f"{path} returned {response.status_code}")
        return response.json()

    listing = get("/api/jobs")
    require(
        listing["jobs"] == [] and listing["tenant"] == "local" and listing["role"] == "operator",
        "Expected an empty private fleet",
    )
    requests = []
    samples = []
    jobs = []

    def elapsed():
        return round((time.monotonic_ns() - start) / 1e6, 3)

    def wait_for(target):
        until = time.monotonic() + 150
        while True:
            state = get("/api/jobs")
            measured = elapsed()
            jobs = {j["id"]: pick(j, "status", "stage", "slot", "queue_position") for j in state["jobs"]}
            require(set(jobs) == {r["id"] for r in requests}, "Job list changed")
            statuses = {job["status"] for job in jobs.values()}
            require(
                not statuses & {"blocked", "expired", "published", "completed"},
                f"Unexpected job status while waiting for {target}: {sorted(statuses)}",
            )
            if target == "review":
                row = dict(capacity=state["capacity"], jobs=jobs)
                if (
                    not samples
                    or samples[-1]["jobs"] != jobs
                    or samples[-1]["capacity"] != row["capacity"]
                ):
                    samples.append(dict(ms=measured, **row))
            if statuses == {target}:
                return measured, state["capacity"]
            require(time.monotonic() < until, f"Timed out waiting for {target}")
            time.sleep(POLL_MS / 1000)

    started = datetime.now(UTC).isoformat()
    start = time.monotonic_ns()
    try:
        for manifest in INPUTS:
            sent = elapsed()
            rid = post("/api/jobs", manifest)
            requests.append(dict(id=rid, input=manifest, sent_ms=sent, ack_ms=elapsed()))
        review_ms, _ = wait_for("review")
        jobs = [review(get("/api/jobs/" + r["id"])) for r in requests]
    finally:
        # Cancel only jobs acknowledged to this empty, isolated operator tenant.
        for submitted in requests:
            path = "/api/jobs/" + submitted["id"] + "/actions"
            require(
                post(path, {"action": "cancel"}) == submitted["id"],
                "Cancel acknowledged for a different job",
            )
    cancelled_ms, final_capacity = wait_for("cancelled")
    for job in jobs:
        final = get("/api/jobs/" + job["id"])
        require(final["events"][: len(job["events"])] == job["events"], "Review history changed")
        job["cleanup"] = dict(
            job=final["job"],
            events=final["events"][len(job["events"]) :],
            **pick(final["run"], "id", "resources", "budget", "receipts", "reservations"),
        )
    return dict(
        started=started,
        initial_capacity=listing["capacity"],
        requests=requests,
        samples=samples,
        review_ms=review_ms,
        jobs=jobs,
        cancelled_ms=cancelled_ms,
        final_capacity=final_capacity,
    )


def batch(slots):
    with tempfile.TemporaryDirectory(prefix="relay-fleet-", dir="/tmp") as directory:
        root = Path(directory)
        ci = root / "ci"
        with postgres(root / "pg") as url, receiver.running(ci, url):
            with patch.dict(os.environ):
                os.environ.pop("RELAY_OPERATORS_FILE", None)
                app = application(
                    url,
                    provider="emulator",
                    fleet=True,
                    ci_folder=ci,
                    background=True,
                    fleet_slots=slots,
                    fleet_tenant_slots=2,
                )
            with TestClient(app) as client:
                result = exercise(client)
            result["receiver_acceptances"] = len(receiver.audit(ci))
            with DB(url).connect() as db:
                result["remaining_emulator_objects"] = db.execute(
                    "SELECT count(*) AS count FROM fake_objects"
                ).fetchone()["count"]
    return dict(slots=slots, temporary_stores_removed=not root.exists(), **result)


def run():
    return dict(
        version=1, provider="emulator", model="fixture", poll_ms=POLL_MS, batches=[batch(1), batch(2)]
    )


if __name__ == "__main__":
    from scripts.verify_fleet import verify

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    output = parser.parse_args().output
    if output and output.exists():
        parser.error("Choose a new output file")
    report = run()
    summary = verify(report)
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
            f.write("\n")
    print(json.dumps(summary, indent=2))
