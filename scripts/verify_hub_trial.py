"""Verify the archived January 1 Hub handoff offline using only the standard library."""

import json
import re
import sys
from hashlib import sha256
from pathlib import Path

TRIAL = Path(__file__).resolve().parents[1] / "results/hub-handoff/trial.json"
PIN = "13e9dda301c219eb7d9cd9b2b52b8a4fd6af8983aff21edd2df52f844a282aae"
TIMELINE = (
    "begin source-dispatch capture-dispatch capture-complete investigation-dispatch "
    "investigation-bound diagnosis-verified development/review-verified inventory-restored"
).split()


def check(ok, label):
    if not ok:
        raise ValueError(label)


def digest(obj):
    return sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def trace(trial):
    dev = trial["development"]
    check(trial["closed"] is True and dev["closed"] is True, "incomplete run")
    events = trial["events"] + dev["events"]
    stages = (
        "source-dispatch source-bound",
        "capture-dispatch capture-complete",
        "investigation-dispatch investigation-bound diagnosis-verified",
        "base-dispatch base-bound base-complete",
        "reproduction-dispatch reproduction-bound reproduction-stopped",
        "task-dispatch task-reconciled",
        "qa-dispatch qa-bound qa-stopped",
        "preview-dispatch preview-bound review-verified",
    )
    check(
        len(trial["events"]) == 7 and [e["event"] for e in events] == " ".join(stages).split(), "order"
    )
    check(len({e["project_id"] for e in events}) == 1, "project")
    check(all(e["inventory"]["port"] == 0 for e in events), "public port")
    rows = {e["event"]: e for e in events}
    check(len({e["operation_id"] for e in events}) == len(stages), "operation count")
    for stage in stages:
        group = [rows[name] for name in stage.split()]
        check(len({e["operation_id"] for e in group}) == 1, "operation mismatch")
        check(len({e["machine_id"] for e in group if "machine_id" in e}) == 1, "machine mismatch")
    bound = [e for e in events if e["event"].endswith(("-bound", "-reconciled"))]
    check(len({e["machine_id"] for e in bound}) == 7, "reused guest")
    a, b = trial["base_node"], rows["investigation-dispatch"]["worker"]
    check((a, b) == ("worker-1", "worker-0") and dev["base_node"] == a, "worker assignment")
    check([e["worker"] for e in bound] == [a, b, a, b, b, a, a], "placement")
    return rows


def diagnosis(trial, rows):
    receipt = trial["diagnosis_receipt"]
    fork, clone = rows["investigation-dispatch"], rows["investigation-bound"]
    point = rows["capture-complete"]["point_id"]
    check(
        rows["source-bound"]["machine_id"]
        == rows["capture-dispatch"]["machine_id"]
        == fork["source_id"],
        "source",
    )
    check(
        fork["point_id"]
        == clone["point_id"]
        == rows["diagnosis-verified"]["point_id"]
        == receipt["point_id"]
        == point,
        "incident Point",
    )
    check(
        receipt["external_id"] == clone["machine_id"]
        and receipt["node_id"] == clone["worker"]
        and receipt["operation_id"] == clone["operation_id"],
        "diagnosis identity",
    )
    check(
        receipt["isolated"] is True
        and receipt["production_access"] is False
        and receipt["ready"] is True,
        "isolation",
    )
    before, after = trial["source_observation"], trial["copy_observation"]
    check(before == dict(after, clock_ms=before["clock_ms"]), "guest state mismatch")
    check(
        set(before["disks"]) == {"boot", "postgres", "redis"}
        and len(set(before["disks"].values())) == 3,
        "disks",
    )
    check(set(before["revision"]) == {"web", "api", "cron", "worker", "sink"}, "services")
    hashes = [before["memory"], *before["disks"].values(), *before["revision"].values()]
    check(all(re.fullmatch("[0-9a-f]{64}", h) for h in hashes), "fingerprints")
    check(
        before["postgres"] == {"1105": "incompatible"}
        and before["redis"] == {"1105": "pending"}
        and before["pending"] == [1105]
        and before["ttl_ms"] == {"dead": -1, "status": -1},
        "order 1105",
    )
    source = dict(before, point_id=point, ready=True, verified=True, protected=True, connections=[])
    drift = after["clock_ms"] - before["clock_ms"]
    check(
        receipt["diagnostics"]
        == dict(
            orders={"1105": {"postgres": "incompatible", "redis": "pending"}},
            evidence_digest=digest(source),
            revision_digest=digest(before["revision"]),
            clock_delta_ms=drift,
            ttl="unchanged",
            investigable=True,
            pending_count=1,
            reasons=[],
            capture_gaps=[],
            differences=[],
            connection_count=0,
        ),
        "diagnosis report",
    )
    return drift


def repair(dev, rows):
    result, outcomes = dev["repair_result"], dev["outcomes"]
    check(result["status"] == "review" and result["commit"] == dev["commit_sha"], "review")
    check(result["incident_id"] == rows["capture-dispatch"]["incident_id"], "incident")
    check(
        result["task_id"] == rows["task-dispatch"]["task_id"] == rows["review-verified"]["task_id"],
        "task",
    )
    links = {
        "incident_point": "capture-complete",
        "base_point": "base-complete reproduction-dispatch reproduction-bound task-dispatch",
        "before_point": "task-reconciled qa-dispatch qa-bound preview-dispatch preview-bound",
    }
    check(len({result[key] for key in links}) == 3, "Point reuse")
    for key, names in links.items():
        check(all(rows[name]["point_id"] == result[key] for name in names.split()), "Point lineage")
    check(
        rows["qa-dispatch"]["source_id"]
        == rows["preview-dispatch"]["source_id"]
        == rows["task-reconciled"]["machine_id"],
        "candidate source",
    )
    check(
        outcomes["preview"] == outcomes["qa"]
        and outcomes["qa"]["image"] == result["image"] != outcomes["reproduction"]["image"],
        "candidate consistency",
    )
    commands = []
    for role in ("reproduction", "task", "qa", "preview"):
        event = rows["task-reconciled" if role == "task" else role + "-bound"]
        row = outcomes["qa" if role == "task" else role]
        fixed = role != "reproduction"
        for action in ["build"] if role == "task" else ["build", "exercise"]:
            value = row if action == "exercise" else {k: row[k] for k in ("tree", "image")}
            commands.append(
                dict(
                    action=action,
                    operation=event["operation_id"],
                    role=role,
                    variant="fixed" if fixed else "original",
                    vm=event["machine_id"],
                    receipt=digest(value),
                )
            )
        first = [7101, 1, "shipped"] if fixed else [7101, 2, "incompatible"]
        check(
            row["postgres"] == [first, [7102, 1, "shipped"]]
            and row["redis"] == {"7101": "shipped" if fixed else "pending", "7102": "shipped"},
            "order outcome",
        )
        check(
            row["carrier"] == {k: [503, 200] for k in (["7101", "7102"] if fixed else ["7102"])}
            and row["dead"] == ([] if fixed else [dict(format=2, shipment_id=7101)])
            and row["created"] == [True, True, False]
            and row["queue"] == 0
            and row["page"] is True,
            "delivery",
        )
    check(dev["commands"] == commands, "build or exercise receipt")


def verify(trial):
    rows = trace(trial)
    drift = diagnosis(trial, rows)
    repair(trial["development"], rows)
    names, times = zip(*trial["timeline"], strict=True)
    check(
        list(names) == TIMELINE
        and all(type(t) is int for t in times)
        and all(a < b for a, b in zip(times, times[1:])),
        "timeline",
    )
    stamps = dict(trial["timeline"])
    capture = (stamps["capture-complete"] - stamps["capture-dispatch"]) / 1e9
    fork = (stamps["diagnosis-verified"] - stamps["investigation-dispatch"]) / 1e9
    review = (stamps["development/review-verified"] - stamps["begin"]) / 1e9
    source, target = rows["source-bound"]["worker"], rows["investigation-bound"]["worker"]
    return "\n".join(
        (
            "PASS  Relay on Virtax  |  1 Jan 2027  |  offline, unsigned Azure lab records",
            f"Fork  {source} -> {target}  |  memory + boot, PostgreSQL and Redis disks",
            f"Time  Point {capture:.3f}s  |  fork to diagnosis {fork:.3f}s  |  guest clock {drift:+d}ms",
            "1105  PostgreSQL incompatible / Redis pending, preserved across the fork",
            "Base  Clean development Point -> reproduction guest + separate repair Task",
            "7101  Original build reproduced the mismatch and one dead letter",
            "QA    7101 and 7102 shipped, zero dead letters, Preview matched QA",
            f"Stop  Ready for human review after {review:.3f}s  |  synthetic orders",
        )
    )


def read_trial(path=TRIAL):
    check(path.resolve() == path and path.is_file() and path.stat().st_size < 65536, "file")
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == PIN, "archive digest")
    return json.loads(raw)


if __name__ == "__main__":
    try:
        check(len(sys.argv) == 1, "unexpected argument")
        print(verify(read_trial()))
    except (ValueError, KeyError, TypeError, OSError):
        sys.exit("FAIL  Missing or inconsistent Hub trial evidence")
