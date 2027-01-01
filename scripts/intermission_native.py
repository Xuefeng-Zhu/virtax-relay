"""A single matched experiment. No implicit runs or connection to a remote cluster."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import asdict
from pathlib import Path

import virtax

from scripts.intermission_native_guest import CUT, LOW, MIB, TOTAL, URGENT
from scripts.intermission_native_sdk import (
    PACED_SOURCE,
    SDK,
    SOURCE,
    WINDOW_SOURCE,
    TestHost,
    check_host,
)
from scripts.resident_native import deadline, poll, require
from server.intermission_policy import Candidate, Resources, choose_victim
from server.provider import Pending, ReviewRequired

SLOT = Resources(cpu=1, mib=1024)
FREE = Resources(cpu=0, mib=0)
SLACK_MS = 2500
ARMS = ("fifo", "kill_restart", "hibernate_wake")
COMPARISON = ARMS + tuple("warm_" + name for name in ARMS)
STABILITY = tuple(
    name
    for group in range(3)
    for name in (f"control{group + 1:02}", *(f"fast{i + 1:02}" for i in range(group * 4, group * 4 + 4)))
)
THROUGHPUT = tuple(f"io{i:02}" for i in range(1, 13))
OVERLAP = tuple(f"pc{i:02}" for i in range(1, 13))
RESULT_TARGET_MS = 2500
IO_TARGET_MS = 2000
BALANCED_TARGET_MS = 500
# Williams order. Each combination occupies every position once, and every
# other combination precedes it exactly once within the four matched blocks.
BALANCED = tuple(
    f"{condition}{i:02}"
    for i, block in enumerate(
        (
            ("base", "early", "both", "direct"),
            ("early", "direct", "base", "both"),
            ("direct", "both", "early", "base"),
            ("both", "base", "direct", "early"),
        ),
        1,
    )
    for condition in block
)
PACED = tuple(
    f"{variant}{block:02}"
    for block, variants in enumerate(
        (
            ("direct", "meter", "mid", "late"),
            ("meter", "late", "direct", "mid"),
            ("late", "mid", "meter", "direct"),
            ("mid", "direct", "late", "meter"),
        ),
        1,
    )
    for variant in variants
)
WINDOW = tuple(
    f"{variant}{block:02}"
    for block, variants in enumerate(
        (
            ("meter", "plain", "near", "edge"),
            ("plain", "edge", "meter", "near"),
            ("edge", "near", "plain", "meter"),
            ("near", "meter", "edge", "plain"),
        ),
        1,
    )
    for variant in variants
)
# The fixed 1 MiB urgent fixture. These are also recomputed independently offline.
URGENT_INPUT = hashlib.sha256(hashlib.shake_256(b"intermission/urgent/0").digest(MIB)).hexdigest()
URGENT_OUTPUT = "7035f727a9533762b2a70e4bbe1c27ee9cc82ae68955c2cb0baeb711a5532c27"
STATE = ("processed_mib", "work_ns", "output_bytes", "output_sha256")
IDENTITY = ("pid", "incarnation", "input_sha256", "input_mib")
PUBLIC = {*STATE, *IDENTITY, "trial", "role", "seq", "nonce", "proof", "answer", "rss_bytes"}


def check_report(report, trial, job, target, previous=None, nonce=""):
    """Check the entire response before exporting guest data into the host journal."""
    r = report
    require(set(r) == PUBLIC and (r["trial"], r["role"]) == (trial, job), "foreign_report")
    for k in ("pid", "seq", "rss_bytes", "processed_mib", "work_ns", "output_bytes", "input_mib"):
        require(type(r[k]) is int and 0 <= r[k] < 2**63, "bad_counter")
    for k in ("incarnation", "input_sha256", "output_sha256", "proof", "answer"):
        require(
            re.fullmatch("[0-9a-f]{32}" if k == "incarnation" else "[0-9a-f]{64}", r[k]), "bad_digest"
        )
    require(r["pid"] > 0 and r["processed_mib"] == target and r["nonce"] == nonce, "wrong_challenge")
    size = LOW if job == "low" else URGENT
    require(r["input_mib"] == size and r["rss_bytes"] >= size * MIB, "resident_memory_unconfirmed")
    bound = b"".join(bytes.fromhex(r[k]) for k in ("nonce", "proof", "input_sha256", "output_sha256"))
    require(hashlib.sha256(bound).hexdigest() == r["answer"], "reply_digest_mismatch")
    if previous is None:
        require(
            target == r["seq"] == r["work_ns"] == r["output_bytes"] == 0
            and r["output_sha256"] == hashlib.sha256().hexdigest(),
            "dirty_start",
        )
    else:
        require(
            len(nonce) == 32
            and r["seq"] == previous["seq"] + 1
            and all(r[k] == previous[k] for k in IDENTITY)
            and hashlib.sha256(bytes.fromhex(r["proof"])).hexdigest() == previous["proof"],
            "continuity_lost",
        )
        if target == previous["processed_mib"]:
            require(all(r[k] == previous[k] for k in STATE), "progress_changed")
        else:
            require(
                target > previous["processed_mib"]
                and r["work_ns"] > previous["work_ns"]
                and r["output_bytes"] > previous["output_bytes"],
                "work_not_observed",
            )
    return r


def window_poll_seconds(role, prior, target, elapsed, marked):
    """Busy phases use sparse reads. Never gate demand on Point readiness."""
    if role == "urgent":
        return 0.006
    if prior == target:  # Full memory proof after wake, without new compression.
        return 0.045 if elapsed < 0.48 else 0.009
    if target == TOTAL:
        return 0.2 if elapsed < 4.25 else 0.022
    if elapsed < 1.25 and not marked:
        return 0.1
    # A tighter bound than the reference's 40 ms for both the milestone
    # and the complete 96 MiB reply. No delay is added after a full reply.
    return 0.016


def challenge(host, previous, target, *, fast=False, on_progress=None):
    nonce = os.urandom(16).hex()
    item = host.active
    message = dict(
        trial=host.trial,
        incarnation=previous["incarnation"],
        seq=previous["seq"] + 1,
        target=target,
        nonce=nonce,
    )
    host._event(
        "challenge",
        item,
        machine_id=item["machine_id"],
        request=message,
        **({"transport": "sdk_fs"} if fast else {}),
    )
    lost = False
    try:
        (host.deliver_fs if fast else host.deliver)(message)
    except (TimeoutError, virtax.Unavailable):
        lost = True
    except ReviewRequired as exc:
        if str(exc) != "Mailbox delivery unconfirmed":
            raise
        lost = True

    marker = None
    if on_progress is not None:
        require(
            fast and previous["role"] == "low" and message["seq"] == 1 and target == CUT,
            "unexpected_progress",
        )
        marker = dict(
            trial=host.trial,
            incarnation=previous["incarnation"],
            seq=1,
            nonce=nonce,
            processed_mib=item["progress_mark"],
            input_sha256=previous["input_sha256"],
        )
    seen = False

    def observe():
        nonlocal seen
        try:
            result = host.read_fs() if fast else host.read()
        except virtax.Conflict as exc:
            if seen and isinstance(exc.failure, virtax.WrongPhase):
                raise Pending("point_in_progress") from None
            raise
        if result == previous:
            require(not seen, "progress_regressed")
            raise Pending("waiting_for_challenge")
        if marker is not None and result == marker:
            require(
                type(result["seq"]) is int and type(result["processed_mib"]) is int,
                "invalid_progress",
            )
            if not seen:
                seen = True
                host._event("progress", item, machine_id=item["machine_id"], marker=result)
                # A progress report is only a trigger. Never treat it as a completed
                # challenge, nor repeat capture when another poll sees the same marker.
                try:
                    on_progress()
                except (Pending, virtax.Unavailable) as exc:
                    raise ReviewRequired("capture_unresolved") from exc
            raise Pending("waiting_for_final_reply")
        require(marker is None or seen, "missing_progress")
        return check_report(result, host.trial, previous["role"], target, previous, nonce)

    if fast:
        # A lost rename reply may already mean success. Only repeat observations.
        background = previous["role"] == "low"
        started = time.monotonic() if item.get("window") else None
        with deadline(60 if background else 10):
            while True:
                try:
                    report = observe()
                    break
                except (Pending, virtax.Unavailable):
                    # Avoid tight reads on the same single vCPU as the compressor.
                    busy = background and target > previous["processed_mib"]
                    if started is None:
                        time.sleep(0.04 if busy else 0.01)
                    else:
                        time.sleep(
                            window_poll_seconds(
                                previous["role"],
                                previous["processed_mib"],
                                target,
                                time.monotonic() - started,
                                seen,
                            )
                        )
    else:
        report = poll(observe, 60)
    if previous["role"] == "urgent":
        require(
            target == URGENT
            and report["input_sha256"] == URGENT_INPUT
            and report["output_sha256"] == URGENT_OUTPUT
            and report["output_bytes"] == 1048902,
            "wrong_urgent_result",
        )
    end = time.monotonic_ns()
    host._event("reply", item, report=report, observed_ns=end, lost_reply=lost)
    return report, end


def fresh(host, item, job, report):
    record = check_report(report, host.trial, job, 0)
    details = {"transport": "sdk_fs"} if "progress_mark" in item else {}
    if item.get("window"):
        details.update(startup="python_no_site", polling="bounded_backoff")
    host._event("initial", item, machine_id=item["machine_id"], report=record, **details)
    return record


def cold_report(host, before):
    report = host.read()
    if report == before:
        raise Pending("waiting_for_new_process")
    return report


def resume_low(host, low, before, restart, *, direct=False):
    start, end = host.power(low, "start" if restart else "wake")
    host.snapshot("resumed", low["machine_id"])
    current = before
    if restart:
        current = fresh(host, low, "low", poll(lambda: cold_report(host, before), 15))
        require(
            current["incarnation"] != before["incarnation"]
            and current["proof"] != before["proof"]
            and current["input_sha256"] == before["input_sha256"],
            "restart_not_proven",
        )
    resumed, _ = challenge(host, current, current["processed_mib"], fast=direct)
    final, low_end = challenge(host, resumed, TOTAL, fast=direct)
    host.power(low, "stop")
    return final, low_end, end - start


def park_standby(host, urgent):
    """Prepare a dedicated idle fixture. The first compression command comes after wake."""
    initial = fresh(host, urgent, "urgent", host.boot(urgent, "urgent"))
    host.power(urgent, "hibernate")
    host.snapshot("standby_ready")
    ready = time.monotonic_ns()
    host._event("standby_parked", urgent, machine_id=urgent["machine_id"], ready_ns=ready)
    return initial, ready


def arm(host, seed, name):
    balanced = name in BALANCED
    paced = name in PACED or name in WINDOW
    condition = name[:-2] if balanced or paced else None
    direct = paced or condition == "both"
    overlap = name in OVERLAP or condition in ("early", "both")
    measured_io = name in THROUGHPUT or overlap or balanced or paced
    repeated = name in STABILITY or measured_io
    require(repeated or name in COMPARISON, "unknown_arm")
    fast = measured_io or (repeated and name.startswith("fast"))
    policy = "hibernate_wake" if repeated else name.removeprefix("warm_")
    warm = policy != name
    low, urgent = (host.disk(name + "-" + job, seed) for job in ("low", "urgent"))
    if warm:
        urgent_initial, standby_ready = park_standby(host, urgent)
    ready = fresh(host, low, "low", host.boot(low, "low"))
    base = None
    if overlap:
        # Start preserving clean pages while the compressor continues its normal work.
        # Never condition demand on the Point becoming ready.
        base = host.preserve_base(low)
        host.confirm_responsive(base, ready, direct=direct)

    def on_progress():
        nonlocal base
        if condition in ("mid", "late", "near", "edge"):
            base = host.preserve_base(low)

    marked = condition in ("meter", "mid", "late", "plain", "near", "edge")
    before, _ = challenge(host, ready, CUT, fast=direct, on_progress=on_progress if marked else None)
    occupied = host.snapshot("at_barrier", low["machine_id"])
    arrival = time.monotonic_ns()
    candidate = Candidate(
        low["machine_id"], SLOT, before["work_ns"] * (TOTAL - CUT) // (CUT * 1_000_000), 1500, 1500
    )
    victim = choose_victim(SLOT, FREE, [candidate], slack_ms=SLACK_MS)
    host._event(
        "urgent_request",
        urgent,
        arm=name,
        arrival_ns=arrival,
        kind_of_limit="policy_cap",
        free=asdict(FREE),
        need=asdict(SLOT),
        candidate=asdict(candidate),
        slack_ms=SLACK_MS,
        policy_choice=victim and victim.run_id,
        provider_admission_attempted=False,
    )
    if base is not None:
        host.observe_base(base)
    if policy == "fifo":
        final, low_end = challenge(host, before, TOTAL)
    elif policy == "hibernate_wake":
        require(victim == candidate, "policy_declined_preemption")
    evict_start, evict_end = host.power(low, "hibernate" if policy == "hibernate_wake" else "stop")
    released = host.snapshot("slot_released", before_release=occupied)
    available = time.monotonic_ns()
    restart = policy == "kill_restart"
    try:
        if warm:
            dispatch, placement = host.power(urgent, "wake")
            host.snapshot("urgent_placed", urgent["machine_id"])
        else:
            urgent_initial = fresh(host, urgent, "urgent", host.boot(urgent, "urgent"))
            dispatch, placement = urgent["dispatch_ns"], urgent["placed_ns"]
    except (ReviewRequired, virtax.Exhausted):
        if (
            policy != "fifo"
            and urgent.get("refused")
            and "pending" not in urgent
            and "transition" not in urgent
            and (warm or "machine_id" not in urgent)
        ):
            # Definitive NoRoom only. A lost response, ambiguous inventory or insufficient
            # reserve may never authorize a competing placement.
            host.snapshot("urgent_refused")
            if warm:
                require(host._get(urgent, "machine").phase == "hibernated", "standby_not_parked")
            recovered, _, _ = resume_low(host, low, before, restart, direct=direct)
            host._event("low_completed_after_refusal", low, output_sha256=recovered["output_sha256"])
        raise
    result, urgent_end = challenge(host, urgent_initial, URGENT, fast=fast)
    host.power(urgent, "stop")
    host.snapshot("urgent_released")
    resume_ns, replayed = 0, 0
    if policy != "fifo":
        final, low_end, resume_ns = resume_low(host, low, before, restart, direct=direct)
        replayed = CUT if restart else 0
    completed = max(urgent_end, low_end)
    metrics = dict(
        arm=name,
        urgent_request_ns=arrival,
        low_request_ns=low["dispatch_ns"],
        urgent_dispatch_ns=dispatch,
        urgent_placement_ns=placement,
        urgent_result_ns=urgent_end,
        low_result_ns=low_end,
        replayed_mib=replayed,
        release=released["release"],
        release_request_ms=(evict_start - arrival) / 1e6,
        release_confirmed_ms=(available - arrival) / 1e6,
        urgent_dispatch_ms=(dispatch - arrival) / 1e6,
        urgent_placement_ms=(placement - arrival) / 1e6,
        urgent_result_ms=(urgent_end - arrival) / 1e6,
        both_after_request_ms=(completed - arrival) / 1e6,
        total_ms=(completed - low["dispatch_ns"]) / 1e6,
        release_transition_ms=(evict_end - evict_start) / 1e6,
        resume_ms=resume_ns / 1e6,
        placement_met_target=placement - arrival <= SLACK_MS * 1_000_000,
        low_sha256=final["output_sha256"],
        urgent_sha256=result["output_sha256"],
        low_input_sha256=final["input_sha256"],
        urgent_input_sha256=result["input_sha256"],
    )
    if warm:
        metrics.update(
            standby_request_ns=urgent["dispatch_ns"],
            standby_ready_ns=standby_ready,
            standby_prepare_ms=(standby_ready - urgent["dispatch_ns"]) / 1e6,
            total_including_standby_ms=(completed - urgent["dispatch_ns"]) / 1e6,
        )
    if repeated:
        limit = IO_TARGET_MS if measured_io else RESULT_TARGET_MS
        if balanced or paced:
            metrics["low_transport"] = "sdk_fs" if direct else "exec"
            limit = BALANCED_TARGET_MS
        metrics.update(
            transport="sdk_fs" if fast else "exec",
            result_met_target=urgent_end - arrival <= limit * 1_000_000,
        )
    host.release(urgent)
    host.release(low)
    if base is not None:
        host.verify_base(base)
        host.release(base)
    host.snapshot("arm_clean")
    host._event("arm_complete", **metrics)
    return metrics


def experiment(
    host,
    *,
    compare_standby=False,
    stability=False,
    throughput=False,
    overlap=False,
    balanced=False,
    paced=False,
    window=False,
):
    require(
        sum([compare_standby, stability, throughput, overlap, balanced, paced, window]) <= 1,
        "conflicting_modes",
    )
    order = COMPARISON if compare_standby else ARMS
    metadata = {}
    if paced or window:
        order = WINDOW if window else PACED
        metadata = dict(
            profile="gp3-500-window" if window else "gp3-500-paced",
            result_target_ms=BALANCED_TARGET_MS,
            paced_guest_sha256=hashlib.sha256(PACED_SOURCE.encode()).hexdigest(),
        )
        if window:
            metadata["window_guest_sha256"] = hashlib.sha256(WINDOW_SOURCE.encode()).hexdigest()
    elif balanced:
        order = BALANCED
        metadata = dict(profile="gp3-500-balanced", result_target_ms=BALANCED_TARGET_MS)
    elif throughput or overlap:
        # The requested profile is cross-checked against the provider record offline.
        order = OVERLAP if overlap else THROUGHPUT
        metadata = dict(
            profile="gp3-500-overlap" if overlap else "gp3-500", result_target_ms=IO_TARGET_MS
        )
    elif stability:
        order = STABILITY
        metadata = dict(result_target_ms=RESULT_TARGET_MS)
    host._event(
        "experiment",
        sdk=SDK,
        guest_sha256=hashlib.sha256(SOURCE.encode()).hexdigest(),
        order=order,
        cap=asdict(SLOT),
        low_mib=LOW,
        cut_mib=CUT,
        total_mib=TOTAL,
        urgent_mib=URGENT,
        **metadata,
    )
    seed = host.disk("seed")
    metrics = [arm(host, seed, name) for name in order]
    for key in ("low_sha256", "urgent_sha256", "low_input_sha256", "urgent_input_sha256"):
        require(len({m[key] for m in metrics}) == 1, "unmatched_outputs")
    host._event("matched", arms=len(metrics))
    return metrics


def reason(exc):
    if isinstance(exc, ReviewRequired) and re.fullmatch("[a-z0-9_]+", str(exc)):
        return str(exc)
    return type(exc.failure).__name__ if isinstance(exc, virtax.VirtaxError) else type(exc).__name__


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("preflight", help="Read-only host and cluster readiness")
    run = sub.add_parser(
        "run", help="Create, test and release only this experiment's VMs", allow_abbrev=False
    )
    run.add_argument("--confirm-installation", required=True)
    run.add_argument("--output", type=Path, required=True)
    modes = run.add_mutually_exclusive_group()
    modes.add_argument(
        "--window",
        action="store_true",
        help="16 matched runs with prior and current on-demand controls and 82/84 MiB Point triggers",
    )
    modes.add_argument(
        "--paced",
        action="store_true",
        help="16 matched runs with two on-demand controls and Points triggered at 64 or 72 MiB",
    )
    modes.add_argument(
        "--balanced",
        action="store_true",
        help="16 matched runs of early Point and background mailbox combinations on gp3-500 (500 ms first result)",
    )
    modes.add_argument(
        "--overlap",
        action="store_true",
        help="Same 12-run gp3-500 trial with an asynchronous Point before background compression",
    )
    modes.add_argument(
        "--throughput",
        action="store_true",
        help="Measure 12 warm SDK filesystem runs on an existing single NVMe gp3 host provisioned at 500 MiB/s (2 s result target)",
    )
    modes.add_argument(
        "--stability",
        action="store_true",
        help="Repeat warm hibernate/wake with 12 SDK filesystem trials and 3 exec controls",
    )
    modes.add_argument(
        "--compare-standby",
        action="store_true",
        help="Also measure all three policies with one pre-booted, hibernated urgent fixture per arm",
    )
    args = parser.parse_args(argv)
    out = None
    host = None
    code = 2
    response = dict(status="blocked", action=args.action)

    def emit(event):
        if out is not None:
            out.write(
                json.dumps(dict(event, monotonic_ns=time.monotonic_ns(), unix_ns=time.time_ns())) + "\n"
            )
            out.flush()
            os.fsync(out.fileno())

    try:
        check_host()
        with Path(__file__).open() as lock:
            if args.action == "run":
                require(
                    args.confirm_installation == os.getenv("RELAY_ONE_SERVER_ID"), "wrong_installation"
                )
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                out = os.fdopen(fd, "w")
            host = TestHost(emit)
            try:
                info = host.snapshot("preflight")
                if args.action == "preflight":
                    response.update(status="ready", sdk=SDK, observations=info)
                else:
                    response.update(status="incomplete", trial=host.trial)
                    code = 3
                    with deadline(900):
                        metrics = experiment(
                            host,
                            compare_standby=args.compare_standby,
                            stability=args.stability,
                            throughput=args.throughput,
                            overlap=args.overlap,
                            balanced=args.balanced,
                            paced=args.paced,
                            window=args.window,
                        )
                    response.update(arms=metrics)
            finally:
                try:
                    host.close()
                except BaseException:
                    code = 4
                    response.update(status="manual_review")
                    raise
            if args.action == "run":
                emit(dict(kind="complete", trial=host.trial))
                response.update(status="complete")
            code = 0
    except (Exception, KeyboardInterrupt) as exc:
        response["reason"] = reason(exc)
    finally:
        if out:
            out.close()
    print(json.dumps(response))
    return code


if __name__ == "__main__":
    sys.exit(main())
