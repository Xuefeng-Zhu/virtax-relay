"""A measured Q02 subset: existing private EFI source, external HTTP, named disks and rolling Points."""

import argparse
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts.hub_performance import captures, compare, latency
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


def observe(t, start, rows, path, count, rate):
    def request(index, scheduled):
        now = time.monotonic_ns()
        item = {
            "id": "r" + str(index),
            "attempt": 1,
            "route": "GET /orders",
            "scheduled_ms": scheduled,
            "sent_ms": (now - start) // 1000000,
            "reply_ms": None,
        }
        try:
            result = web(t)
            end = time.monotonic_ns()
            require(
                result["orders"] == [[1105, "incompatible"], [1106, "incompatible"]],
                "Unexpected dataset",
            )
            item.update(
                reply_ms=(end - start) // 1000000, elapsed_us=(end - now) // 1000, ticks=result["ticks"]
            )
        except Exception as exc:
            item.update(error=type(exc).__name__)
        return item

    with ThreadPoolExecutor(max_workers=12) as executor, path.open("x") as records:
        pending = []
        for i in range(count):
            scheduled = 1000 * i // rate
            wait_until(start, scheduled)
            pending.append(executor.submit(request, i, scheduled))
            while pending and pending[0].done():
                row = pending.pop(0).result()
                rows.append(row)
                records.write(json.dumps(row) + "\n")
                records.flush()
        for future in pending:
            row = future.result()
            rows.append(row)
            records.write(json.dumps(row) + "\n")


def sample_point(t, a, start, slot, kind="scheduled"):
    def elapsed():
        return (time.monotonic_ns() - start) // 1000000

    intent = t.intent(f"rolling-{slot}")
    p = a._admit(intent, "capture")
    vm, disks, _ = a._source(p)
    row = a._new(intent)
    row.update(machine_id=vm.id, host_id=p.source_host, disks=disks)
    a.state["points"][intent.operation_id] = row
    receipt = dict(
        kind=kind,
        slot=slot,
        status="pending",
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
    row.update(status="ready", measurement=receipt)
    a.journal(intent, "rolling-ready", a.state)
    return receipt


def run(t, root, mode, seconds, rate, round_number):
    c = t.client
    run_id = f"{round_number}-{mode}"
    current = root / run_id
    current.mkdir()
    baseline = t.inventory()
    require(
        web(t)["orders"] == [[1105, "incompatible"], [1106, "incompatible"]], "Unknown initial orders"
    )
    with locked(current) as (state, commit):
        a = HubVirtax(c, state=state, guard=t, journal=commit, guest=lambda *args: guest(c, *args))
        src = t.intent("source")
        p = a._admit(src, "start")
        phrase = secrets.token_hex(32)
        proof = a._observe_guest(t.source_id, phrase)
        initial = console(c, t.source_id, "replication", "")
        require(proof["sync"] and initial["sync"], "No active synchronous stream")
        first = pool(c)
        rows = []
        snaps = []
        start = time.monotonic_ns() + 1000 * 1000000
        result = dict(
            id=run_id,
            load="normal",
            mode=mode,
            start_utc_ns=time.time_ns() + (start - time.monotonic_ns()),
            duration_ms=seconds * 1000,
            source=p.source_host,
            observer=t.layout["subjects"][0],
            planned_requests=seconds * rate,
            rate=rate,
            storage_start_bytes=first["used"],
            pool_before=first,
            snapshots=snaps,
            requests=rows,
            replication_before=initial,
        )
        write(current / "planned.json", result)
        retain = []
        with ThreadPoolExecutor(max_workers=1) as requests:
            observer = requests.submit(
                observe, t, start, rows, current / "http.jsonl", seconds * rate, rate
            )
            if mode != "baseline":
                for slot in range(seconds // 10):
                    wait_until(start, slot * STEP)
                    if time.monotonic_ns() >= start + (slot + 1) * STEP * 1000000:
                        snaps.append(
                            dict(kind="scheduled", slot=slot, status="skipped", reason="backlog")
                        )
                        continue
                    available = pool(c)["hosts"]["worker-0"]
                    if available["limit"] - available["used"] < 3 << 30:
                        snaps.append(
                            dict(kind="scheduled", slot=slot, status="skipped", reason="capacity")
                        )
                        continue
                    snap = sample_point(t, a, start, slot)
                    snaps.append(snap)
                    retain.append(snap["point_id"])
                    print(run_id, slot, "ready", snap["ready_ms"] - snap["start_ms"], flush=True)
                    if len(retain) > 3:
                        a.retire(t.intent("rolling-expiry"), retain.pop(0))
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
        require(
            len(rows) == seconds * rate and result["guest_stable"] and final["sync"],
            "Incomplete external evidence",
        )
        require(any(r["reply_ms"] is not None for r in rows), "No source replies")
        bounds = [
            0,
            *sorted(r["reply_ms"] for r in rows if r["reply_ms"] is not None),
            max([seconds * 1000, *[r["reply_ms"] or 0 for r in rows]]),
        ]
        result = {
            "id": run_id,
            "mode": mode,
            "requests": latency(rows, TIMEOUT),
            "points": captures(result, SPEC, rows)[0],
            "max_response_gap_ms": max(b - a for a, b in zip(bounds, bounds[1:])),
            "storage_delta_bytes": after["used"] - first["used"],
            "retained_at_end": len(retain),
        }
        write(current / "metrics.json", result)
        return result


def incident(t, root):
    expected = [[1105, "incompatible"], [1106, "queued"]]
    results = {}

    def check():
        require(bool(web(t)["orders"] == expected), "dataset")

    def collect(start):
        rows = []
        for i in range(300):
            wait_until(start, i * 200)
            row = dict(
                id=str(i),
                attempt=1,
                route="GET",
                sent_ms=(time.monotonic_ns() - start) // 1_000_000,
                reply_ms=None,
            )
            try:
                response = web(t)
                ticks = response["ticks"]
                row["reply_ms"] = (time.monotonic_ns() - start) // 1_000_000
                row["ticks"] = ticks
            except Exception:
                pass
            rows.append(row)
        return rows

    for mode in ("baseline", "rolling"):
        check()
        before = pool(t.client)
        receipts = []
        start = time.monotonic_ns() + 1_000_000_000
        utc = time.time() + 1

        with ThreadPoolExecutor(max_workers=1) as executor:
            observer = executor.submit(collect, start)
            if mode == "rolling":
                with locked(root / "journal") as (state, commit):
                    a = HubVirtax(t.client, state=state, journal=commit, guard=t, guest=None)
                    first = None
                    for slot in range(6):
                        target = slot * 10_000
                        end = (target + 10_000) * 1_000_000
                        if time.monotonic_ns() - start >= end:
                            continue
                        wait_until(start, target)
                        used = pool(t.client)["hosts"]["worker-0"]["used"]
                        if used > 12_500_000_000 or time.monotonic_ns() - start >= end:
                            continue
                        receipt = sample_point(t, a, start, slot)
                        receipts.append(receipt)
                        point = receipt.get("point_id") if receipt else None
                        if not point:
                            continue
                        if first is None:
                            first = point
                        elif point != first:
                            a.retire(t.intent("temporary"), point)
            wait_until(start, 60_000)
            rows = observer.result()

        check()
        run = dict(
            source=t.layout["subjects"][1],
            load="degraded",
            mode=mode,
            duration_ms=60_000,
            snapshots=receipts,
            requests=rows,
            start=utc,
            before=before,
            after=pool(t.client),
            stats=latency(rows, 3000),
        )
        run["metrics"] = captures(run, SPEC, rows)[0]
        if mode == "rolling":
            compare(run["stats"], results["baseline"]["stats"])
        write(root / (mode + ".json"), run)
        results[mode] = run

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
