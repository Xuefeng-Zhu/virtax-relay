"""Run from the repository root after installing the demo dependencies.

    .venv/bin/python scripts/interruption.py > results/interruption.json

Kill the experiment's emulator after a mock delivery and revocation, before
receipt import. Restart a fresh controller against the same private PostgreSQL
cluster. This interrupts the controller process only. PostgreSQL stays up.
"""

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.evidence import Experiment, now
from server.db import DB, snapshot
from server.local import ROOT, postgres


class TrialError(RuntimeError):
    """Safe diagnostic from the trial itself."""


def startup_tail(log):
    # Keep short diagnostic lines. Omit paths, credentials and connection details.
    size = os.fstat(log.fileno()).st_size
    lines = os.pread(log.fileno(), min(size, 2048), max(0, size - 2048)).decode(errors="replace")
    private = re.compile(r"password|secret|token|credential|bearer|key|dsn|auth|[=/@\\]|\S{40}", re.I)
    return " | ".join(
        "[redacted]" if private.search(line) else line.strip()[:160] for line in lines.splitlines()[-6:]
    )


@contextmanager
def controller(url, ci_folder=None):
    # A file keeps draining after readiness. pread leaves the child's offset intact.
    with tempfile.TemporaryFile() as log, launch(url, log, ci_folder) as child:
        deadline = time.monotonic() + 20
        offset, tail = 0, b""
        while time.monotonic() < deadline and child.poll() is None:
            chunk = os.pread(log.fileno(), 65536, offset)
            if not chunk:
                time.sleep(0.025)
                continue
            offset += len(chunk)
            tail = tail[-128:] + chunk
            ready = re.search(rb"Uvicorn running on http://127\.0\.0\.1:(\d+) ", tail)
            if ready:
                yield child, Experiment(int(ready[1]), "emulator")
                return
        raise TrialError(f"Emulator startup failed (exit {child.poll()}) {startup_tail(log)}")


@contextmanager
def launch(url, log, ci_folder=None):
    # Let the OS choose an unused port. Only use the address reported by our child.
    child = subprocess.Popen(
        [sys.executable, "-m", "server", "--empty", "--port", "0"],
        cwd=ROOT,
        env={
            "RELAY_DATABASE_URL": url,
            "PATH": os.environ["PATH"],
            **({"RELAY_CI_TEST_DIR": str(ci_folder)} if ci_folder else {}),
        },
        stderr=log,
        stdout=subprocess.DEVNULL,
    )
    try:
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def wait_for(api, path, oid, status):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        api.run = api.request(path)
        op = next(o for o in api.run["operations"] if o["id"] == oid)
        if op["status"] == status:
            return op
        if op["status"] not in ("queued", "running", "pending"):
            raise RuntimeError(f"Expected {status}, got {op['status']}")
        time.sleep(0.025)
    raise TimeoutError(f"Did not observe {status}")


def ledger(url, rid, oid):
    # One consistent, independent observation even while the HTTP service is down.
    with DB(url).connect() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        run = snapshot(db, db.execute("SELECT * FROM runs WHERE id=%s", (rid,)).fetchone())
        op = next(o for o in run["operations"] if o["id"] == oid)
        deliveries = db.execute(
            """
            SELECT d.operation_id, d.effect_key, d.version, d.delivered_at::text, r.id AS receipt_id
            FROM deliveries d LEFT JOIN receipts r
              ON (d.run_id,d.effect_key,d.operation_id,d.version,d.delivered_at)
               = (r.run_id,r.effect_key,r.operation_id,r.version,r.created_at)
            WHERE d.run_id=%s
        """,
            (rid,),
        ).fetchall()
        return {
            "at": now(),
            "status": op["status"],
            "attempts": op["attempts"],
            "policy": dict(run["policy"], created_at=run["policy"]["created_at"].isoformat()),
            "budget": run["budget"],
            "reservations": run["reservations"],
            "receipt_ids": [r["id"] for r in run["receipts"]],
            "deliveries": deliveries,
        }


def evidence(url, report):
    def check(label, ok):
        report["checks"][label] = bool(ok)
        if not ok:
            raise TrialError(label)

    with controller(url) as (child, api):
        check("Isolated emulator", api.request("/api/runs") == {"provider": "emulator", "runs": []})
        api.operate("start")
        report["run_id"] = api.run["id"]
        path = "/api/runs/" + report["run_id"]
        branch = api.branch("main")
        key = str(uuid4())
        command = dict(
            kind="effect",
            branch_id=branch["id"],
            generation=branch["generation"],
            effect_key="report-01",
            simulate="lost_ack",
        )
        oid = api.request(path + "/operations", command, key)["id"]
        wait_for(api, path, oid, "pending")
        api.operate("policy", allowed=False)
        child.kill()
        child.wait(timeout=10)
        before = ledger(url, report["run_id"], oid)
        report["interrupted"] = dict(before, pid=child.pid, exit=child.returncode)
        sent = before["deliveries"]
        check("Child interrupted by SIGKILL", child.returncode == -signal.SIGKILL)
        check(
            "Revoked before reconciliation",
            before["status"] == "pending"
            and before["attempts"] == 1
            and before["policy"]["allowed"] is False
            and before["budget"] == {"held": 1, "spent": 0, "limit": 2},
        )
        check(
            "One durable delivery awaiting import",
            len(sent) == 1
            and sent[0]["operation_id"] == oid
            and sent[0]["receipt_id"] is None
            and not before["receipt_ids"],
        )

    with controller(url) as (replacement, api):
        recovered = wait_for(api, path, oid, "succeeded")
        after = ledger(url, report["run_id"], oid)
        report["restarted"] = dict(after, pid=replacement.pid)
        check("Original operation recovered", after["attempts"] == recovered["attempts"] == 2)
        replay = api.request(path + "/operations", command, key)
        check(
            "Same request returns the recovered operation",
            replay["id"] == oid and replay["status"] == "succeeded",
        )
        api.operate("effect", "main", effect_key="report-02", expected="denied")
        denied = api.run["operations"][-1]
        received = ledger(url, report["run_id"], oid)["deliveries"]
        (receipt,) = api.run["receipts"]
        report["restarted"].update(receipt=receipt, new_request=denied["error"])
        check(
            "Imported receipt matches the original delivery",
            after["deliveries"] == received == [dict(sent[0], receipt_id=receipt["id"])]
            and after["receipt_ids"] == [receipt["id"]]
            and recovered["result"]["receipt_id"] == receipt["id"],
        )
        check(
            "Exactly one charge",
            after["budget"] == api.run["budget"] == {"held": 0, "spent": 1, "limit": 2}
            and len(api.run["reservations"]) == 1
            and api.run["reservations"][0]["status"] == "spent",
        )
        check(
            "New request denied under unchanged policy",
            after["policy"] == before["policy"]
            and denied["status"] == "denied"
            and api.run["policy"]["version"] == before["policy"]["version"],
        )


def main():
    report = {"started_at": now(), "provider": "emulator", "effects": "mock", "checks": {}}
    try:
        with tempfile.TemporaryDirectory(dir="/tmp") as temp, postgres(Path(temp)) as dsn:
            evidence(dsn, report)
    except (Exception, KeyboardInterrupt) as error:
        report["failure"] = str(error) if isinstance(error, TrialError) else type(error).__name__
    finally:
        report["ended_at"] = now()
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return int("failure" in report)


if __name__ == "__main__":
    sys.exit(main())
