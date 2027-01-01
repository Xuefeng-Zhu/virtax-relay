"""External HTTP client. Timing and dispatch receipts are independent of API-reported state."""

import json
import sys
import time
from pathlib import Path
from urllib.request import urlopen

URL = "http://web:8080"


def log(event):
    with open("/tmp/client.jsonl", "a") as journal:
        print(json.dumps(event), file=journal)


def request(data=None):
    started = time.monotonic_ns()
    entry = {"start_ns": started, "id": json.loads(data)["id"] if data else None}
    log({**entry, "event": "sent"})
    try:
        with urlopen(URL + "/orders", data=data, timeout=4) as res:
            result = json.load(res)
            end = time.monotonic_ns()
            log({**entry, "event": "response", "code": res.status, "end_ns": end})
            return {**result, "code": res.status, "start_ns": started, "end_ns": end}
    except (OSError, ValueError) as exc:
        log(
            {
                **entry,
                "event": "unknown",
                "end_ns": time.monotonic_ns(),
                "error": type(exc).__name__,
                "code": getattr(exc, "code", None),
            }
        )
        raise


def snapshot():
    with urlopen(URL, timeout=4) as res:
        html = res.read().decode()
    path = Path("/tmp/receipts.jsonl")
    return {
        "observed": request(),
        "html": html,
        "receipts": [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else [],
    }


orders = json.load(sys.stdin)
initial = snapshot()
submissions = [request(json.dumps(row).encode()) for row in orders]
deadline = time.monotonic() + 20
while time.monotonic() < deadline:
    latest = request()
    if latest["ticks"] > initial["observed"]["ticks"] and all(
        state not in ("ready", "queued") for _, state in latest["orders"]
    ):
        break
    time.sleep(0.2)
else:
    raise RuntimeError("Cron or worker failed to settle within 20s")
print(json.dumps({"initial": initial, "submissions": submissions, "final": snapshot()}))
