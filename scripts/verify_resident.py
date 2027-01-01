"""Verify a resident coding trial offline. Recompute the bounded fee task only.

The journal can show internal consistency. It cannot authenticate the host,
the model vendor or the provenance of an OS pipe.
"""

import argparse
import hashlib
import json
import math
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts import resident_guest  # noqa: E402
from server import workload  # noqa: E402

DEFAULT = ROOT / "results" / "resident" / "trial.json"
MODEL = "sybil/deepseek-ai/DeepSeek-V4.1-Flash-1214"
FREE_END = datetime(2027, 1, 1, 17, tzinfo=UTC)
ARTIFACT = ("source", "diff", "sha256", "tests", "passed", "total")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def matches(record, message, **expected):
    check(workload.same_state({k: record[k] for k in expected}, expected), message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def digest(value, size=64):
    check(text(value) and re.fullmatch(f"[a-f0-9]{{{size}}}", value), "Malformed hex value")


def model_proof(proof, live):
    if not live:
        check(proof == {"model": "fixture"}, "Unexpected fixture proof")
        return
    check(set(proof) == {"model", "checked", "unbilled"}, "Unexpected live proof fields")
    matches(proof, "Missing unbilled model observation", model=MODEL, unbilled=True)
    checked = datetime.fromisoformat(proof["checked"].replace("Z", "+00:00"))
    check(checked.utcoffset() is not None, "Model timestamp has no offset")
    # The bridge reserves four minutes before the free window closes.
    check(checked + timedelta(seconds=240) < FREE_END, "Model free window")


def model_calls(events, samples, live):
    pending = [e for e in events if e["kind"] in ("model_request", "model_result")]
    seen = set()
    counts = {}
    for stage, start, end in (("base", "initial", "boundary"), ("cap", "cap_request", "complete")):
        left, right = samples[start], samples[end]
        calls = [e for e in pending if left["index"] < e["index"] < right["index"]]
        check(len(calls) in (2, 4), "Expected one or two model calls per stage")
        counts[stage] = len(calls) // 2
        last_seq = None
        status = left["status"]
        expression = status["expression"]
        for request, result in zip(calls[::2], calls[1::2]):
            rid, seq = request["request_id"], request["seq"]
            check(text(rid) and rid not in seen, "Duplicate model request")
            seen.add(rid)
            digest(request["prompt_sha256"])
            matches(request, "Model request order", kind="model_request", stage=stage)
            matches(
                result,
                "Model result mismatch",
                kind="model_result",
                stage=stage,
                request_id=rid,
                seq=seq,
                prompt_sha256=request["prompt_sha256"],
            )
            check(
                type(seq) is int
                and seq < right["status"]["seq"]
                and (seq == left["status"]["seq"] if last_seq is None else seq > last_seq),
                "Model sequence",
            )
            if "prompt_sha256" in status:
                prompt = resident_guest.prompt(stage, expression)
                matches(
                    request, "Rebuilt prompt", prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest()
                )
            if last_seq is None:
                failures = resident_guest.failures(stage, expression)
                check(failures, "No failing baseline")
                metadata = dict(
                    stage=stage,
                    attempt=1,
                    prompt_sha256=request["prompt_sha256"],
                    failures=len(failures),
                    example=failures[0],
                )
                matches(
                    status, "Guest model request", **{k: v for k, v in metadata.items() if k in status}
                )
            last_seq = seq
            model_proof(result["proof"], live)
            expression = result["expression"]
            workload.validate_fee(expression)
        check(result["expression"] == right["status"]["expression"], "Last model edit differs")
    check(2 * len(seen) == len(pending), "Model activity outside request windows")
    return counts


def lifecycle(events, samples, native):
    # Follow launch observations independently of the controller action labels.
    kinds = {
        "action",
        "fresh_launch_intent",
        "local_child",
        "machine_ready",
        "restore_intent",
        "point_ready",
        "hibernated",
        "awake",
    }
    observed = iter(e for e in events if e["kind"] in kinds)

    def take(kind, **fields):
        event = next(observed, None)
        check(event is not None, "Missing lifecycle observation")
        matches(event, "Lifecycle observation", kind=kind, **fields)
        return event

    def launch(role, label, after=0, point=None):
        sample = samples[label]
        machine = sample["machine_id"]
        if native:
            if role == "restore":
                intent = take("restore_intent", role=role, point_id=point)
            else:
                intent = take("fresh_launch_intent", role=role)
            take(
                "machine_ready",
                role=role,
                phase="running",
                machine_id=machine,
                disk_id=intent["disk_id"],
            )
        else:
            intent = take("fresh_launch_intent", role=machine)
            take("local_child", machine_id=machine, pid=sample["status"]["pid"])
        action = take("action", name=role, machine_id=machine)
        check(after < intent["index"] and action["index"] < sample["index"], "Launch placement")
        check(action.get("point_id") == point, "Incorrect launch Point")

    launch("launch", "initial")
    point = None
    if native:
        machine = samples["initial"]["machine_id"]
        ready = take("point_ready", role="capture", machine_id=machine, ready=True)
        point = ready["point_id"]
        check(text(point) and ready["index"] > samples["boundary"]["index"], "Point lineage")
        take("action", name="capture", machine_id=machine, point_id=point)
        take("hibernated", role="launch", machine_id=machine, phase="hibernated")
        take("action", name="hibernate", machine_id=machine)
        take("awake", role="launch", machine_id=machine, phase="running")
        wake = take("action", name="wake", machine_id=machine)
        check(wake["index"] < samples["wake"]["index"], "Wake placement")
        launch("restore", "restore", samples["wake_proof"]["index"], point)
    previous = samples["restore_proof" if native else "local_proof"]
    launch("restart", "restart", previous["index"], point)
    check(next(observed, None) is None, "Unexpected lifecycle observation")


def verify(record: dict) -> dict:
    try:
        return _verify(record)
    except (KeyError, TypeError, IndexError, AttributeError, ArithmeticError, RecursionError):
        raise ValueError("Malformed resident evidence") from None


def _verify(record):
    matches(record, "Journal version", version=1)
    digest(record["trial"], 32)
    backend, live = record["backend"], record["live"]
    check(backend in ("virtax", "local") and type(live) is bool, "Unknown trial mode")
    native = backend == "virtax"
    branch = ["wake", "wake_proof", "restore", "restore_proof"] if native else ["local_proof"]
    labels = ["initial", "boundary", *branch, "restart", "restart_proof", "cap_request", "complete"]
    events = record["events"]
    previous = 0
    for index, event in enumerate(events, 1):
        matches(event, "Event index", index=index)
        check(event.get("trial", record["trial"]) == record["trial"], "Foreign journal observation")
        check("proof" not in event or event["kind"] == "model_result", "Unexpected proof")
        ms = event["ms"]
        check(type(ms) in (float, int) and math.isfinite(ms) and ms >= previous, "Journal clock")
        previous = ms
    matches(
        events[-1],
        "Unverified cleanup",
        kind="cleanup",
        verified=True,
        issues=[],
        remaining={"machine": [], "disk": [], "point": []},
    )
    series = [e for e in events if e["kind"] == "sample"]
    check([e["label"] for e in series] == labels, "Sample order")
    samples = dict(zip(labels, series))
    lifecycle(events, samples, native)
    states = {k: e["status"] for k, e in samples.items()}
    boundary, restart = states["boundary"], states["restart"]
    launch = samples["initial"]["machine_id"]
    restored = samples["restore"]["machine_id"] if native else launch
    cold = samples["restart"]["machine_id"]
    machines = {launch, restored, cold}
    check(all(map(text, machines)) and len(machines) == (3 if native else 2), "Machine isolation")
    check(
        boundary["incarnation"] != restart["incarnation"]
        and boundary["pipe_digest"] != restart["pipe_digest"],
        "Cold process reused resident proof",
    )
    matches(states["initial"], "Initial edit", seq=1, expression="0")
    matches(states["cap_request"], "Cap request edit", expression=boundary["expression"])
    seq = boundary["seq"]
    check(type(seq) is int and seq >= 3 and states["complete"]["seq"] > seq + 2, "Edit sequence")
    challenges = set()
    edits = {}
    for label, sample in samples.items():
        status = states[label]
        cold_sample = label in ("restart", "restart_proof")
        moved = label in ("restore", "restore_proof", "cap_request", "complete")
        machine = cold if cold_sample else restored if moved else launch
        check(sample["machine_id"] == machine, "Wrong sample machine")
        identity = restart if cold_sample else boundary
        matches(
            status,
            "Process identity",
            trial=record["trial"],
            pid=identity["pid"],
            incarnation=identity["incarnation"],
            pipe_digest=identity["pipe_digest"],
        )
        digest(status["incarnation"], 32)
        digest(status["pipe_digest"])
        digest(status["session_sha256"])
        check(
            type(status["pid"]) is int and status["pid"] > 0 and type(status["seq"]) is int,
            "Invalid process counters",
        )
        expr = status["expression"]
        if expr not in edits:
            edits[expr] = workload.execute("fee:" + expr)
        edit = edits[expr]
        matches(status, "Observed source or score", sha256=edit["sha256"], passed=edit["passed"])
        proof = label.endswith("_proof")
        if label in ("initial", "cap_request"):
            matches(status, "Request phase", phase="model", seq=1 if label == "initial" else seq + 2)
        elif label == "complete":
            matches(status, "Completion phase", phase="complete")
        else:
            matches(
                status,
                "Saved session",
                phase="proved" if proof else "boundary",
                seq=seq + int(proof),
                expression=boundary["expression"],
                session_sha256=boundary["session_sha256"],
            )
        if not proof:
            check("challenge" not in status and "pipe_payload" not in status, "Premature pipe proof")
        else:
            nonce = status["challenge"]
            digest(nonce, 32)
            check(nonce not in challenges, "Repeated challenge")
            challenges.add(nonce)
            matches(
                events[sample["index"] - 2],
                "Challenge pairing",
                kind="challenge",
                label=label,
                machine_id=machine,
                challenge=nonce,
            )
            digest(status["pipe_payload"])
            check(
                hashlib.sha256(bytes.fromhex(status["pipe_payload"])).hexdigest()
                == status["pipe_digest"],
                "Pipe payload mismatch",
            )
    check(sum(e["kind"] == "challenge" for e in events) == len(challenges), "Unmatched challenge")
    calls = model_calls(events, samples, live)
    uncapped = workload._fee_function(boundary["expression"])
    check(all(uncapped(m) == max(0, (m - 15 + 29) // 30) * 125 for m in range(1441)), "Uncapped rule")
    final = edits[states["complete"]["expression"]]
    check(
        final["passed"] == final["total"] == 9 and final["sha256"] != boundary["sha256"],
        "Unverified final edit",
    )
    check(workload.same_state(record["artifact"], {k: final[k] for k in ARTIFACT}), "Artifact mismatch")
    complete = states["complete"]
    matches(complete, "Guest artifact", **{k: final[k] for k in ARTIFACT if k in complete})
    return dict(
        verified=True,
        backend=backend,
        live=live,
        trial=record["trial"],
        model=MODEL if live else "fixture",
        model_calls=calls,
        pipe_proofs=len(challenges),
        cold_restart_preserved_pipe=False,
        sha256=final["sha256"],
        passed=final["passed"],
        total=final["total"],
    )


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), "Duplicate JSON key")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?", default=DEFAULT)
    path = parser.parse_args().path
    try:
        check(not path.is_symlink() and path.is_file(), "Expected a regular trial file")
        result = verify(json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique))
    except (OSError, ValueError, RecursionError):
        sys.exit("FAIL  Missing or inconsistent resident evidence")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
