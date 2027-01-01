"""Compare three local Intermission policies through Fleet, using its real background worker."""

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

POLL_MS = 40
TASK = dict(
    title="Verify duration parser", task="duration", model="fixture", budget=1, deadline_seconds=300
)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def pick(row, *fields):
    return {k: row[k] for k in fields}


def compact(detail):
    """Keep the actual patch, tests and wake state. Don't repeat the source on each inspect."""
    run = detail["run"]
    for op in run["operations"]:
        if op["kind"] == "inspect":
            state = op["result"]["state"]
            op["result"]["state"] = pick(state, "marker", "progress", "sha256", "passed", "total")
    return dict(job=detail["job"], run=run)


def exercise(client, db, mode):
    requests, snapshots, ids = [], {}, {}
    started = datetime.now(UTC).isoformat()
    start = time.monotonic_ns()

    def ms():
        return round((time.monotonic_ns() - start) / 1e6, 3)

    def get(suffix=""):
        response = client.get("/api/jobs" + suffix)
        require(response.status_code == 200, f"GET {suffix} returned {response.status_code}")
        return response.json()

    def post(role, action=None):
        path = "/api/jobs" + (f"/{ids[role]}/actions" if action else "")
        body = (
            dict(action=action)
            if action
            else dict(TASK, priority="urgent" if role == "urgent" else "batch")
        )
        key = uuid4().hex
        at = ms()
        response = client.post(path, json=body, headers={"Idempotency-Key": key})
        require(response.status_code == 202, f"POST {path} returned {response.status_code}")
        rid = response.json()["id"]
        require(ids.setdefault(role, rid) == rid, "Run identity changed")
        requests.append(
            dict(
                role=role, id=rid, key=key, body=body, http=response.status_code, sent_ms=at, ack_ms=ms()
            )
        )

    def observe(label, ready):
        while True:
            require(ms() < 80_000, f"{mode} timed out at {label}")
            listing = get()
            row = {j["id"]: j for j in listing["jobs"]}
            require(set(row) == set(ids.values()), "Unexpected job in private trial")
            jobs = {k: row[v] for k, v in ids.items()}
            require(
                all(j["status"] not in ("expired", "blocked") for j in jobs.values()),
                f"Unexpected terminal state at {label}",
            )
            if ready(jobs):
                snapshots[label] = dict(
                    ms=ms(),
                    capacity=listing["capacity"],
                    jobs={k: pick(v, "id", "status", "intermission") for k, v in jobs.items()},
                )
                return
            time.sleep(POLL_MS / 1000)

    def boundary(label):
        # Same run API view and separate emulator object observation, while the
        # real worker runs. Capture only on a settled interval between batches.
        detail = get("/" + ids["batch"])
        run = detail["run"]
        objects = db.execute(
            "SELECT data FROM fake_objects WHERE data->>'run_id'=%s", (ids["batch"],)
        ).fetchall()
        snapshots[label]["batch"] = dict(
            **pick(run, "id", "policy", "budget", "receipts", "reservations"),
            branch=pick(
                run["branches"][0], "id", "generation", "machine_id", "phase", "worker_id", "state"
            ),
            provider_objects=[r["data"] for r in objects],
        )

    empty = get()
    require(
        empty["jobs"] == [] and empty["tenant"] == "local" and empty["role"] == "operator",
        "Expected a fresh local fleet",
    )
    post("batch")
    observe("full", lambda jobs: jobs["batch"]["intermission"]["completed"] >= 3)
    boundary("full")
    post("batch", "revoke")
    post("urgent")
    if mode == "kill_restart":
        post("batch", "cancel")
        observe(
            "admitted",
            lambda jobs: (
                jobs["urgent"]["status"] == "running"
                and jobs["urgent"]["intermission"]["phase"] == "allocated"
            ),
        )
        post("replacement")
        # A new run has its own authority. Explicitly revoke it too.
        post("replacement", "revoke")
    observe("urgent_running", lambda jobs: jobs["urgent"]["intermission"]["completed"] == 1)
    boundary("urgent_running")
    if mode == "hibernate_resume":
        observe("continued", lambda jobs: jobs["batch"]["intermission"]["completed"] >= 4)
        boundary("continued")
    observe(
        "finished", lambda jobs: all(j["status"] in ("completed", "cancelled") for j in jobs.values())
    )
    details = {role: get("/" + rid) for role, rid in ids.items()}
    # Job histories are per-run in the API. Join them by immutable PostgreSQL
    # sequence rather than inferring cross-run order from client polling.
    events = db.execute("SELECT seq,run_id,kind,detail,at FROM fleet_events ORDER BY seq").fetchall()
    for e in events:
        e["at"] = e["at"].astimezone(UTC).isoformat()
    for role, rid in ids.items():
        rows = [e for e in events if e["run_id"] == rid]
        for saved, observed in zip(rows, details[role]["events"], strict=True):
            require(
                pick(saved, "kind", "detail") == pick(observed, "kind", "detail")
                and datetime.fromisoformat(saved["at"]) == datetime.fromisoformat(observed["at"]),
                "API and PostgreSQL event histories disagree",
            )
    return dict(
        mode=mode,
        started=started,
        initial_capacity=empty["capacity"],
        preemption=client.app.state.fleet.preemption,
        requests=requests,
        snapshots=snapshots,
        events=events,
        jobs={role: compact(value) for role, value in details.items()},
        remaining_objects=db.execute("SELECT count(*) AS n FROM fake_objects").fetchone()["n"],
    )


def trial(mode):
    with tempfile.TemporaryDirectory(prefix="relay-intermission-", dir="/tmp") as folder:
        root = Path(folder)
        ci = root / "receiver"
        with postgres(root / "pg") as url, receiver.running(ci, url) as process:
            with patch.dict(os.environ):
                os.environ.pop("RELAY_OPERATORS_FILE", None)
                app = application(
                    url,
                    provider="emulator",
                    fleet=True,
                    background=True,
                    fleet_slots=1,
                    fleet_tenant_slots=1,
                    ci_folder=ci,
                )
            app.state.fleet.preemption = mode == "hibernate_resume"
            with DB(url).connect() as db, TestClient(app) as client:
                record = exercise(client, db, mode)
        record["receiver_acceptances"] = len(receiver.audit(ci))
        record["receiver_stopped"] = process.poll() is not None
    return dict(**record, temporary_stores_removed=not root.exists())


def run():
    return dict(
        version=1,
        provider="emulator",
        model="fixture",
        poll_ms=POLL_MS,
        cases=[trial(mode) for mode in ("fifo", "kill_restart", "hibernate_resume")],
    )


if __name__ == "__main__":
    from scripts.verify_intermission import verify

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    output = parser.parse_args().output
    if output and output.exists():
        parser.error("Choose a new output file")
    report = run()
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
            f.write("\n")
    print(json.dumps(verify(report), indent=2))
