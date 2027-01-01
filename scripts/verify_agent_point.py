"""Join the live native resident log, independent host journal and exported bytes offline.

Durations use controller observations unless explicitly labeled host. The
records establish consistency, not a speedup or independent host attestation.
"""

import argparse
import hashlib
import json
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts import resident, verify_resident  # noqa: E402
from scripts.verify_resident import check, matches, text, unique  # noqa: E402
from server.workload import same_state  # noqa: E402

DEFAULT = ROOT / "results" / "agent-point"
LOCAL = {"action", "sample", "challenge", "model_request", "model_result"}


def load(directory=DEFAULT):
    def read(name):
        file = Path(directory) / name
        check(not file.is_symlink() and file.is_file(), "Expected a regular evidence file")
        return file.read_bytes()

    trial = json.loads(read("trial.json"), object_pairs_hook=unique)
    host = [json.loads(line, object_pairs_hook=unique) for line in read("host.jsonl").splitlines()]
    return trial, host, read("fee.py"), read("fee.diff")


def elapsed(start, end):
    return round(end["ms"] - start["ms"], 3)


def verify(record, host_rows, source_bytes, diff_bytes):
    try:
        summary = verify_resident.verify(record)
        matches(
            record,
            "Expected a live native trial",
            backend="virtax",
            live=True,
            guest_sha256=hashlib.sha256(resident.source().encode()).hexdigest(),
        )
        projection = [
            {k: v for k, v in e.items() if k not in ("ms", "index")}
            for e in record["events"]
            if e["kind"] not in LOCAL
        ]
        check(same_state(host_rows, projection), "Host journal differs from controller observations")
        artifact = record["artifact"]
        check(
            source_bytes == artifact["source"].encode()
            and diff_bytes == artifact["diff"].encode()
            and hashlib.sha256(source_bytes).hexdigest() == artifact["sha256"],
            "Exported bytes differ",
        )
        times = trace(record, summary["model_calls"])
        return dict(summary, host_events=len(host_rows), timings_ms=times, cleanup_verified=True)
    except (
        KeyError,
        IndexError,
        StopIteration,
        AttributeError,
        TypeError,
        ArithmeticError,
        RecursionError,
    ):
        raise ValueError("Malformed agent Point evidence") from None


def trace(record, calls):
    journal = iter(record["events"])
    roles = {}
    resources = set()
    times = {}

    def take(kind, role=None, **fields):
        e = next(journal)
        check(e["kind"] == kind, "Event order")
        matches(e, "Event binding", **fields)
        if kind not in LOCAL:
            matches(e, "Wrong host trial", trial=record["trial"])
        if role:
            op = roles.setdefault(role, e["operation_id"])
            check(text(op) and len(roles) == len(set(roles.values())), "Allocation role collision")
            matches(e, "Wrong operation", role=role, operation_id=op)
        return e

    def allocate(role, resource):
        intent = take("allocation_intent", role, resource=resource)
        allocated = take("allocated", role, resource=resource)
        key = allocated[resource + "_id"]
        check(
            type(allocated["recovered"]) is bool and text(key) and key not in resources,
            "Reused allocation",
        )
        resources.add(key)
        return intent, key

    def machine(role, point=None, frozen=None):
        copy = take("copy_intent", role, point_id=point, frozen_boot=frozen) if point else None
        disk_intent, disk = allocate(role, "disk")
        take("disk_ready", role, disk_id=disk, ready=True)
        if role == "restore":
            take("restore_intent", role, disk_id=disk, point_id=point)
        else:
            take("fresh_launch_intent", role, disk_id=disk, image="docker.io/library/python:3.12-slim")
        _, vm = allocate(role, "machine")
        ready = take("machine_ready", role, machine_id=vm, disk_id=disk, phase="running")
        check(text(ready["worker_id"]), "Missing worker")
        take("action", name=role, machine_id=vm, point_id=point)
        return copy or disk_intent, dict(machine_id=vm, disk_id=disk), ready["worker_id"]

    def sample(label):
        return take("sample", label=label)

    def model(stage, begin, end_label):
        durations = []
        check(
            {"prompt_sha256", "stage", "attempt", "failures", "example"} <= begin["status"].keys(),
            "Missing guest request observations",
        )
        seq = begin["status"]["seq"]
        for _ in range(calls[stage]):
            start = take("model_request", stage=stage, seq=seq)
            result = take("model_result", stage=stage, seq=seq)
            durations.append(elapsed(start, result))
            seq += 2
        times[stage + "_model_request_to_result"] = durations
        finish = sample(end_label)
        matches(finish["status"], "Unexpected edit sequence", seq=seq)
        return finish

    def prove(label, start):
        observed = sample(label)
        take("challenge", label=label + "_proof")
        proof = sample(label + "_proof")
        key = "wake_intent" if label == "wake" else label + "_copy_intent"
        times[key + "_to_" + label + "_sample"] = elapsed(start, observed)
        times[key + "_to_" + label + "_proof_sample"] = elapsed(start, proof)
        return proof["status"]["pipe_payload"]

    launch, original, worker = machine("launch")
    initial = sample("initial")
    times["launch_disk_allocation_intent_to_initial_sample"] = elapsed(launch, initial)
    boundary = model("base", initial, "boundary")
    vm = original["machine_id"]
    take("capture_intent", "capture", machine_id=vm, worker_id=worker)
    take("workspace_synced", "capture", machine_id=vm)
    _, point = allocate("capture", "point")
    ready = take(
        "point_ready", "capture", machine_id=vm, point_id=point, ready=True, local_usable_ms=None
    )
    frozen = ready["frozen_boot"]
    check(text(frozen) and frozen not in resources, "Unidentified frozen boot disk")
    resources.add(frozen)
    duration = ready["request_to_verified_shared_ready_ms"]
    check(type(duration) in (int, float) and math.isfinite(duration) and duration >= 0, "Point timing")
    # The SDK's ready observation on one server says nothing about other hosts.
    times["host_capture_request_to_point_ready"] = duration
    take("action", name="capture", machine_id=vm, point_id=point)
    take("hibernate_intent", "launch", machine_id=vm, worker_id=worker)
    take("hibernated", "launch", machine_id=vm, worker_id=None)
    take("action", name="hibernate")
    waking = take("wake_intent", "launch", machine_id=vm, worker_id=None)
    check(text(take("awake", "launch", machine_id=vm)["worker_id"]), "No awake worker")
    take("action", name="wake")
    payload = prove("wake", waking)
    start, restored, _ = machine("restore", point, frozen)
    check(prove("restore", start) == payload, "Point did not preserve original pipe bytes")
    start, restarted, _ = machine("restart", point, frozen)
    check(prove("restart", start) != payload, "Cold control reused the original pipe bytes")
    cap = sample("cap_request")
    matches(cap["status"], "Cap session", session_sha256=boundary["status"]["session_sha256"])
    complete = model("cap", cap, "complete")
    matches(
        complete["status"],
        "Guest artifact",
        **{k: record["artifact"][k] for k in ("source", "diff", "tests")},
    )
    times["launch_disk_allocation_intent_to_complete_sample"] = elapsed(launch, complete)
    for role, ids in (
        ("restart", restarted),
        ("restore", restored),
        ("launch", original),
        ("capture", dict(point_id=point)),
    ):
        take("released", role, **ids)
    take("cleanup", verified=True)
    check(not list(journal), "Unexpected trailing observations")

    # session.json is written by the guest with these exact fields at each checkpoint.
    for phase, event in (("initial", initial), ("boundary", boundary), ("complete", complete)):
        state = event["status"]
        session = dict(trial=record["trial"], phase=phase)
        if phase != "initial":
            session.update(seq=state["seq"], expression=state["expression"])
        matches(
            state,
            "Session bytes",
            session_sha256=hashlib.sha256(json.dumps(session).encode()).hexdigest(),
        )
    return times


def infrastructure(record, ec2):
    """Check this single-worker record. This does not query AWS or validate a bill."""
    try:
        matches(
            ec2,
            "Unexpected trial scope",
            trial=record["trial"],
            count=1,
            instance_type="c7i.xlarge",
            volume="80 GiB encrypted gp3",
            ipv4_count=1,
            release="0.1.25",
            pool="single worker, 40 GiB local file",
            ssh_verified=True,
            ssh_prefix=32,
            host_timer_verified=True,
            cap_usd=0.25,
            by_id_checked=True,
            states=["terminated"],
            settled_charge_usd=None,
        )
        matches(ec2["cpu"], "No nested virtualization", NestedVirtualization="enabled")
        empty = dict(disk=0, machine=0, point=0)
        check(same_state(ec2["inventory"], dict(before=empty, after=empty)), "Guest inventory")
        check(
            same_state(
                ec2["remaining"],
                dict(volumes=0, interfaces=0, security_groups=0, key_pairs=0, nonterminated=0),
            ),
            "EC2 cleanup",
        )
        dates = [datetime.fromisoformat(ec2[k]) for k in ("launch", "termination_requested", "verified")]
        launch, stop, verified = dates
        start = datetime.fromisoformat(record["started"])
        end = start + timedelta(milliseconds=record["events"][-1]["ms"])
        check(launch <= start < end <= stop <= verified, "Trial outside host lifetime")
        duration = (verified - launch).total_seconds()
        check(abs(duration - ec2["elapsed_s"]) <= 0.001, "Inconsistent estimate interval")
        for field in ("credits_before", "credits_after"):
            c = ec2[field]
            check(
                c["enabled_unexpired_sufficient"] is True
                and {"Amazon Elastic Compute Cloud", "Amazon Virtual Private Cloud", "AWS Data Transfer"}
                <= set(c["products"]),
                "Missing eligibility evidence",
            )
            checked = datetime.fromisoformat(c["checked"])
            check(
                checked <= launch if field == "credits_before" else checked >= verified,
                "Credit observation order",
            )
        rates = ec2["rates"]
        for key, unit, usd in (("ec2", "Hrs", 0.1785), ("gp3", "GB-Mo", 0.08), ("ipv4", "Hrs", 0.005)):
            matches(rates[key], "Recorded rate differs", unit=unit, usd=usd)
        hourly = rates["ec2"]["usd"] + rates["ipv4"]["usd"] + rates["gp3"]["usd"] * 80 / 720
        estimate = round(max(duration, 60) * hourly / 3600, 6)
        check(
            estimate == ec2["estimated_before_credits_usd"] and estimate < ec2["cap_usd"],
            "Inconsistent gross estimate",
        )
        return dict(
            state="terminated",
            elapsed_s=ec2["elapsed_s"],
            estimated_before_credits_usd=estimate,
            settled_charge_usd=None,
        )
    except (KeyError, TypeError, AttributeError, ArithmeticError, RecursionError):
        raise ValueError("Malformed infrastructure evidence") from None


def report(directory):
    inputs = load(directory)
    result = verify(*inputs)
    path = directory / "ec2.json"
    if directory.resolve() == DEFAULT.resolve() or path.exists():
        check(path.is_file() and not path.is_symlink(), "Missing cloud evidence")
        result["ec2"] = infrastructure(
            inputs[0], json.loads(path.read_bytes(), object_pairs_hook=unique)
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=DEFAULT)
    try:
        print(json.dumps(report(parser.parse_args().directory), indent=2))
    except (OSError, ValueError, RecursionError):
        sys.exit("FAIL  Missing or inconsistent native agent evidence")
