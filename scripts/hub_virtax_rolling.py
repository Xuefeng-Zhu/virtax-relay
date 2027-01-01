"""A measured Q02 subset: existing private EFI source, external HTTP, named disks and rolling Points."""

import argparse
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from pathlib import Path

import virtax

from scripts.hub_performance import captures, compare, fingerprint, latency
from scripts.hub_performance import requests as first_attempts
from scripts.hub_virtax import console, guest, locked
from scripts.hub_virtax_boot import begin, read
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
WORKERS = ("worker-0", "worker-1")


def _source_host(t, source_worker):
    require(source_worker in WORKERS, "Unknown source worker")
    return t.layout["subjects"][1 + WORKERS.index(source_worker)]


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


def _messages(cmd):
    data = bytearray()
    for event in cmd:
        if isinstance(event, virtax.Output):
            data.extend(event.bytes)
            while b"\n" in data:
                line, _, data = data.partition(b"\n")
                require(len(line) <= 1024, "Unexpected peer record")
                yield json.loads(line)
            require(len(data) <= 1024, "Peer record too large")
        elif isinstance(event, virtax.Exited):
            require(event.code == 0 and not data, "Incomplete peer stream")
            return
    raise ValueError("Missing peer exit")


def _clock(cmd, stream):
    before = time.monotonic_ns()
    cmd.send(virtax.Chunk(bytes=b"clock\n"))
    stamp = next(stream)
    after = time.monotonic_ns()
    require(type(stamp) is int, "Invalid peer clock")
    return dict(offset_ns=stamp - (before + after) // 2, rtt_ns=after - before)


def _observer_binding(t):
    observer = getattr(t, "observer", None)
    require(observer is not None and observer.peer_id, "Missing private observer")
    return observer.peer_id, observer.source, observer.peer


def _peer(t, stack, seconds, rate, load):
    from scripts import hub_virtax_peer_http as script

    if hasattr(t, "observer"):
        lan = None
        peer, source_ip, peer_ip = _observer_binding(t)
    else:
        require(t.docker, "Private EFI peer required")
        peer, lan = read("peer"), Path("lan.json").read_bytes()
        pair = json.loads(lan)
        source_ip, peer_ip = pair["source"], pair["peer"]
    script.check_pair(source_ip, peer_ip)
    # Trial checks both running machines, their private NIC addresses, labels,
    # ownership, no published ports, no egress and exactly two network members.
    placement = t(t.intent("peer-http"), "inspect")
    require(
        placement.source_id == t.source_id
        and placement.valid_until > time.time()
        and (
            _observer_binding(t) == (peer, source_ip, peer_ip)
            if lan is None
            else peer == read("peer") and lan == Path("lan.json").read_bytes()
        ),
        "Observer binding changed",
    )
    argv = [
        "/usr/local/bin/python",
        "-I",
        "-B",
        "-u",
        "-c",
        Path(script.__file__).read_text(),
        source_ip,
        peer_ip,
        str(seconds),
        str(rate),
        load,
    ]
    cmd = stack.enter_context(t.client.inside.exec(peer, argv, timeout=timedelta(seconds=seconds + 30)))
    stream = _messages(cmd)
    clock = min((_clock(cmd, stream) for _ in range(3)), key=lambda stamp: stamp["rtt_ns"])
    return cmd, stream, clock


def _record_peer(cmd, stream, meta, path, count, rate):
    timings = {
        name: [] for name in ("connect_us", "send_us", "first_byte_us", "receive_us", "elapsed_us")
    }
    meta["timeouts"] = 0
    try:
        with path.open("x") as records:
            for i in range(count):
                row = next(stream)
                require(
                    row["id"] == f"r{i}"
                    and row["attempt"] == 1
                    and row["route"] == ROUTE
                    and row["scheduled_ms"] == 1000 * i // rate
                    and type(row["timeout"]) is bool
                    and type(row["dataset_ok"]) is bool
                    and type(row["sent_us"]) is int
                    and row["sent_us"] >= row["scheduled_ms"] * 1000,
                    "Peer schedule mismatch",
                )
                if not i:
                    meta["peer_first_us"] = row["sent_us"]
                records.write(json.dumps(row) + "\n")
                records.flush()
                meta["observed"] += 1
                meta["errors"] += int("error" in row)
                meta["mismatches"] += int("error" not in row and not row["dataset_ok"])
                meta["timeouts"] += int(row["timeout"])
                for key, values in timings.items():
                    if key in row:
                        require(type(row[key]) is int and row[key] >= 0, "Invalid peer timing")
                        values.append(row[key])
            meta["clock_after"] = _clock(cmd, stream)
            meta["estimated_offset_change_ns"] = (
                meta["clock_after"]["offset_ns"] - meta["clock_before"]["offset_ns"]
            )
            cmd.end()
            sentinel = object()
            require(next(stream, sentinel) is sentinel, "Extra peer output")
            meta["complete"] = True
    except Exception as exc:
        # Never replay missing observations or consume peer results as Q02 inputs.
        meta["error"] = type(exc).__name__
    finally:
        meta["observed_stages"] = {
            key: dict(
                count=len(values), p99=sorted(values)[(99 * len(values) - 1) // 100] if values else None
            )
            for key, values in timings.items()
        }


@contextmanager
def measurement(
    t,
    root,
    run_id,
    mode,
    seconds,
    rate,
    before,
    *,
    peer_http,
    degraded=False,
    initial=None,
    source_worker="worker-0",
):
    prefix = mode + "-" if degraded else ""
    with ExitStack() as stack:
        if peer_http:
            _source_host(t, source_worker)
            require(source_worker == "worker-0" or hasattr(t, "observer"), "Missing private observer")
            cmd, stream, clock = _peer(t, stack, seconds, rate, "degraded" if degraded else "normal")
        start = time.monotonic_ns() + 1_000_000_000
        sample = plan(
            t, run_id, mode, seconds, rate, start, before, degraded, source_worker=source_worker
        )
        if degraded:
            sample.update(start=sample["start_utc_ns"] / 1e9, before=before)
        else:
            sample["replication_before"] = initial
        if peer_http:
            meta = dict(
                file=prefix + "peer-http.jsonl",
                planned=seconds * rate,
                clock_before=clock,
                aggregate_gets_per_second=rate * 2,
                load_multiplier=2,
                complete=False,
                observed=0,
                errors=0,
                mismatches=0,
                physical_attribution=False,
            )
            sample.update(mode="diagnostic-" + mode, Q02="excluded", diagnostic=meta)
            sample["spec"]["mix"] += " per channel (2 channels, diagnostic only)"
            sample["spec_digest"] = fingerprint(sample["spec"])
        write(root / (prefix + "planned.json"), sample)
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=2 if peer_http else 1))
        rows = sample["requests"]
        observer = pool.submit(
            observe,
            t,
            start,
            rows,
            root / (prefix + "http.jsonl"),
            seconds * rate,
            rate,
            INCIDENT if degraded else HEALTHY,
        )
        if peer_http:
            cmd.send(virtax.Chunk(bytes=f"{start + clock['offset_ns']}\n".encode()))
            remote = pool.submit(
                _record_peer, cmd, stream, meta, root / meta["file"], seconds * rate, rate
            )
        try:
            yield start, sample
            wait_until(start, sample["duration_ms"])
        finally:
            observer.result()
            if peer_http:
                remote.result()
                if rows and "peer_first_us" in meta:
                    meta["tunnel_first_ms"] = rows[0]["sent_ms"]
                    meta["estimated_first_skew_us"] = meta["peer_first_us"] - rows[0]["sent_ms"] * 1000
                    meta["clock_and_rounding_uncertainty_us"] = (clock["rtt_ns"] + 1999) // 2000 + 1000
                write(root / (prefix + "peer-summary.json"), meta)


def sample_point(t, a, start, receipt):
    def elapsed():
        return (time.monotonic_ns() - start) // 1000000

    slot = receipt["slot"]
    intent = t.intent(f"rolling-{slot}")
    p = a._admit(intent, "capture")
    require(receipt.get("source", p.source_host) == p.source_host, "Source placement changed")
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


def plan(t, run_id, mode, seconds, rate, start, before, degraded=False, *, source_worker="worker-0"):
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
    if hasattr(t, "measurement_profile"):
        spec["placement"] = t.measurement_profile()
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
        source_worker=source_worker,
        source=_source_host(t, source_worker),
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


def schedule(t, a, start, run, path, *, original=None, source_worker="worker-0", guard=None):
    require(
        run.get("source") == _source_host(t, source_worker)
        and run.get("source_worker", "worker-0") == source_worker,
        "Run source placement changed",
    )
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
            if guard is not None:
                stage = "latency"
                reason = guard.check(row["slot"], run["requests"])
                row["decision"] = guard.decisions[-1]
                if reason:
                    row.update(status="skipped", reason=reason)
                    continue
            stage = "pool"
            host = pool(t.client)["hosts"][source_worker]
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
            row["source"] = run["source"]
            sample_point(t, a, start, row)
            if row["start_ms"] >= target + STEP:
                row["reason"] = "late_start"
            elif row["ready_ms"] - row["start_ms"] > SPEC["point_deadline_ms"]:
                row["reason"] = "late_ready"
            retained.append(row["point_id"])
            stage = "retire"
            if original is not None:
                # Only a journalled, ready allocation from this run can be retired.
                # _safe_point already verified its source, labels and three frozen disks.
                pid = row["point_id"]
                allocation = a._point(pid)
                require(
                    pid not in original["point"]
                    and allocation["resources"]["point"]["id"] == pid
                    and set(allocation["frozen"].values()).isdisjoint(original["disk"]),
                    "Temporary Point overlaps retained inventory",
                )
                a.retire(t.intent("temporary"), pid)
                retained.pop()
                row["retired_ms"] = (time.monotonic_ns() - start) // 1_000_000
                require(t.inventory() == original, "Temporary Point inventory drift")
            elif run["load"] == "degraded" and len(retained) > 1:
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


def run(
    t,
    root,
    mode,
    seconds,
    rate,
    round_number=None,
    *,
    peer_http=False,
    source_worker="worker-0",
    adapter=None,
    guard=None,
):
    c = t.client
    require(mode in ("baseline", "rolling"), "Unknown measurement mode")
    if guard is not None:
        require(mode == "rolling" and not peer_http and (seconds, rate) == (60, 5), "Wrong veto trial")
    source_host = _source_host(t, source_worker)
    run_id = mode if round_number is None else f"{round_number}-{mode}"
    current = root / run_id
    current.mkdir()
    baseline = t.inventory()
    require(web(t)["orders"] == HEALTHY, "Unknown initial orders")
    with ExitStack() as stack:
        a = adapter
        if a is None:
            state, commit = stack.enter_context(locked(current))
            a = HubVirtax(c, state=state, guard=t, journal=commit, guest=lambda *args: guest(c, *args))
        src = t.intent("source")
        p = a._admit(src, "start")
        require(
            p.source_worker == source_worker and p.source_host == source_host, "Source placement changed"
        )
        phrase = secrets.token_hex(32)
        proof = a._observe_guest(t.source_id, phrase)
        initial = console(c, t.source_id, "replication", "")
        require(proof["sync"] and initial["sync"], "No active synchronous stream")
        first = pool(c)
        with measurement(
            t,
            current,
            run_id,
            mode,
            seconds,
            rate,
            first,
            peer_http=peer_http,
            initial=initial,
            source_worker=source_worker,
        ) as (start, result):
            if guard is not None:
                result.update(mode="guarded-rolling", Q02="excluded")
            retain = schedule(
                t, a, start, result, current / "slots.json", source_worker=source_worker, guard=guard
            )
        rows = result["requests"]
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
            "mode": result["mode"],
            **({"Q02": "excluded", "decisions": guard.decisions} if guard is not None else {}),
            **({"diagnostic": result["diagnostic"], "Q02": "excluded"} if peer_http else {}),
            "spec": result["spec"],
            "raw_run": f"{run_id}/run.json",
            "requests": latency(rows, TIMEOUT),
            "points": captures(dict(result, mode=mode), SPEC, rows)[0],
            "max_response_gap_ms": max(b - a for a, b in zip(bounds, bounds[1:])),
            "storage_delta_bytes": after["used"] - first["used"],
            "retained_at_end": len(retain),
        }
        write(current / "metrics.json", result)
        return result


def incident(t, root, *, peer_http=False, original=None):
    results = {}
    for mode in ("baseline", "rolling"):
        require(web(t)["orders"] == INCIDENT, "Unknown incident dataset")
        before = pool(t.client)
        with measurement(
            t, root, "incident-" + mode, mode, 60, 5, before, degraded=True, peer_http=peer_http
        ) as (start, sample):
            if mode == "rolling":
                with locked(root / "journal") as (state, commit):
                    a = HubVirtax(t.client, state=state, journal=commit, guard=t, guest=None)
                    schedule(t, a, start, sample, root / "rolling-slots.json", original=original)
        rows = sample["requests"]
        after = pool(t.client)
        sample.update(
            after=after, pool_after=after, storage_end_bytes=after["used"], stats=latency(rows, TIMEOUT)
        )
        sample["metrics"] = captures(dict(sample, mode=mode), SPEC, rows)[0]
        if mode == "rolling":
            compare(sample["stats"], results["baseline"]["stats"])
        write(root / f"{mode}.json", sample)
        validate_reads(sample)
        if original is not None and peer_http:
            diagnostic = sample["diagnostic"]
            require(diagnostic["complete"] and not diagnostic["mismatches"], "Invalid peer evidence")
        require(web(t)["orders"] == INCIDENT, "Incident dataset changed")
        results[mode] = sample
    return results


def retained_incident(t, *, peer_http=False):
    """Repeat the degraded pair without adopting either retained journal for writes."""
    from scripts.hub_virtax_resume import WEEK, incident_points

    paths = (Path("exercise"), Path("incident-measurement/journal"))
    require(
        t.docker and all((p / name).is_file() for p in paths for name in ("ledger.json", "lock")),
        "Missing original Docker trial journals",
    )
    with locked(paths[0]) as (source, _), locked(paths[1]) as (rolling, _):
        c = t.client
        incident_points(c, t, source, rolling)
        original = t.inventory()
        cuts = [
            row
            for journal in (source, rolling)
            for row in journal["points"].values()
            if row["status"] == "ready"
        ]
        require(
            {row["point_id"] for row in cuts} == set(original["point"])
            and all(set(row["frozen"].values()) <= set(original["disk"]) for row in cuts)
            and c.point.get(cuts[0]["point_id"]).made.timestamp() + WEEK > time.time() + 360,
            "Incomplete inventory or insufficient retention window",
        )

        def verify_live():
            a = HubVirtax(c, state={}, guard=t, journal=None, guest=None)
            placement = a._admit(t.intent("retained"), "inspect")
            require(a._source(placement)[1] == cuts[0]["disks"], "Incident source disks changed")

        verify_live()
        root = Path("retained-incident-" + secrets.token_hex(12))
        root.mkdir(mode=0o700)
        print(root, flush=True)
        try:
            runs = incident(t, root, peer_http=peer_http, original=original)
        finally:
            # An uncertain capture/removal must be reconciled separately. No blind cleanup.
            incident_points(c, t, source, rolling)
            require(t.inventory() == original, "Retained incident inventory drift")
            verify_live()
        write(
            root / "verified.json",
            dict(
                load="degraded",
                Q02=runs["rolling"]["Q02"],
                original_points=2,
                inventory_unchanged=True,
                peer_http=peer_http,
                valid_slots=runs["rolling"]["metrics"]["valid"],
                planned_slots=runs["rolling"]["metrics"]["planned"],
            ),
        )
        return runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--rate", type=int, default=10)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument(
        "--peer-http",
        action="store_true",
        help="Diagnostic only. Doubles scheduled GET load on the lab guest, excluded from Q02.",
    )
    incident_modes = parser.add_mutually_exclusive_group()
    incident_modes.add_argument(
        "--incident-only", action="store_true", help="Observe an existing degraded guest only"
    )
    incident_modes.add_argument(
        "--retained-incident",
        action="store_true",
        help="Repeat the degraded 60s/5Hz pair with two original Points and temporary captures only",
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
    if args.peer_http:
        print(
            "Diagnostic only. Double GET load, excluded from Q02. No physical attribution.", flush=True
        )
    provider, layout = begin()
    try:
        if args.incident_only or args.retained_incident:
            require(time.time() + 360 < layout["deadline"], "Insufficient reservation")
            with deadline(360):
                t = Trial(provider.client, layout)
                if args.retained_incident:
                    runs = retained_incident(t, peer_http=args.peer_http)
                else:
                    root = Path("incident-peer-diagnostic" if args.peer_http else "incident-measurement")
                    root.mkdir()
                    runs = incident(t, root, peer_http=args.peer_http)
                print("Degraded incident sample only", runs["rolling"]["metrics"]["valid"], "of 6 ready")
            return
        duration = args.seconds * args.rounds * 2
        require(time.time() + duration + 300 < layout["deadline"], "Insufficient reservation")
        with deadline(duration + 300):
            t = Trial(provider.client, layout)
            root = Path(
                ("rolling-peer-diagnostic-" if args.peer_http else "rolling-") + str(int(time.time()))
            )
            root.mkdir()
            print(root, flush=True)
            report = dict(
                scope="external HTTP via private OCI peer, no independent failover assertion",
                Q02="excluded" if args.peer_http else "unverified",
                samples=vars(args),
                timeout_ms=TIMEOUT,
                spec=SPEC,
                runs=[],
            )
            for i in range(args.rounds):
                baseline = run(t, root, "baseline", args.seconds, args.rate, i, peer_http=args.peer_http)
                report["spec"] = baseline["spec"]
                report["runs"].append(baseline)
                write(root / "report.json", report)
                current = run(t, root, "rolling", args.seconds, args.rate, i, peer_http=args.peer_http)
                compare(current["requests"], baseline["requests"])
                report["runs"].append(current)
                write(root / "report.json", report)
    finally:
        provider.close()


if __name__ == "__main__":
    main()
