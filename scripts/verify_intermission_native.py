"""Check an Intermission journal or three-batch series offline without the guest or SDK.

This verifies internal consistency under the one-slot policy cap. A journal does
not authenticate a host or show a capacity refusal by the provider.
"""

import argparse
import hashlib
import json
import math
import re
import sys
import zlib
from datetime import datetime
from functools import cache
from pathlib import Path
from statistics import median

GUEST = Path(__file__).resolve().with_name("intermission_native_guest.py")
GUEST_V1 = GUEST.parents[1] / "results/intermission-balanced/guest-v1.py"
GUEST_V2 = GUEST.parents[1] / "results/intermission-paced/guest-v2.py"
DEFAULT = GUEST.parents[1] / "results/intermission-native/trial.jsonl"
ARMS = ["fifo", "kill_restart", "hibernate_wake"]
COMPARISON = ARMS + ["warm_" + name for name in ARMS]
STABILITY = (
    "control01 fast01 fast02 fast03 fast04 "
    "control02 fast05 fast06 fast07 fast08 "
    "control03 fast09 fast10 fast11 fast12"
).split()
RESULT_TARGET_MS = 2500
THROUGHPUT = [f"io{n:02}" for n in range(1, 13)]
OVERLAP = [f"pc{n:02}" for n in range(1, 13)]
BALANCED = (
    "base01 early01 both01 direct01 "
    "early02 direct02 base02 both02 "
    "direct03 both03 early03 base03 "
    "both04 base04 direct04 early04"
).split()
PACED = (
    "direct01 meter01 mid01 late01 "
    "meter02 late02 direct02 mid02 "
    "late03 mid03 meter03 direct03 "
    "mid04 direct04 late04 meter04"
).split()
WINDOW = (
    "meter01 plain01 near01 edge01 "
    "plain02 edge02 meter02 near02 "
    "edge03 near03 plain03 meter03 "
    "near04 meter04 edge04 plain04"
).split()
SERIES = {"balanced": BALANCED, "paced": PACED, "window": WINDOW}
IO_MODES = (THROUGHPUT, OVERLAP, *SERIES.values())
MID, LATE = 64, 72
WINDOW_MARKS = {"plain": 84, "near": 82, "edge": 84}
IO_TARGET_MS = 2000
BALANCED_TARGET_MS = 500
MIB, GIB = 1 << 20, 1 << 30
LOW, CUT, TOTAL, URGENT = 192, 96, 384, 1
SLOT = dict(cpu=1, mib=1024)
SLACK = 2500
HEX = "[0-9a-f]{32}"
CLOCK = "monotonic_ns"


def check(ok, error):
    if not ok:
        raise ValueError(error)


def equal(a, b):
    def encoded(x):
        return json.dumps(x, sort_keys=True, allow_nan=False)

    check(encoded(a) == encoded(b), "Inconsistent evidence")


def counter(value, minimum=0):
    check(type(value) is int and minimum <= value < 2**63, "Invalid counter")
    return value


def digest(value):
    return hashlib.sha256(value).hexdigest()


def distribution(samples, divisor):
    values = sorted(samples)
    return dict(
        min=values[0] / divisor,
        median=median(values) / divisor,
        p95=values[math.ceil(0.95 * len(values)) - 1] / divisor,
        max=values[-1] / divisor,
    )


def latency_summary(arms):
    stats = {"count": len(arms)}
    for metric in ("result", "placement"):
        late = [a["arm"] for a in arms if not a[f"{metric}_met_target"]]
        ns = (a[f"urgent_{metric}_ns"] - a["urgent_request_ns"] for a in arms)
        stats[f"late_{metric}_arms"] = late
        stats[f"{metric}_successes"] = len(arms) - len(late)
        stats[f"{metric}_ms"] = distribution(ns, 1e6)
    return stats


def stability_summary(arms):
    """Report every verified arm, including misses. Aggregate in ns before conversion."""
    summary = dict(
        result_target_ms=RESULT_TARGET_MS,
        placement_target_ms=SLACK,
        p95_method="nearest_rank",
        boundary="Observed samples only. No performance guarantee.",
    )
    for transport in ("sdk_fs", "exec"):
        summary[transport] = latency_summary([a for a in arms if a["transport"] == transport])
    return summary


def io_summary(arms, io):
    check(len(io) == len(arms), "Missing hibernation measurements")
    sectors = (e["io_after"]["written_sectors"] - e["io_before"]["written_sectors"] for e in io)
    return dict(
        **latency_summary(arms),
        hibernate_ms=distribution((e["end_ns"] - e["start_ns"] for e in io), 1e6),
        written_mib=distribution(sectors, MIB // 512),
    )


def throughput_summary(arms, io, profile):
    mode = profile.removeprefix("gp3-500-")
    summary = dict(
        profile=profile,
        transport="sdk_fs",
        result_target_ms=BALANCED_TARGET_MS if mode in SERIES else IO_TARGET_MS,
        placement_target_ms=SLACK,
        p95_method="nearest_rank",
        boundary="Host device counters include unrelated writes. No per-VM attribution or performance guarantee.",
    )
    if mode not in SERIES:
        return {**io_summary(arms, io), **summary}
    by_role = {e["role"]: e for e in io}
    check(len(by_role) == len(arms), "Incomplete balanced measurements")
    durations, on_time = {}, {}
    variants, references = {
        "balanced": (("base", "early", "direct", "both"), ("base", "early", "direct")),
        "paced": (("direct", "meter", "mid", "late"), ("direct", "meter")),
        "window": (("meter", "plain", "near", "edge"), ("meter", "plain")),
    }[mode]
    for variant in variants:
        # Series names include a batch prefix. Match by that prefix and round
        # number because the four variants run in a different order each round.
        group = [a for a in arms if a["arm"].split("/")[-1][:-2] == variant]
        stats = io_summary(group, [by_role[a["arm"] + "-low"] for a in group])
        by_pair = {(a["arm"].rpartition("/")[0], a["arm"][-2:]): a for a in group}
        on_time[variant] = {pair for pair, a in by_pair.items() if a["result_met_target"]}
        elapsed = {
            pair: max(a["low_result_ns"], a["urgent_result_ns"]) - a["standby_request_ns"]
            for pair, a in by_pair.items()
        }
        durations[variant] = elapsed
        stats["before_demand_ms"] = distribution(
            (a["urgent_request_ns"] - a["standby_request_ns"] for a in group), 1e6
        )
        stats["after_urgent_result_ms"] = distribution(
            (a["low_result_ns"] - a["urgent_result_ns"] for a in group), 1e6
        )
        stats["total_including_standby_ms"] = distribution(elapsed.values(), 1e6)
        summary[variant] = stats
    for variant, elapsed in durations.items():
        comparison = {}
        for reference in references:
            other = durations[reference]
            equal(sorted(elapsed), sorted(other))
            paired = [time - other[pair] for pair, time in elapsed.items()]
            comparison[reference] = dict(
                median_delta_ms=(median(elapsed.values()) - median(other.values())) / 1e6,
                paired_median_delta_ms=median(paired) / 1e6,
                pairs_faster=sum(d < 0 for d in paired),
                pairs=len(paired),
            )
            if mode == "window":
                comparison[reference]["simultaneous_wins"] = sum(
                    elapsed[pair] < other[pair] for pair in on_time[variant]
                )
        summary[variant]["total_including_standby_vs"] = comparison
    return summary


@cache
def streams(role, size, limit, cut):
    """Regenerate just one MiB at a time. Keep the unflushed digest at the barrier."""
    source = hashlib.sha256()
    encoder = zlib.compressobj(1)
    output = hashlib.sha256()
    length = 0
    results = {0: (0, output.hexdigest())}
    for n in range(limit):
        block = hashlib.shake_256(f"intermission/{role}/{n % size}".encode()).digest(MIB)
        if n < size:
            source.update(block)
        data = encoder.compress(block)
        if n + 1 == limit:
            data += encoder.flush()
        length += len(data)
        output.update(data)
        if n + 1 in (cut, limit):
            results[n + 1] = (length, output.hexdigest())
    return source.hexdigest(), results


class Journal:
    def __init__(self, events):
        self.rows = events
        self.pos = 0
        self.trial = events[0]["trial"]
        check(re.fullmatch("intermission-" + HEX, self.trial), "Invalid trial identifier")
        self.worker = events[0]["worker_id"]
        self.used = set()
        self.labels = {}
        self.disks = {}
        self.vms = {}
        self.phases = {}
        self.io = []
        self.lost = self.recovered = 0
        self.arch = None

    def unique(self, key, pattern=r"[A-Za-z0-9._-]{1,128}"):
        check(re.fullmatch(pattern, key) and key not in self.used, "Repeated or invalid identifier")
        self.used.add(key)
        return key

    def take(self, kind, role=None, fields="", **expected):
        row = self.rows[self.pos]
        self.pos += 1
        expected.update(kind=kind, trial=self.trial)
        if role:
            expected.update(role=role, operation_id=self.labels[role])
        names = set(fields.split())
        check(row.keys() == expected.keys() | names | {CLOCK, "unix_ns"}, "Unexpected event fields")
        equal({k: row[k] for k in expected}, expected)
        for key in (CLOCK, "unix_ns"):
            t = counter(row[key], 1)
            check(self.pos == 1 or t > self.rows[self.pos - 2][key], "Clock regression")
        for key in ("lost_reply", "recovered"):
            if key in row:
                check(type(row[key]) is bool, "Invalid outcome flag")
        self.lost += row.get("lost_reply", False)
        self.recovered += row.get("recovered", False)
        return row

    def sample(self, stage):
        # Retry observations may lag the settled placement. The final
        # accounting sample must agree before moving on to any operation.
        machines = [
            dict(machine_id=mid, phase=phase, worker_id=self.worker if phase == "running" else None)
            for mid, phase in self.phases.items()
        ]
        placed = [m["machine_id"] for m in machines if m["worker_id"]]
        check(len(placed) <= 1 and isinstance(self.worker, str) and self.worker, "Conflicting placement")
        while True:
            e = self.take(
                "sample",
                fields="node host pool_available_bytes cpus machines",
                worker_id=self.worker,
                stage=stage,
                placed=placed,
            )
            equal(
                sorted(e["machines"], key=lambda m: m["machine_id"]),
                sorted(machines, key=lambda m: m["machine_id"]),
            )
            node, host = e["node"], e["host"]
            base = self.rows[0]
            keys = "MemAvailable MemTotal MemFree Cached SwapFree oom_kill pswpin pswpout pgmajfault"
            check(host.keys() == set(keys.split()), "Invalid host counters")
            for value in host.values():
                counter(value)
            required = {"memory_total", "memory_in_use", "memory_given", "disk", "disk_used"}
            optional = {"memory_reclaimable", "memory_put_away", "put_away_room", "pool_free"}
            check(node.keys() == required | optional | {"overcommit"}, "Invalid worker counters")
            for k in required | optional:
                if k in required or node[k] is not None:
                    counter(node[k])
            limit = node["overcommit"]
            check(
                limit in (None, "disabled")
                or (type(limit) in (int, float) and math.isfinite(limit) and limit >= 0),
                "Invalid overcommit setting",
            )
            for k in ("MemTotal", "oom_kill", "pswpout"):
                equal(host[k], base["host"][k])
            equal(counter(e["cpus"], 2), base["cpus"])
            reserve = (2 if placed else 3) * GIB
            check(
                host["MemTotal"] >= 6 * GIB
                and reserve <= host["MemAvailable"] <= host["MemTotal"]
                and node["memory_total"] - node["memory_in_use"] >= reserve
                and node["disk"] - node["disk_used"] >= 3 * GIB
                and counter(e["pool_available_bytes"]) >= 3 * GIB,
                "Host headroom",
            )
            nxt = self.rows[self.pos]
            if nxt.get("kind") != "sample" or nxt.get("stage") != stage:
                break
        equal(node["memory_given"], len(placed) * GIB)
        return e

    def allocate(self, role, resource):
        if resource in ("disk", "point"):
            self.labels[role] = self.unique(self.rows[self.pos]["operation_id"], "op_" + HEX)
        start = self.take("allocation_intent", role, resource=resource)
        field = resource + "_id"
        end = self.take("allocated", role, field + " recovered", resource=resource)
        prefix = {"machine": "mch_", "disk": "dsk_", "point": "pnt_"}[resource]
        return self.unique(end[field], prefix + "[A-Za-z0-9_-]{1,64}"), start, end

    def disk(self, role):
        self.sample("before_disk")
        disk, _, _ = self.allocate(role, "disk")
        ready = self.take(
            "disk_ready",
            role,
            "architecture",
            disk_id=disk,
            copied_from=self.disks.get("seed"),
            image="docker.io/library/python:3.12-slim",
        )
        self.arch = self.arch or ready["architecture"]
        check(
            isinstance(self.arch, str) and self.arch == ready["architecture"] and self.arch,
            "Image changed",
        )
        self.disks[role] = disk

    def boot(self, role, **initial_fields):
        job = role.split("-")[-1]
        self.sample("before_" + job)
        mid, start, end = self.allocate(role, "machine")
        self.vms[role] = mid
        self.phases[mid] = "running"
        run = self.take("running", role, "dispatch_ns placed_ns", machine_id=mid, worker_id=self.worker)
        check(
            start[CLOCK]
            <= counter(run["dispatch_ns"])
            < end[CLOCK]
            <= counter(run["placed_ns"])
            <= run[CLOCK],
            "Launch timing",
        )
        self.sample(job + "_placed")
        return run, self.initial(role, **initial_fields)

    def capture(self, role, low):
        point, _, allocated = self.allocate(role, "point")
        binding = dict(point_id=point, machine_id=self.vms[low])
        ready = self.take("capture_returned", role, "ready_at_answer", **binding)["ready_at_answer"]
        check(ready is None if allocated["recovered"] else type(ready) is bool, "Invalid capture reply")
        return binding, ready

    def observe_io(self, intent, event):
        previous = self.io[-1]["io_after"] if self.io else None
        for sample in (event["io_before"], event["io_after"]):
            check(
                sample.keys() == {"device", CLOCK, "read_sectors", "written_sectors"},
                "Invalid device sample",
            )
            check(re.fullmatch(r"nvme[0-9]+n[0-9]+", sample["device"]), "Invalid NVMe device")
            if previous:
                equal(sample["device"], previous["device"])
            for key in ("read_sectors", "written_sectors"):
                counter(sample[key], previous[key] if previous else 0)
            previous = sample
        check(
            intent[CLOCK] <= counter(event["io_before"][CLOCK]) <= event["start_ns"]
            and event["end_ns"] <= counter(event["io_after"][CLOCK]) <= event[CLOCK],
            "Device readings must bracket hibernation",
        )
        self.io.append(event)

    def power(self, role, action, *, measure_io=False):
        mid = self.vms[role]
        old, new = {
            "stop": ("running", "stopped"),
            "start": ("stopped", "running"),
            "hibernate": ("running", "hibernated"),
            "wake": ("hibernated", "running"),
        }[action]
        check(self.phases[mid] == old, "Invalid phase")
        intent = self.take("power_intent", role, action=action, machine_id=mid)
        event = self.take(
            "power_verified",
            role,
            "start_ns end_ns lost_reply" + (" io_before io_after" if measure_io else ""),
            action=action,
            machine_id=mid,
            phase=new,
            worker_id=self.worker if new == "running" else None,
        )
        start, end = counter(event["start_ns"]), counter(event["end_ns"])
        check(intent[CLOCK] <= start < end <= event[CLOCK], "Invalid power timing")
        if measure_io:
            self.observe_io(intent, event)
        self.phases[mid] = new
        return start, end

    def remove(self, role):
        if role != "seed":
            mid = self.vms.pop(role)
            check(self.phases.pop(mid) == "stopped", "Unsafe removal")
            self.delete(role, "machine", mid)
        self.delete(role, "disk", self.disks.pop(role))

    def delete(self, role, kind, key):
        self.take("delete_intent", role, resource=kind, resource_id=key)
        self.take("removed", role, "lost_reply", resource=kind, resource_id=key)

    def report(self, role, r, target, nonce="", prior=None):
        job = role.split("-")[-1]
        size, limit = (LOW, TOTAL) if job == "low" else (URGENT, URGENT)
        memory, outputs = streams(job, size, limit, CUT)
        length, output = outputs[target]
        proof = self.unique(r["proof"], "[0-9a-f]{64}")
        answer = digest(bytes.fromhex(nonce + proof + memory + output))
        rss = counter(r["rss_bytes"], size * MIB)
        check(rss <= GIB, "Impossible resident size")
        if prior is None:
            pid = counter(r["pid"], 1)
            inc = self.unique(r["incarnation"], HEX)
            seq = work = 0
        else:
            pid, inc, seq = prior["pid"], prior["incarnation"], prior["seq"] + 1
            equal(digest(bytes.fromhex(proof)), prior["proof"])
            work = prior["work_ns"]
            if target > prior["processed_mib"]:
                work = counter(r["work_ns"], work + 1)
        equal(
            r,
            dict(
                trial=self.trial,
                role=job,
                pid=pid,
                incarnation=inc,
                seq=seq,
                nonce=nonce,
                proof=proof,
                answer=answer,
                rss_bytes=rss,
                input_mib=size,
                input_sha256=memory,
                processed_mib=target,
                work_ns=work,
                output_bytes=length,
                output_sha256=output,
            ),
        )
        return r

    def initial(self, role, **extra):
        row = self.take("initial", role, "report", machine_id=self.vms[role], **extra)
        return self.report(role, row["report"], 0)

    def prompt(self, role, prior, target, *, sdk_fs):
        extra = {"transport": "sdk_fs"} if sdk_fs else {}
        prompt = self.take("challenge", role, "request", machine_id=self.vms[role], **extra)
        nonce = self.unique(prompt["request"]["nonce"], HEX)
        equal(
            prompt["request"],
            dict(
                trial=self.trial,
                incarnation=prior["incarnation"],
                seq=prior["seq"] + 1,
                target=target,
                nonce=nonce,
            ),
        )
        return prompt

    def reply(self, role, prior, prompt):
        request = prompt["request"]
        last = self.rows[self.pos - 1][CLOCK]
        row = self.take("reply", role, "report observed_ns lost_reply")
        observed = counter(row["observed_ns"])
        check(last < observed <= row[CLOCK], "Reply timing")
        r = self.report(role, row["report"], request["target"], request["nonce"], prior)
        check(r["work_ns"] - prior["work_ns"] <= observed - prompt[CLOCK], "Unobserved work interval")
        return r, observed

    def challenge(self, role, prior, target, *, sdk_fs=False):
        return self.reply(role, prior, self.prompt(role, prior, target, sdk_fs=sdk_fs))

    def release(self, low, before):
        start = self.rows[self.pos - 1][CLOCK]
        first = self.rows[self.pos][CLOCK]
        last = self.sample("slot_released")
        event = self.take(
            "release_observations",
            fields="observation_ms delta_bytes physical_memory_evidence",
            machine_id=self.vms[low],
        )
        ms = event["observation_ms"]
        check(
            type(ms) is float and (last[CLOCK] - first) / 1e6 <= ms <= (event[CLOCK] - start) / 1e6,
            "Release observation outside power and handoff",
        )
        delta = {k: last["node"][k] - before["node"][k] for k in ("memory_given", "memory_in_use")}
        delta["MemAvailable"] = last["host"]["MemAvailable"] - before["host"]["MemAvailable"]
        equal(delta, event["delta_bytes"])
        aligned = (
            delta["memory_given"] == -GIB and delta["memory_in_use"] < 0 and delta["MemAvailable"] > 0
        )
        evidence = "aligned_observations" if aligned else "inconclusive"
        equal(event["physical_memory_evidence"], evidence)
        return dict(delta_bytes=delta, physical_memory_evidence=evidence, observation_ms=ms)

    def arm(self, name):
        # Each crossover retains the prior control's exact startup and challenge protocol.
        variant = name[:-2]
        marks = {"meter": MID, "mid": MID, "late": LATE, **WINDOW_MARKS}
        marked = variant in marks
        balanced = name in BALANCED or marked
        low_fs = marked or (balanced and variant in ("direct", "both"))
        early = name in OVERLAP or (balanced and variant in ("early", "both"))
        overlap = early or variant in ("mid", "late", "near", "edge")
        initial_fields = {"transport": "sdk_fs"} if marked else {}
        if variant in WINDOW_MARKS:
            initial_fields.update(startup="python_no_site", polling="bounded_backoff")
        throughput = balanced or overlap or name in THROUGHPUT
        repeated = throughput or name in STABILITY
        sdk_fs = throughput or name.startswith("fast")
        policy = "hibernate_wake" if repeated else name.removeprefix("warm_")
        warm = policy != name
        low, urgent = name + "-low", name + "-urgent"
        self.disk(low)
        self.disk(urgent)
        if warm:
            staged, first = self.boot(urgent, **initial_fields)
            self.power(urgent, "hibernate")
            idle = self.sample("standby_ready")
            parked = self.take("standby_parked", urgent, "ready_ns", machine_id=self.vms[urgent])
            ready = counter(parked["ready_ns"])
            check(idle[CLOCK] <= ready <= parked[CLOCK], "Invalid standby time")
        start, initial = self.boot(low, **initial_fields)
        base = name + "-base"
        if early:
            binding, captured_ready = self.capture(base, low)
            extra = {"transport": "sdk_fs"} if low_fs else {}
            probe = self.take(
                "base_responsive", base, "phase_conflicts", report=initial, **binding, **extra
            )
            counter(probe["phase_conflicts"])
        prompt = self.prompt(low, initial, CUT, sdk_fs=low_fs)
        if marked:
            marker = dict(
                trial=self.trial,
                incarnation=initial["incarnation"],
                seq=1,
                nonce=prompt["request"]["nonce"],
                processed_mib=marks[variant],
                input_sha256=initial["input_sha256"],
            )
            self.take("progress", low, machine_id=self.vms[low], marker=marker)
            if overlap:
                binding, captured_ready = self.capture(base, low)
        before, _ = self.reply(low, initial, prompt)
        barrier = self.sample("at_barrier")
        remaining = before["work_ns"] * (TOTAL - CUT) // (CUT * 1_000_000)
        selected = remaining > max(SLACK, 3000)
        candidate = dict(
            run_id=self.vms[low],
            size=SLOT,
            remaining_ms=remaining,
            sleep_ms=1500,
            wake_ms=1500,
            lost_ms=0,
            interruptions=0,
        )
        event = self.take(
            "urgent_request",
            urgent,
            "arrival_ns",
            arm=name,
            kind_of_limit="policy_cap",
            need=SLOT,
            free=dict(cpu=0, mib=0),
            slack_ms=SLACK,
            candidate=candidate,
            provider_admission_attempted=False,
            policy_choice=self.vms[low] if selected else None,
        )
        arrival = counter(event["arrival_ns"])
        check(barrier[CLOCK] <= arrival <= event[CLOCK], "Invalid request time")
        if overlap:
            ready_now = self.take("base_observed", base, "ready", **binding)["ready"]
            check(
                type(ready_now) is bool and (ready_now or not captured_ready), "Invalid Point readiness"
            )
        fifo, restart = policy == "fifo", policy == "kill_restart"
        if fifo:
            final, low_end = self.challenge(low, before, TOTAL)
        if not fifo and not restart:
            check(selected, "Preemption policy declined")
        evict, freed = self.power(low, "stop" if fifo or restart else "hibernate", measure_io=throughput)
        release = self.release(low, barrier)
        # The experiment logs only an elapsed value for this internal timestamp.
        # Bound it between the independent observation and the next provider event.
        earliest, latest = self.rows[self.pos - 1][CLOCK], self.rows[self.pos][CLOCK]
        if warm:
            dispatch, placement = self.power(urgent, "wake")
            self.sample("urgent_placed")
        else:
            placed, first = self.boot(urgent)
            dispatch, placement = placed["dispatch_ns"], placed["placed_ns"]
        result, urgent_end = self.challenge(urgent, first, URGENT, sdk_fs=sdk_fs)
        self.power(urgent, "stop")
        self.sample("urgent_released")
        resume = 0
        if not fifo:
            a, b = self.power(low, "start" if restart else "wake")
            resume = b - a
            self.sample("resumed")
            current = self.initial(low) if restart else before
            same, _ = self.challenge(low, current, 0 if restart else CUT, sdk_fs=low_fs)
            final, low_end = self.challenge(low, same, TOTAL, sdk_fs=low_fs)
            self.power(low, "stop")
        self.remove(urgent)
        self.remove(low)
        if overlap:
            verified = self.take("base_verified", base, "frozen_boot", ready=True, **binding)
            self.unique(verified["frozen_boot"], "dsk_[A-Za-z0-9_-]{1,64}")
            self.delete(base, "point", binding["point_id"])
        self.sample("arm_clean")
        confirmed = self.rows[self.pos]["release_confirmed_ms"]
        check(
            type(confirmed) is float
            and (earliest - arrival) / 1e6 <= confirmed <= (latest - arrival) / 1e6,
            "Unconfirmed release time",
        )
        end = max(urgent_end, low_end)
        metrics = dict(
            arm=name,
            low_request_ns=start["dispatch_ns"],
            urgent_request_ns=arrival,
            urgent_dispatch_ns=dispatch,
            urgent_placement_ns=placement,
            urgent_result_ns=urgent_end,
            low_result_ns=low_end,
            replayed_mib=CUT if restart else 0,
            release=release,
            release_request_ms=(evict - arrival) / 1e6,
            release_confirmed_ms=confirmed,
            urgent_dispatch_ms=(dispatch - arrival) / 1e6,
            urgent_placement_ms=(placement - arrival) / 1e6,
            urgent_result_ms=(urgent_end - arrival) / 1e6,
            both_after_request_ms=(end - arrival) / 1e6,
            total_ms=(end - start["dispatch_ns"]) / 1e6,
            release_transition_ms=(freed - evict) / 1e6,
            resume_ms=resume / 1e6,
            placement_met_target=placement - arrival <= SLACK * 1_000_000,
            low_sha256=final["output_sha256"],
            urgent_sha256=result["output_sha256"],
            low_input_sha256=final["input_sha256"],
            urgent_input_sha256=result["input_sha256"],
        )
        if warm:
            request = staged["dispatch_ns"]
            metrics.update(
                standby_request_ns=request,
                standby_ready_ns=ready,
                standby_prepare_ms=(ready - request) / 1e6,
                total_including_standby_ms=(end - request) / 1e6,
            )
        if repeated:
            target = IO_TARGET_MS if throughput else RESULT_TARGET_MS
            if balanced:
                target = BALANCED_TARGET_MS
                metrics["low_transport"] = "sdk_fs" if low_fs else "exec"
            metrics.update(
                transport="sdk_fs" if sdk_fs else "exec",
                result_met_target=urgent_end - arrival <= target * 1_000_000,
            )
        self.take("arm_complete", **metrics)
        return metrics

    def verify(self):
        self.sample("preflight")
        order = list(self.rows[self.pos]["order"])
        check(order in (ARMS, COMPARISON, STABILITY, *IO_MODES), "Invalid arm order")
        extra = {"result_target_ms": RESULT_TARGET_MS} if order == STABILITY else {}
        mode = next((k for k, sequence in SERIES.items() if sequence == order), None)
        if mode:
            extra = dict(result_target_ms=BALANCED_TARGET_MS, profile=f"gp3-500-{mode}")
            if mode in ("paced", "window"):
                extra["paced_guest_sha256"] = digest(GUEST_V2.read_bytes())
            if mode == "window":
                extra["window_guest_sha256"] = digest(GUEST.read_bytes())
        elif order in (THROUGHPUT, OVERLAP):
            profile = "gp3-500-overlap" if order == OVERLAP else "gp3-500"
            extra = {"result_target_ms": IO_TARGET_MS, "profile": profile}
        self.take(
            "experiment",
            order=order,
            sdk="0.1.25",
            guest_sha256=digest(GUEST_V1.read_bytes()),
            cap=SLOT,
            low_mib=LOW,
            cut_mib=CUT,
            total_mib=TOTAL,
            urgent_mib=URGENT,
            **extra,
        )
        self.disk("seed")
        arms = [self.arm(name) for name in order]
        self.take("matched", arms=len(order))
        self.remove("seed")
        self.sample("after_cleanup")
        self.take("cleanup", issues=[], remaining=dict(machine=[], disk=[], point=[]), verified=True)
        self.take("complete")
        check(
            self.pos == len(self.rows) and not self.disks and not self.vms,
            "Trailing events or resources",
        )
        report = dict(
            verified=True,
            trial=self.trial,
            arms=arms,
            cleanup_verified=True,
            recovered_allocations=self.recovered,
            lost_replies=self.lost,
            kind_of_limit="policy_cap",
            provider_admission_attempted=False,
            bounded_timings=["release_confirmed_ms", "release.observation_ms"],
            boundary="Unsigned journal consistency under a policy cap. No provider refusal was tested.",
        )
        if order == STABILITY:
            report["stability"] = stability_summary(arms)
        elif order in IO_MODES:
            report[mode or "throughput"] = throughput_summary(arms, self.io, extra["profile"])
        return report


def verify(events):
    try:
        return Journal(events).verify()
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError):
        raise ValueError("Malformed Intermission evidence") from None


def unique_fields(items):
    row = dict(items)
    check(len(items) == len(row), "Duplicate field")
    return row


def finite(value):
    x = float(value)
    check(math.isfinite(x), "Invalid numeric value")
    return x


def load(path=DEFAULT):
    path = Path(path)
    check(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= 16_000_000, "Invalid journal"
    )
    return [
        json.loads(line, object_pairs_hook=unique_fields, parse_float=finite, parse_constant=finite)
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def verify_bundle(directory, events, report):
    """Tie the archived journal to the host summary, teardown and gross cost estimate."""

    def read(name):
        path = directory / name
        check(path.is_file() and not path.is_symlink(), "Missing side record")
        return json.loads(path.read_bytes(), object_pairs_hook=unique_fields, parse_constant=finite)

    def stamp(text):
        dt = datetime.fromisoformat(text)
        check(dt.tzinfo is not None, "Missing timezone")
        return dt.timestamp()

    equal(
        read("summary.json"),
        dict(status="complete", action="run", trial=report["trial"], arms=report["arms"]),
    )
    equal(read("inventory.json"), dict(machines=0, points=0, writable=0, frozen=0))
    for name in ("read1.json", "read2.json"):
        data = read(name)
        equal([data["action"], data["status"], data["sdk"]], ["preflight", "ready", "0.1.25"])
        obs = data["observations"]
        equal(
            [obs["worker_id"], obs["node"]["memory_given"], obs["placed"], obs["machines"]],
            [events[0]["worker_id"], 0, [], []],
        )

    ec2, after = read("ec2.json"), read("recheck.json")
    equal(
        ec2["remaining"], dict(volumes=0, interfaces=0, nonterminated=0, security_groups=0, key_pairs=0)
    )
    equal(after["by_tag_and_id"], {"network-interfaces": 0, "volumes": 0, "security-groups": 0})
    equal(
        [
            after["state"],
            after["instance_address_detached"],
            after["tagged_addresses"],
            after["tagged_key_pairs"],
        ],
        ["terminated", True, 0, 0],
    )
    equal(
        [
            ec2["count"],
            ec2["states"],
            ec2["instance_type"],
            ec2["volume"],
            ec2["ipv4_count"],
            ec2["release"],
        ],
        [1, ["terminated"], "c7i.xlarge", "80 GiB encrypted gp3", 1, "0.1.25"],
    )
    for key in (
        "by_id_checked",
        "host_timer_verified",
        "terminate_on_shutdown",
        "encrypted_delete_on_termination",
        "ssh_verified",
    ):
        equal(ec2[key], True)
    launched, end = stamp(ec2["launch"]), stamp(ec2["verified"])
    check(
        launched
        < events[0]["unix_ns"] / 1e9
        < events[-1]["unix_ns"] / 1e9
        < stamp(ec2["termination_requested"])
        < end
        <= stamp(after["checked"]),
        "Invalid host window",
    )
    elapsed = round(end - launched, 3)
    equal(elapsed, ec2["elapsed_s"])
    check(
        elapsed < ec2["watchdog_seconds"] <= 1500 and ec2["host_shutdown_at_uptime_seconds"] <= 1500,
        "Outside trial window",
    )
    for key in ("credits_before", "credits_after"):
        credit = ec2[key]
        equal(credit["enabled_sufficient_after_estimates"], True)
        equal(credit["purchase_restriction"], False)
        counter(credit["unexpired_eligible_grants_above_10_usd"], 1)
        equal(
            credit["products"],
            ["AWS Data Transfer", "Amazon Elastic Compute Cloud", "Amazon Virtual Private Cloud"],
        )
    check(
        stamp(ec2["credits_before"]["checked"]) < launched
        and stamp(ec2["credits_after"]["checked"]) >= end,
        "Credit checks outside expected order",
    )
    rates = ec2["rates"]
    hourly = rates["ec2"]["usd"] + rates["ipv4"]["usd"] + 80 * rates["gp3"]["usd"] / 720
    if [a["arm"] for a in report["arms"]] in IO_MODES:
        equal([ec2.get("gp3_throughput_mib_s"), ec2.get("gp3_iops")], [500, 3000])
        rate = rates.get("gp3_throughput")
        check(isinstance(rate, dict), "Missing gp3 throughput price")
        equal(
            [rate.get(k) for k in ("sku", "unit", "usd", "listed_unit", "listed_usd")],
            ["SQUFRQX4K92S4SBB", "MiBps-mo", 0.04, "GiBps-mo", 40.96],
        )
        check(stamp(rate["since"]) <= launched, "Throughput price not effective at launch")
        hourly += (ec2["gp3_throughput_mib_s"] - 125) * rate["usd"] / 720
    estimate = round(hourly * max(60, elapsed) / 3600, 6)
    equal(estimate, ec2["estimated_compute_ipv4_gp3_usd"])
    equal(ec2["settled_charge_usd"], None)
    check(0 < estimate < ec2["cap_usd"] == 0.20, "Invalid estimate")
    tx = read("transfer.json")
    equal(tx["timer"], "active")
    check(counter(tx["host_tx_bytes"], 1) < ec2["egress_guard_bytes"], "Unexpected traffic")
    return dict(
        host_elapsed_s=elapsed,
        estimated_compute_ipv4_gp3_usd=estimate,
        settled_charge_usd=None,
        inventory_rechecked=True,
    )


def check_sources(path, mode):
    sources = path.read_text(encoding="utf-8")
    guest = {"balanced": GUEST_V1, "paced": GUEST_V2, "window": GUEST}[mode]
    expected = {
        "scripts/intermission_native.py": None,
        "scripts/intermission_native_sdk.py": None,
        "scripts/intermission_native_guest.py": digest(guest.read_bytes()),
    }
    if mode in ("paced", "window"):
        expected["results/intermission-balanced/guest-v1.py"] = digest(GUEST_V1.read_bytes())
    if mode == "window":
        expected["results/intermission-paced/guest-v2.py"] = digest(GUEST_V2.read_bytes())
    for name, fingerprint in expected.items():
        matches = re.findall(rf"^([a-f0-9]{{64}})  {re.escape(name)}$", sources, re.M)
        check(len(matches) == 1, "Missing or duplicate source fingerprint")
        if fingerprint:
            equal(matches[0], fingerprint)


def verify_series(directory):
    """Verify three independent, ordered journals using one profile on one archived host."""
    directory = Path(directory)
    names = ("batch1", "batch2", "batch3")
    found = {p.name for p in directory.glob("batch*") if re.fullmatch("batch[0-9]+", p.name)}
    check(found == set(names), "Expected exactly three batches")
    shared = (
        "ec2.json",
        "recheck.json",
        "transfer.json",
        "host.txt",
        "sources.txt",
        "read1.json",
        "read2.json",
    )
    batches, arms, io = [], [], []
    trials, used = set(), set()
    last = None
    for name in names:
        folder = directory / name
        check(folder.is_dir() and not folder.is_symlink(), "Invalid series batch")
        events = load(folder / DEFAULT.name)
        journal = Journal(events)
        report = journal.verify()
        key = next((k for k in SERIES if k in report), None)
        check(key and journal.trial not in trials, "Repeated or incorrect batch")
        check(not journal.used.intersection(used), "Reused batch evidence")
        trials.add(journal.trial)
        used.update(journal.used)
        archive = verify_bundle(folder, events, report)
        hashes = {}
        for filename in shared:
            path = folder / filename
            check(
                path.is_file() and not path.is_symlink() and path.stat().st_size, "Missing series record"
            )
            hashes[filename] = digest(path.read_bytes())
        identity = [
            key,
            journal.worker,
            journal.arch,
            events[0]["cpus"],
            events[0]["host"]["MemTotal"],
            hashes,
        ]
        if last is None:
            host = identity
            check_sources(folder / "sources.txt", key)
        else:
            equal(host, identity)
            for clock in (CLOCK, "unix_ns"):
                check(events[0][clock] > last[clock], "Overlapping or reordered batches")
            before, after = journal.io[0]["io_before"], io[-1]["io_after"]
            equal(before["device"], after["device"])
            for field in ("read_sectors", "written_sectors"):
                counter(before[field], after[field])
        last = events[-1]
        batches.append(dict(name=name, trial=journal.trial))
        arms.extend(dict(a, arm=f"{name}/{a['arm']}") for a in report["arms"])
        io.extend(dict(e, role=f"{name}/{e['role']}") for e in journal.io)
    result = dict(
        verified=True,
        cleanup_verified=True,
        batches=batches,
        archive=archive,
        boundary="Unsigned records on one host. Costs counted once. Total deltas subtract the reference, paired by batch and round.",
    )
    result[key] = throughput_summary(arms, io, report[key]["profile"])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "path",
        nargs="?",
        type=Path,
        help="Check a standalone journal instead of the complete archived trial",
    )
    source.add_argument(
        "--bundle", type=Path, metavar="DIR", help="Check trial.jsonl and all side records in DIR"
    )
    source.add_argument(
        "--series",
        type=Path,
        metavar="DIR",
        help="Check and combine balanced, paced or window bundles batch1, batch2 and batch3",
    )
    try:
        args = parser.parse_args()
        if args.series is not None:
            report = verify_series(args.series)
        else:
            directory = args.bundle or DEFAULT.parent
            events = load(args.path or directory / DEFAULT.name)
            report = verify(events)
            if args.path is None:
                report["archive"] = verify_bundle(directory, events, report)
        print(json.dumps(report, indent=2))
    except (
        ValueError,
        OSError,
        RecursionError,
        KeyError,
        TypeError,
        IndexError,
        OverflowError,
        AttributeError,
    ):
        sys.exit("FAIL  Missing or inconsistent native Intermission journal")
