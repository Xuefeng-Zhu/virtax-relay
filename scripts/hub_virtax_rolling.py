"""A measured Q02 subset: existing private EFI source, external HTTP, named disks and rolling Points."""

import argparse
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts.hub_performance import captures, compare, fingerprint, latency
from scripts.hub_performance import requests as first_attempts
from scripts.hub_virtax import console, guest, locked
from scripts.hub_virtax_boot import begin
from scripts.hub_virtax_receiver import web
from scripts.hub_virtax_trial import Trial
from scripts.resident_native import deadline
from server.hub_virtax import HubVirtax, require
from server.native import _observe, _ready

STEP = 10_000
TIMEOUT = 3000
SPEC = dict(disks=["boot", "postgres", "redis"], point_deadline_ms=30000)
ROUTE = "GET /orders"
HEALTHY = [[1105, "incompatible"], [1106, "incompatible"]]
INCIDENT = [[1105, "incompatible"], [1106, "queued"]]
MAX_USED = 12_500_000_000
MIN_FREE = 3 << 30


def pool(c):
    (volume,) = c.cluster.pool().volumes
    return {
        "total": volume.size,
        "used": volume.used,
        "hosts": {x.node: {"limit": x.handed, "used": x.used} for x in volume.by},
    }


def write(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as out:
        json.dump(value, out, separators=(",", ":"))
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def wait_until(start, target):
    left = (start + target * 1000000 - time.monotonic_ns()) / 1e9
    if left > 0:
        time.sleep(left)


def request(t, start, index, scheduled, expected):
    now = time.monotonic_ns()
    sent = (now - start) // 1_000_000
    item = dict(
        id=f"r{index}",
        attempt=1,
        route=ROUTE,
        scheduled_ms=scheduled,
        sent_ms=sent,
        lag_ms=sent - scheduled,
        reply_ms=None,
    )
    try:
        result = web(t)
    except Exception as exc:
        end = time.monotonic_ns()
        item.update(error=type(exc).__name__)
    else:
        end = time.monotonic_ns()
        # Round the interval once. Subtracting two rounded clocks can turn 2999.9 ms
        # into a timeout. A dataset mismatch is still an actual HTTP reply.
        item.update(
            reply_ms=sent + (end - now) // 1_000_000,
            ticks=result["ticks"],
            dataset_ok=result.get("orders") == expected,
        )
    item.update(
        elapsed_us=(end - now) // 1000,
        timeout=item["reply_ms"] is None or end - now >= TIMEOUT * 1_000_000,
    )
    return item


def observe(t, start, rows, path, count, rate, expected=HEALTHY):
    with ThreadPoolExecutor(max_workers=12) as executor, path.open("x") as records:
        pending = []
        for i in range(count):
            scheduled = 1000 * i // rate
            wait_until(start, scheduled)
            pending.append(executor.submit(request, t, start, i, scheduled, expected))
            while pending and pending[0].done():
                row = pending.pop(0).result()
                rows.append(row)
                records.write(json.dumps(row) + "\n")
                records.flush()
        for future in pending:
            row = future.result()
            rows.append(row)
            records.write(json.dumps(row) + "\n")


def sample_point(t, a, start, receipt):
    def elapsed():
        return (time.monotonic_ns() - start) // 1000000

    slot = receipt["slot"]
    intent = t.intent(f"rolling-{slot}")
    p = a._admit(intent, "capture")
    vm, disks, _ = a._source(p)
    row = a._new(intent)
    row.update(machine_id=vm.id, host_id=p.source_host, disks=disks)
    a.state["points"][intent.operation_id] = row
    receipt.update(
        start_ms=elapsed(),
        source=p.source_host,
        disks=sorted(disks),
        storage_ok=False,
    )

    def capture(current, labels):
        require(a._source(current)[0].id == vm.id, "Source changed")
        receipt.update(capture_from_ms=elapsed())
        return t.client.machine.capture(vm.id, labels=labels)

    point = a._allocate(intent, row, "point", "point", capture)
    receipt.update(capture_to_ms=elapsed(), point_id=point.id)
    row["point_id"] = point.id
    _observe(point, t.client.point.get, _ready, timeout=60)
    point, _ = a._safe_point(p, row)
    receipt.update(ready_ms=elapsed(), storage_ok=True, status="ready", made=point.made.isoformat())
    row.update(status="ready", measurement=receipt.copy())
    a.journal(intent, "rolling-ready", a.state)
    return receipt


def plan(t, run_id, mode, seconds, rate, start, before, degraded=False):
    count = seconds * rate
    utc = time.time_ns() + (start - time.monotonic_ns())
    spec = dict(
        **SPEC,
        timeout_ms=TIMEOUT,
        critical_routes=[ROUTE],
        hardware=fingerprint(t.layout["subjects"]),
        dataset=fingerprint(INCIDENT if degraded else HEALTHY),
        mix=f"{rate}/s {ROUTE}",
        sync_policy="unverified" if degraded else "synchronous",
    )
    spec["degraded_requests" if degraded else "normal_requests"] = count
    # Empty coverage explicitly leaves unobserved Q02 channels unverified.
    return dict(
        id=run_id,
        load="degraded" if degraded else "normal",
        mode=mode,
        start_utc_ns=utc,
        start_ms=utc // 1_000_000,
        duration_ms=seconds * 1000,
        spec=spec,
        spec_digest=fingerprint(spec),
        cadence_ms=STEP,
        source=t.layout["subjects"][1],
        observer=t.layout["subjects"][0],
        planned_requests=count,
        rate=rate,
        storage_start_bytes=before["used"],
        pool_before=before,
        requests=[],
        observation={},
        probes=[],
        writes=[],
        alarms=[],
        forks=[],
        Q02="unverified",
        snapshots=[
            dict(kind="scheduled", slot=i, scheduled_ms=i * STEP, status="pending")
            for i in range(seconds // 10 if mode != "baseline" else 0)
        ],
    )


def schedule(t, a, start, run, path):
    retained = []
    slots = run["snapshots"]
    for row in slots:
        target = row["scheduled_ms"]
        stage = "schedule"
        try:
            wait_until(start, target)
            row["checked_ms"] = (time.monotonic_ns() - start) // 1_000_000
            if row["checked_ms"] >= target + STEP:
                row.update(status="skipped", reason="backlog")
                continue
            stage = "pool"
            host = pool(t.client)["hosts"]["worker-0"]
            free = host["limit"] - host["used"]
            row.update(
                used_bytes=host["used"],
                free_bytes=free,
                min_free_bytes=MIN_FREE,
                max_used_bytes=MAX_USED,
                pool_ms=(time.monotonic_ns() - start) // 1_000_000,
            )
            if row["pool_ms"] >= target + STEP:
                row.update(status="skipped", reason="pool_delay")
                continue
            if free < MIN_FREE or host["used"] > MAX_USED:
                row.update(status="skipped", reason="capacity")
                continue
            stage = "capture"
            sample_point(t, a, start, row)
            if row["start_ms"] >= target + STEP:
                row["reason"] = "late_start"
            elif row["ready_ms"] - row["start_ms"] > SPEC["point_deadline_ms"]:
                row["reason"] = "late_ready"
            retained.append(row["point_id"])
            stage = "retire"
            if run["load"] == "degraded" and len(retained) > 1:
                require(retained[-1] != retained[0], "Duplicate incident Point")
                a.retire(t.intent("temporary"), retained[-1])
                retained.pop()
            elif len(retained) > 3:
                a.retire(t.intent("rolling-expiry"), retained[0])
                retained.pop(0)
        except Exception as exc:
            # Leave ambiguous mutations to the journal. Never retry a missing reply.
            if stage != "retire":
                row["status"] = "failed"
            row.update(reason=stage + "_error", error=type(exc).__name__)
            for rest in slots[row["slot"] + 1 :]:
                rest.update(status="skipped", reason="aborted")
            raise
        finally:
            write(path, slots)
    return retained


def validate_reads(sample):
    first, _ = first_attempts(sample["requests"], sample["duration_ms"], TIMEOUT)
    require(len(first) == sample["planned_requests"], "Incomplete request plan")
    require(all(row.get("dataset_ok", True) for row in first), "Dataset changed")
    require(any(row["reply_ms"] is not None for row in first), "No source replies")


def run(t, root, mode, seconds, rate, round_number):
    c = t.client
    run_id = f"{round_number}-{mode}"
    current = root / run_id
    current.mkdir()
    baseline = t.inventory()
    require(web(t)["orders"] == HEALTHY, "Unknown initial orders")
    with locked(current) as (state, commit):
        a = HubVirtax(c, state=state, guard=t, journal=commit, guest=lambda *args: guest(c, *args))
        src = t.intent("source")
        p = a._admit(src, "start")
        phrase = secrets.token_hex(32)
        proof = a._observe_guest(t.source_id, phrase)
        initial = console(c, t.source_id, "replication", "")
        require(proof["sync"] and initial["sync"], "No active synchronous stream")
        first = pool(c)
        start = time.monotonic_ns() + 1000 * 1000000
        result = plan(t, run_id, mode, seconds, rate, start, first)
        require(result["source"] == p.source_host, "Source placement changed")
        result["replication_before"] = initial
        rows = result["requests"]
        write(current / "planned.json", result)
        with ThreadPoolExecutor(max_workers=1) as requests:
            observer = requests.submit(
                observe, t, start, rows, current / "http.jsonl", seconds * rate, rate
            )
            retain = schedule(t, a, start, result, current / "slots.json")
            wait_until(start, seconds * 1000)
            observer.result()
        after = pool(c)
        final = console(c, t.source_id, "replication", "")
        result.update(
            storage_end_bytes=after["used"],
            pool_after=after,
            replication_after=final,
            guest_stable=a._observe_guest(t.source_id, phrase) == proof,
        )
        write(current / "run.json", result)
        for retained in retain:
            a.retire(t.intent("rolling-expiry"), retained)
        require(t.inventory() == baseline, "Rolling inventory drift")
        require(result["guest_stable"] and final["sync"], "Incomplete external evidence")
        validate_reads(result)
        bounds = [
            0,
            *sorted(r["reply_ms"] for r in rows if r["reply_ms"] is not None),
            max([seconds * 1000, *[r["reply_ms"] or 0 for r in rows]]),
        ]
        result = {
            "id": run_id,
            "mode": mode,
            "spec": result["spec"],
            "raw_run": f"{run_id}/run.json",
            "requests": latency(rows, TIMEOUT),
            "points": captures(result, SPEC, rows)[0],
            "max_response_gap_ms": max(b - a for a, b in zip(bounds, bounds[1:])),
            "storage_delta_bytes": after["used"] - first["used"],
            "retained_at_end": len(retain),
        }
        write(current / "metrics.json", result)
        return result


def incident(t, root):
    results = {}
    for mode in ("baseline", "rolling"):
        require(web(t)["orders"] == INCIDENT, "Unknown incident dataset")
        before = pool(t.client)
        start = time.monotonic_ns() + 1_000_000_000
        sample = plan(t, "incident-" + mode, mode, 60, 5, start, before, degraded=True)
        sample.update(start=sample["start_utc_ns"] / 1e9, before=before)
        write(root / f"{mode}-planned.json", sample)
        rows = sample["requests"]
        with ThreadPoolExecutor(max_workers=1) as executor:
            observer = executor.submit(
                observe, t, start, rows, root / f"{mode}-http.jsonl", 300, 5, INCIDENT
            )
            if mode == "rolling":
                with locked(root / "journal") as (state, commit):
                    a = HubVirtax(t.client, state=state, journal=commit, guard=t, guest=None)
                    schedule(t, a, start, sample, root / "rolling-slots.json")
            wait_until(start, sample["duration_ms"])
            observer.result()

        after = pool(t.client)
        sample.update(
            after=after, pool_after=after, storage_end_bytes=after["used"], stats=latency(rows, TIMEOUT)
        )
        sample["metrics"] = captures(sample, SPEC, rows)[0]
        if mode == "rolling":
            compare(sample["stats"], results["baseline"]["stats"])
        write(root / f"{mode}.json", sample)
        validate_reads(sample)
        require(web(t)["orders"] == INCIDENT, "Incident dataset changed")
        results[mode] = sample
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--rate", type=int, default=10)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument(
        "--incident-only", action="store_true", help="Observe an existing degraded guest only"
    )
    args = parser.parse_args()
    require(
        10 <= args.seconds <= 600
        and args.seconds % 10 == 0
        and 1 <= args.rate <= 20
        and 1 <= args.rounds <= 4,
        "Invalid lab limits",
    )
    os.umask(0o077)
    provider, layout = begin()
    try:
        if args.incident_only:
            require(time.time() + 360 < layout["deadline"], "Insufficient reservation")
            with deadline(360):
                root = Path("incident-measurement")
                root.mkdir()
                runs = incident(Trial(provider.client, layout), root)
                print("Degraded incident sample only", runs["rolling"]["metrics"]["valid"], "of 6 ready")
            return
        duration = args.seconds * args.rounds * 2
        require(time.time() + duration + 300 < layout["deadline"], "Insufficient reservation")
        with deadline(duration + 300):
            t = Trial(provider.client, layout)
            root = Path("rolling-" + str(int(time.time())))
            root.mkdir()
            print(root, flush=True)
            report = dict(
                scope="external HTTP via private OCI peer, no independent failover assertion",
                Q02="unverified",
                samples=vars(args),
                timeout_ms=TIMEOUT,
                spec=SPEC,
                runs=[],
            )
            for i in range(args.rounds):
                baseline = run(t, root, "baseline", args.seconds, args.rate, i)
                report["spec"] = baseline["spec"]
                report["runs"].append(baseline)
                write(root / "report.json", report)
                current = run(t, root, "rolling", args.seconds, args.rate, i)
                compare(current["requests"], baseline["requests"])
                report["runs"].append(current)
                write(root / "report.json", report)
    finally:
        provider.close()


if __name__ == "__main__":
    main()
