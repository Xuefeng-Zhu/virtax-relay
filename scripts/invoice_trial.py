"""Exercise an interrupted synthetic purchase-order review and two lost replies."""

import argparse
import json
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from http.client import RemoteDisconnected
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import receiver  # noqa: E402
from server.app import application  # noqa: E402
from server.local import postgres  # noqa: E402

MANIFEST = dict(
    task="invoice", model="fixture", title="Review supplier variance", budget=1, deadline_seconds=300
)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def pick(row, *names):
    return {key: row[key] for key in names}


def observe_transport(calls):
    """Pass through to the real receiver. Ignore advisory reads of the live document."""
    send = receiver.request

    def traced(folder, method, path, body=None):
        if method == "GET" and not path.startswith("/effects/"):
            return send(folder, method, path, body)
        observation = dict(method=method, path=path, body=body)
        calls.append(observation)
        try:
            code, reply = send(folder, method, path, body)
        except RemoteDisconnected:
            observation["reply"] = "RemoteDisconnected"
            raise
        observation["reply"] = code
        return code, reply

    return traced


def exercise(client, folder, mode, calls):
    steps = []
    rid = None
    operations = []
    events = []
    documents = {}

    def step(label, target, body):
        nonlocal rid, operations, events
        path = "/api/jobs" if rid is None else f"/api/jobs/{rid}/actions"
        offset = len(calls)
        response = client.post(path, json=body, headers={"Idempotency-Key": uuid4().hex})
        require(response.status_code == 202, f"{label} returned HTTP {response.status_code}")
        accepted = response.json()["id"]
        rid = rid or accepted
        require(accepted == rid, "Mismatched job acknowledgement")
        deadline = time.monotonic() + 20
        while True:
            detail = client.get("/api/jobs/" + rid)
            require(detail.status_code == 200, "Missing invoice job")
            snapshot = detail.json()
            job, run = snapshot["job"], snapshot["run"]
            new = run["operations"][len(operations) :]
            if job["status"] == target and job["slot"] is None and new:
                break
            require(
                job["status"] not in ("blocked", "expired") and time.monotonic() < deadline,
                f"{label} failed to reach {target}: {job['status']} {job['reason']}",
            )
            time.sleep(0.025)
        require(
            job["id"] == run["id"] == rid and run["task"] == "invoice" and run["provider"] == "emulator",
            "Unexpected run",
        )
        require(
            snapshot["events"][: len(events)] == events
            and run["operations"][: len(operations)] == operations,
            "History changed",
        )
        (branch,) = run["branches"]
        live = run["invoice"]
        require(
            documents.setdefault(live["revision"], live["document"]) == live["document"],
            "Live revision changed contents",
        )
        # Reference exactly the observed state in the corresponding operation result.
        state_id = next(
            op["id"]
            for op in reversed(run["operations"])
            if (op["result"] or {}).get("state") == branch["state"]
        )
        steps.append(
            dict(
                label=label,
                request=body,
                http=response.status_code,
                id=accepted,
                status=job["status"],
                branch=pick(branch, "id", "generation", "machine_id", "phase"),
                state_id=state_id,
                policy=pick(run["policy"], "allowed", "version"),
                live=pick(live, "revision", "alive"),
                **pick(run, "budget", "receipts", "reservations"),
                events=snapshot["events"][len(events) :],
                operations=[
                    pick(op, "id", "run_id", "kind", "params", "status", "attempts", "result", "error")
                    for op in new
                ],
                transport=calls[offset:],
                accepted=[row["receipt_id"] for row in receiver.audit(folder)],
            )
        )
        operations = run["operations"]
        events = snapshot["events"]
        return snapshot

    def approve(snapshot, label):
        run = snapshot["run"]
        branch = run["branches"][0]
        state = branch["state"]
        binding = dict(
            branch_id=branch["id"],
            generation=branch["generation"],
            policy_version=run["policy"]["version"],
            base_revision=state["revision"],
            artifact_sha256=state["sha256"],
        )
        approved = step(label, "review", dict(action="approve", **binding))
        op = approved["run"]["operations"][-1]
        require(op["kind"] == "approve" and op["status"] == "succeeded", "Approval failed")
        return dict(**binding, approval_id=op["id"])

    first = step("initial", "review", MANIFEST)
    commitment = client.app.state.worker.residents.children[rid].commitment
    old = approve(first, "approve_r1")
    paused = step("paused", "paused", dict(action="pause"))
    step(
        "advanced", "paused", dict(action="advance", base_revision=paused["run"]["invoice"]["revision"])
    )
    resumed = step("resumed", "review", dict(action="resume"))
    step("stale", "review", dict(action="publish", simulate="normal", **old))
    fresh = approve(resumed, "approve_r2")
    unknown = mode == "unknown"
    step(
        "delivery", "blocked" if unknown else "published", dict(action="publish", simulate=mode, **fresh)
    )
    if unknown:
        step("lookup", "blocked", dict(action="reconcile"))
    final = step(
        "released",
        "cancelled" if unknown else "completed",
        dict(action="cancel" if unknown else "cleanup"),
    )
    return dict(
        id=rid,
        manifest=first["job"]["manifest"],
        steps=steps,
        documents=documents,
        commitment=commitment,
        resources=first["run"]["resources"],
        released=final["run"]["resources"],
    )


def trial(mode):
    calls = []
    with tempfile.TemporaryDirectory(prefix="relay-po-", dir="/tmp") as directory:
        root = Path(directory)
        folder = root / "receiver"
        with postgres(root / "pg") as url, receiver.running(folder, url) as process:
            with patch.object(receiver, "request", observe_transport(calls)):
                with patch.dict(os.environ):
                    os.environ.pop("RELAY_OPERATORS_FILE", None)
                    app = application(url, fleet=True, ci_folder=folder, background=True)
                with TestClient(app) as client:
                    report = exercise(client, folder, mode, calls)
            report["receiver_pid"] = process.pid
        report["audit"] = receiver.audit(folder)
        with closing(sqlite3.connect((folder / "ci.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            report["exceptions"] = [
                dict(run_id=rid, effect_id=eid, record=json.loads(raw))
                for rid, eid, raw in db.execute("SELECT run_id,effect_id,record FROM po_exceptions")
            ]
        report["receiver_stopped"] = process.poll() is not None
    return dict(**report, temporary_stores_removed=not root.exists())


def run():
    return dict(
        version=1,
        provider="emulator",
        controller_pid=os.getpid(),
        cases={mode: trial(mode) for mode in ("lost_ack", "unknown")},
    )


if __name__ == "__main__":
    from scripts.verify_invoice import verify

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
