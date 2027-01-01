"""Compare lab allocations with independent, offline observations. No live checks or authorization."""

import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

INVENTORY = Path(__file__).resolve().parents[1] / "examples/hub/lab-resources.json"
SHA256 = re.compile(r"[a-f0-9]{64}")


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)


def validate(receipt, kind, scope, trial_id, groups):
    fields = {"kind", "scope", "trial_id", "issued_at", "valid_until", "source_sha256", "resources"}
    if not isinstance(receipt, dict) or receipt.keys() != fields:
        raise ValueError("receipt fields")
    if receipt["kind"] != kind or receipt["scope"] != scope or receipt["trial_id"] != trial_id:
        raise ValueError("wrong trial or scope")
    start, end = receipt["issued_at"], receipt["valid_until"]
    if type(start) is not int or type(end) is not int or not 0 < start < end:
        raise ValueError("invalid receipt window")
    if not SHA256.fullmatch(receipt["source_sha256"]):
        raise ValueError("source digest")
    rows = receipt["resources"]
    if not isinstance(rows, dict) or not rows.keys() <= groups.keys():
        raise ValueError("unknown resource")
    for role, row in rows.items():
        required = {"subject_sha256", "slots"}
        channel = kind == "observation" and groups[role] == "observation"
        allowed = required | {"sample_sha256"} if channel else required
        if not isinstance(row, dict) or not required <= row.keys() <= allowed:
            raise ValueError("resource fields")
        if "sample_sha256" in row and not SHA256.fullmatch(row["sample_sha256"]):
            raise ValueError("invalid sample digest")
        if not SHA256.fullmatch(row["subject_sha256"]):
            raise ValueError("resource identity")
        if type(row["slots"]) is not int or row["slots"] < 0:
            raise ValueError("resource identity or capacity")


def compare(inventory, allocation, observation, trial_id, now):
    groups = {role: group for group, roles in inventory["physical"].items() for role in roles}
    # Each scoped asset is a distinct identity. Physical roles within a group may share one host.
    groups.update({asset: asset for asset in inventory["assets"]})
    reasons = {role: set() for role in groups}
    slots = {role: [] for role in groups}
    placements = defaultdict(set)
    samples = defaultdict(set)
    sources = set()
    for kind, receipt in (("allocation", allocation), ("observation", observation)):
        if receipt is None:
            for issues in reasons.values():
                issues.add(f"missing_{kind}")
            continue
        validate(receipt, kind, inventory["scope"], trial_id, groups)
        if receipt["source_sha256"] in sources:
            raise ValueError("receipts share one source")
        sources.add(receipt["source_sha256"])
        if not receipt["issued_at"] <= now < receipt["valid_until"]:
            for issues in reasons.values():
                issues.add(f"out_of_window_{kind}")
            continue
        for role in groups:
            row = receipt["resources"].get(role)
            if row is None:
                reasons[role].add(f"missing_{kind}")
                continue
            slots[role].append(row["slots"])
            placements[row["subject_sha256"]].add(role)
            if row["slots"] == 0:
                reasons[role].add("no_capacity")
            if kind == "observation" and groups[role] == "observation":
                if "sample_sha256" in row:
                    samples[row["sample_sha256"]].add(role)
                else:
                    reasons[role].add("missing_channel_sample")
    for channels in samples.values():
        if len(channels) > 1:
            for role in channels:
                reasons[role].add("reused_channel_sample")
    for shared in placements.values():
        for role in shared:
            for other in shared:
                if groups[role] != groups[other]:
                    reasons[role].add(f"shared_with_{other}")
    resources = {}
    for role, issues in reasons.items():
        if len(slots[role]) == 2:
            expected = allocation["resources"][role]
            actual = observation["resources"][role]
            if expected["subject_sha256"] != actual["subject_sha256"]:
                issues.add("identity_mismatch")
        resources[role] = {
            "status": "unverified" if issues else "matched",
            "matched_slots": 0 if issues else min(slots[role]),
            "reasons": sorted(issues),
        }
    checks = {}
    for task, needs in inventory["checks"].items():
        if not needs or any(type(n) is not int or n < 1 for n in needs.values()):
            raise ValueError("invalid resource requirement")
        missing = {role: n for role, n in needs.items() if resources[role]["matched_slots"] < n}
        checks[task] = {
            "status": "unverified" if missing else "matched",
            "required_slots_unmet": missing,
        }
    return {
        "scope": inventory["scope"],
        "checked_at": now,
        "offline_only": True,
        "resources": resources,
        "checks": checks,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allocation", type=Path)
    parser.add_argument("--observation", type=Path)
    parser.add_argument("--trial-id", help="expected lab trial ID, required with receipts")
    parser.add_argument("--require", action="append", default=[], help="require resources for task")
    args = parser.parse_args(argv)
    try:
        inventory = read_json(INVENTORY)
        if not set(args.require) <= inventory["checks"].keys():
            raise ValueError("unknown task")
        if args.allocation or args.observation:
            if not args.trial_id or not re.fullmatch(r"[a-z0-9-]{1,64}", args.trial_id):
                raise ValueError("missing trial ID")
        report = compare(
            inventory,
            read_json(args.allocation) if args.allocation else None,
            read_json(args.observation) if args.observation else None,
            args.trial_id,
            int(time.time()),
        )
        files = {
            role: (INVENTORY.parent / row["source"]).is_file()
            for role, row in inventory["local_only"].items()
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        print("Invalid inventory, task or receipt. Check scope, trial and sources.", file=sys.stderr)
        return 2
    local = os.uname()
    report["local_only"] = {
        "os": local.sysname,
        "arch": local.machine,
        "kvm_device": Path("/dev/kvm").is_char_device(),
        "virtax_host_module": Path("/sys/module/virtax_host").is_dir(),
        "source_file_present": files,
    }
    print(json.dumps(report, indent=2))
    return int(any(report["checks"][task]["status"] != "matched" for task in args.require))


if __name__ == "__main__":
    sys.exit(main())
