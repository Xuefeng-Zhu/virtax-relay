"""Two fresh parser patches, one native Point, and a deterministic local PR draft.

Only the host entry point supplies a PointDriver. Validation and export import
neither the SDK nor an agent and never accept a guest program from a client.
"""

import hashlib
import json
import math
import re
from copy import deepcopy

from . import catalog_checks, code_repair, line_driver, line_runtime, repo_patch


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


SPEC = {
    "repo": repo_patch.REPO,
    "revision": repo_patch.PIN,
    "model": repo_patch.MODEL,
    "examples": [
        {"input": "2 fortnights", "expected": 2419200000},
        {"input": "-0.5fn", "expected": -604800000},
        {"input": "2ftn", "expected": 2419200000},
    ],
    "requests": {
        "A": line_runtime._REQUEST,
        "B": line_runtime._REQUEST + " Also handle ftn as the same unit.",
    },
}
DIGEST = _digest(SPEC)
_BRANCHES = ("A", "B")
_ROLES = {"launch": "A", "restore": "B", "restart": "cold"}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _keys(obj, fields):
    _require(type(obj) is dict and set(obj) == set(fields.split()), "Unexpected evidence fields")


def _identifier(value, pattern):
    _require(type(value) is str and re.fullmatch(pattern, value), "Malformed identifier")
    return value


def body(branch):
    _require(branch in _BRANCHES and _digest(SPEC) == DIGEST, "Unexpected branch or specification")
    # The Linux tag satisfies the parser contract. It grants no compute access.
    return dict(
        kind="code",
        repo=SPEC["repo"],
        revision=SPEC["revision"],
        request=SPEC["requests"][branch],
        examples=deepcopy(SPEC["examples"]),
        pool_id="linux",
        pool_generation=1,
        consent=True,
        max_attempts=1,
    )


def proposal(branch, value):
    """Recompute every check. assess enforces the two permitted edits before Node runs."""
    _keys(value, "agent source base_sha256 sha256 diff passed checks")
    agent = value["agent"]
    catalog_checks._validate_agent(agent)
    usage = agent["usage"]
    _require(
        usage["input_tokens"] > 0
        and usage["output_tokens"] > 0
        and usage["total_tokens"] == usage["input_tokens"] + usage["output_tokens"]
        and usage["cached_input_tokens"] <= usage["input_tokens"],
        "Missing or inconsistent model usage",
    )
    expected = code_repair.assess(body(branch), value["source"])
    _require(_canonical(value) == _canonical(dict(expected, agent=agent)), "Proposal did not reproduce")
    return value


def check_job(job):
    _keys(job, "run_id digest candidates")
    _identifier(job["run_id"], r"wr_[a-f0-9]{32}")
    _require(job["digest"] == DIGEST, "Spec digest changed")
    candidates = job["candidates"]
    _keys(candidates, "A B")
    for name in _BRANCHES:
        proposal(name, candidates[name])
    _require(candidates["A"]["sha256"] != candidates["B"]["sha256"], "Identical proposals")
    return job


def _branch(name, result):
    attempt = {k: result[k] for k in ("sha256", "checks", "passed", "diff")}
    return {"name": name, "attempts": [attempt]}


def execute(job, driver):
    """Run once on the dedicated host. The caller appends the driver's complete journal."""
    try:
        check_job(job)
        _require(driver.mode == "virtax", "Native Point driver required")
        sources = {k: job["candidates"][k]["source"] for k in _BRANCHES}
        options = {k + "1": text for k, text in sources.items()}
        driver.prepare(line_driver.guest_text(repo_patch.base(), options))
        actual = driver.apply({k: (1, text) for k, text in sources.items()})
        _require(actual == sources, "Readback differs from the proposed files")
        # Re-run the oracle on the files read back from the live workspaces.
        branches = [_branch(k, code_repair.assess(body(k), actual[k])) for k in _BRANCHES]
        report = dict(
            run_id=job["run_id"],
            job_sha256=_digest(job),
            mode=driver.mode,
            trial=driver.trial,
            point=driver.point_id,
            machines=dict(driver.ids),
            branches=branches,
            proof=driver.finish(),
        )
        _check_result(job, report)
        return report
    finally:
        driver.close()


def _check_result(job, report):
    _require(
        report["run_id"] == job["run_id"]
        and report["job_sha256"] == _digest(job)
        and report["mode"] == "virtax",
        "Receipt does not match this native run",
    )
    _identifier(report["trial"], r"line_[0-9a-f]{32}")
    _identifier(report["point"], r"pnt_[a-zA-Z0-9_-]{1,64}")
    machines = report["machines"]
    _keys(machines, "A B cold")
    for mid in machines.values():
        _identifier(mid, r"mch_[a-zA-Z0-9_-]{1,64}")
    _require(len(set(machines.values())) == 3, "Distinct machines required")
    expected = [_branch(k, job["candidates"][k]) for k in _BRANCHES]
    _require(_canonical(report["branches"]) == _canonical(expected), "Native assessment changed")
    proof = report["proof"]
    _keys(proof, "branches observations base_sha256 isolated marker cold_marker elapsed_ms")
    line_driver.validate_proof(proof, expected, report["mode"])
    for name, group in (("observations", ["A", "B"]), ("branches", ["A", "B", "cold"])):
        _require([s["name"] for s in proof[name]] == group, "Unexpected readback order")
        for item in proof[name]:
            _keys(item, "name pid seq sha256 opening marker nonce")
            _require(type(item["pid"]) is int and item["pid"] > 0, "Invalid guest PID")


def _ms(value):
    _require(type(value) in (int, float) and math.isfinite(value) and value >= 0, "Invalid elapsed time")
    return value


def _check_journal(report):
    """Replay the one-server SDK contract, binding every operation to its original resources."""
    trial, point, ids = report["trial"], report["point"], report["machines"]
    _require(type(report["events"]) is list, "Missing journal")
    events = iter(report["events"])
    operations, disks, timings = {}, {}, {}

    def take(kind, role=None, *, read="", **expected):
        event = next(events, None)
        _require(type(event) is dict and event.get("kind") == kind, f"Expected {kind}")
        if role:
            op = _identifier(event.get("operation_id"), r"op_[a-f0-9]{32}")
            expected.update(trial=trial, role=role, operation_id=operations.setdefault(role, op))
        _require(set(event) == {"kind", *expected, *read.split()}, f"Unexpected {kind} fields")
        _require(
            all(_canonical(event[k]) == _canonical(v) for k, v in expected.items()),
            f"Inconsistent {kind} event",
        )
        return event

    def allocate(role, resource):
        take("allocation_intent", role, resource=resource)
        key = resource + "_id"
        item = take("allocated", role, resource=resource, read="recovered " + key)
        _require(type(item["recovered"]) is bool, "Allocation outcome unknown")
        return item

    def observed(step):
        timings[step] = _ms(take("observed", step=step, read="elapsed_ms")["elapsed_ms"])

    def machine(role, frozen=None):
        if frozen:
            take("copy_intent", role, point_id=point, frozen_boot=frozen)
        disk = allocate(role, "disk")["disk_id"]
        disks[role] = _identifier(disk, r"dsk_[a-zA-Z0-9_-]{1,64}")
        take("disk_ready", role, disk_id=disk, ready=True)
        if role == "restore":
            take("restore_intent", role, disk_id=disk, point_id=point)
        else:
            take("fresh_launch_intent", role, disk_id=disk, image="docker.io/library/python:3.12-slim")
        mid = ids[_ROLES[role]]
        _require(allocate(role, "machine")["machine_id"] == mid, "Machine mismatch")
        ready = take(
            "machine_ready", role, disk_id=disk, machine_id=mid, phase="running", read="worker_id"
        )
        return _identifier(ready["worker_id"], r"[a-zA-Z0-9_-]{1,64}")

    capacity = take(
        "capacity",
        scope="one local pool; provider readiness only",
        read="host_memory_available pool_available",
    )
    for key, gib in (("host_memory_available", 5), ("pool_available", 6)):
        _require(type(capacity[key]) is int and capacity[key] >= gib * 2**30, "Insufficient headroom")
    worker = machine("launch")
    observed("launch")
    a = ids["A"]
    take("capture_intent", "capture", machine_id=a, worker_id=worker)
    take("workspace_synced", "capture", machine_id=a)
    allocated = allocate("capture", "point")
    _require(allocated["point_id"] == point, "Unexpected Point")
    ready = take(
        "point_ready",
        "capture",
        machine_id=a,
        point_id=point,
        ready=True,
        local_usable_ms=None,
        local_usable_note="SDK exposes no separate local-ready flag",
        read="frozen_boot ready_at_answer request_to_verified_shared_ready_ms",
    )
    frozen = _identifier(ready["frozen_boot"], r"dsk_[a-zA-Z0-9_-]{1,64}")
    answer = ready["ready_at_answer"]
    _require(answer is None if allocated["recovered"] else type(answer) is bool, "Invalid Point reply")
    observed("capture")
    _require(
        _ms(ready["request_to_verified_shared_ready_ms"]) <= timings["capture"] + 0.01,
        "Point readiness outside capture",
    )
    take("hibernate_intent", "launch", machine_id=a, worker_id=worker)
    take("hibernated", "launch", machine_id=a, worker_id=None, phase="hibernated")
    observed("hibernate")
    _require(machine("restore", frozen) == worker, "Unexpected restore placement")
    observed("fork")
    take("wake_intent", "launch", machine_id=a, worker_id=None)
    take("awake", "launch", machine_id=a, worker_id=worker, phase="running")
    observed("wake")
    _require(machine("restart", frozen) == worker, "Unexpected cold placement")
    observed("disk_only_restart")
    _require(sum(timings.values()) <= report["proof"]["elapsed_ms"] + 0.01, "Impossible execution time")
    _require(len(set(disks.values()) | {frozen}) == 4, "Reused boot disk")
    _require(len(set(operations.values())) == 4, "Reused operation")
    for role in ("restart", "restore", "launch"):
        take("released", role, machine_id=ids[_ROLES[role]], disk_id=disks[role])
    take("released", "capture", point_id=point)
    take(
        "cleanup",
        trial=trial,
        remaining={"machine": [], "disk": [], "point": []},
        issues=[],
        verified=True,
    )
    sentinel = object()
    _require(next(events, sentinel) is sentinel, "Unexpected trailing events")


def validate(job, report):
    _keys(report, "mode run_id job_sha256 trial point machines proof branches events")
    check_job(job)
    _check_result(job, report)
    _check_journal(report)
    return report


def bundle(job, report, branch):
    validate(job, report)
    _require(branch in _BRANCHES, "Unknown branch")
    winner = job["candidates"][branch]
    _require(winner["passed"] is True, "Only a passing file can be selected")
    selection = {"branch": branch, "sha256": winner["sha256"]}
    evidence = dict(spec=SPEC, job=job, report=report, selection=selection)
    lines = [
        "# Parse fortnight durations in vercel/ms",
        "",
        "Accept fortnight, fortnights, fn and ftn as fourteen days. Preserve existing units and formatting.",
        "",
        f"- Base: vercel/ms@{repo_patch.PIN}",
        f"- Run: {job['run_id']} · spec {DIGEST}",
        f"- Selected branch: {branch} · index.js SHA-256 {winner['sha256']}",
        f"- Virtax Point: {report['point']} · one worker, local pool",
        "",
        "## Independent verification",
        "",
        "A received the general request. B also received the ftn requirement.",
        "The same Node checks ran on both guest file readbacks.",
        "",
    ]
    for name, result in sorted(job["candidates"].items()):
        checks = result["checks"]
        passed = sum(c["passed"] for c in checks)
        agent = result["agent"]
        lines.append(
            f"- {name}: {passed}/{len(checks)} passed · {agent['model']} · Vibe {agent['version']} "
            f"· {agent['usage']['total_tokens']} tokens · {result['sha256']}"
        )
    lines += [
        "",
        "See evidence.json for individual checks, proposals and the SDK lifecycle.",
        "Local draft only. No remote PR or CI write. The records are unsigned.",
        "",
    ]
    return line_runtime._zip(
        [
            ("PR.md", "\n".join(lines).encode()),
            ("change.patch", winner["diff"].encode()),
            ("index.js", winner["source"].encode()),
            ("license.md", repo_patch._fixture("license.md")),
            ("evidence.json", _canonical(evidence)),
        ]
    )
