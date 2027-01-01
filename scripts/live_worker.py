"""One private host entry point for a bounded, reviewed Software Factory job.

Provisioned on the isolated EC2 controller. The SDK session is injected on the
controller only. The VM never sees a model or a controller credential.
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

from scripts.line_native import PointDriver
from server import live_proof
from server.repo_patch import PIN, base

LIMIT = 131072
PUBLIC_PIN = "1c6264b795492e8fdecbc82cb8802fcfbfc08d26"


def require(ok, statement):
    if not ok:
        raise RuntimeError(statement)


def encoded(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def pairs(data):
    obj = dict(data)
    require(len(obj) == len(data), "duplicate key")
    return obj


def read_job(data):
    require(0 < len(data) <= LIMIT, "invalid input size")
    job = json.loads(data, object_pairs_hook=pairs)
    require(type(job) is dict and set(job) == {"run_id", "digest", "candidates"}, "wrong shape")
    require(re.fullmatch(r"wr_[0-9a-f]{32}", job["run_id"]) is not None, "run identifier")
    require(
        job["digest"] == live_proof.DIGEST and set(job["candidates"]) == {"A", "B"}, "grant mismatch"
    )
    live_proof.check_job(job)
    # Resident transport is deliberately capped at 4096 bytes including the envelope.
    for branch, candidate in job["candidates"].items():
        msg = dict(op="apply", number=1, branch=branch, nonce="0" * 64, source=candidate["source"])
        require(len(encoded(msg)) <= 4096, "oversized native mailbox message")
    return job


def main():
    os.umask(0o077)
    require(not sys.flags.optimize and PIN == PUBLIC_PIN and base(), "wrong release")
    if sys.argv[1:] == ["--imports-only"]:
        print("Controller imports OK", live_proof.DIGEST)
        return
    require(sys.argv[1:] == ["--approved-stdin"] and os.environ.get("VIRTAX_API_KEY"), "not armed")
    job = read_job(sys.stdin.buffer.read(LIMIT + 1))
    Path("trial").mkdir(mode=0o700, exist_ok=False)
    key = os.environ["VIRTAX_API_KEY"].encode()
    events = []
    with Path("trial/events.jsonl").open("xb") as trace:

        def journal(event):
            data = encoded(event)
            require(len(data) < 32768 and key not in data and len(events) < 256, "unsafe journal")
            trace.write(data + b"\n")
            trace.flush()
            os.fsync(trace.fileno())
            events.append(json.loads(data))
            # A lost observer must not prevent SDK cleanup.
            try:
                sys.stdout.buffer.write(b"@event " + data + b"\n")
                sys.stdout.buffer.flush()
            except BrokenPipeError:
                pass

        driver = PointDriver(journal)
        try:
            report = live_proof.execute(job, driver)
        finally:
            driver.close()
    report["events"] = events
    live_proof.validate(job, report)
    data = encoded(report)
    require(key not in data and len(data) <= 524288, "invalid final result")
    with Path("trial/report.json").open("xb") as result:
        result.write(data)
        result.flush()
        os.fsync(result.fileno())
    print("@verified " + hashlib.sha256(data).hexdigest(), flush=True)


if __name__ == "__main__":
    main()
