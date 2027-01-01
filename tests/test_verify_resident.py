"""Synthetic journals. No VM, model call or credentials."""

import hashlib

import pytest

from scripts import verify_resident as verifier
from server import workload

BASE = "125 * ((minutes + 14) // 30)"
CAP = "min(1000, 125 * ((minutes + 14) // 30))"


def trial(native=True, live=False, retry=False):
    trial_id = "a" * 32
    events = []
    edits = {expr: workload.execute("fee:" + expr) for expr in ("0", BASE, CAP)}
    start, moved, cold = "launch-vm", "restore-vm" if native else "launch-vm", "cold-vm"

    def event(kind, **fields):
        events.append(dict(index=len(events) + 1, ms=0.5 * len(events), kind=kind, **fields))

    def sample(label, machine, seq, phase, expr):
        fresh = machine == cold
        payload = ("12" if fresh else "34") * 32
        state = dict(
            trial=trial_id,
            incarnation=("b" if fresh else "c") * 32,
            pid=42,
            seq=seq,
            phase=phase,
            expression=expr,
            sha256=edits[expr]["sha256"],
            passed=edits[expr]["passed"],
            session_sha256="d" * 64,
            pipe_digest=hashlib.sha256(bytes.fromhex(payload)).hexdigest(),
        )
        if phase == "proved":
            challenge = f"{len(events):032x}"
            event("challenge", label=label, machine_id=machine, challenge=challenge)
            state.update(challenge=challenge, pipe_payload=payload)
        event("sample", label=label, machine_id=machine, status=state)

    def model(stage, seq, expr):
        fields = dict(stage=stage, seq=seq, request_id=f"request-{seq}", prompt_sha256=f"{seq:064x}")
        event("model_request", **fields)
        proof = (
            dict(model=verifier.MODEL, checked="2026-12-29T00:00:00+00:00", unbilled=True)
            if live
            else dict(model="fixture")
        )
        event("model_result", **fields, expression=expr, proof=proof)

    def launch(role, machine):
        point = "point" if native and role != "launch" else None
        if native:
            disk = "disk-" + role
            if role == "restore":
                event("restore_intent", role=role, point_id=point, disk_id=disk)
            else:
                event("fresh_launch_intent", role=role, disk_id=disk)
            event("machine_ready", role=role, phase="running", machine_id=machine, disk_id=disk)
        else:
            event("fresh_launch_intent", role=machine)
            event("local_child", machine_id=machine, pid=42)
        event("action", name=role, machine_id=machine, point_id=point)

    launch("launch", start)
    sample("initial", start, 1, "model", "0")
    if retry:
        model("base", 1, "minutes")
    seq = 5 if retry else 3
    model("base", seq - 2, BASE)
    sample("boundary", start, seq, "boundary", BASE)
    if native:
        event("point_ready", role="capture", machine_id=start, ready=True, point_id="point")
        event("action", name="capture", machine_id=start, point_id="point")
        event("hibernated", role="launch", machine_id=start, phase="hibernated")
        event("action", name="hibernate", machine_id=start)
        event("awake", role="launch", machine_id=start, phase="running")
        event("action", name="wake", machine_id=start)
        sample("wake", start, seq, "boundary", BASE)
        sample("wake_proof", start, seq + 1, "proved", BASE)
        launch("restore", moved)
        sample("restore", moved, seq, "boundary", BASE)
    sample("restore_proof" if native else "local_proof", moved, seq + 1, "proved", BASE)
    launch("restart", cold)
    sample("restart", cold, seq, "boundary", BASE)
    sample("restart_proof", cold, seq + 1, "proved", BASE)
    sample("cap_request", moved, seq + 2, "model", BASE)
    model("cap", seq + 2, CAP)
    sample("complete", moved, seq + 4, "complete", CAP)
    event("cleanup", verified=True, issues=[], remaining=dict(machine=[], disk=[], point=[]))
    return dict(
        version=1,
        trial=trial_id,
        backend="virtax" if native else "local",
        live=live,
        events=events,
        artifact={k: edits[CAP][k] for k in verifier.ARTIFACT},
    )


@pytest.mark.parametrize(
    "native,live,retry", [(False, False, False), (True, False, False), (True, True, True)]
)
def test_trial(native, live, retry):
    summary = verifier.verify(trial(native, live, retry))
    assert summary["model_calls"] == dict(base=2 if retry else 1, cap=1)
    assert summary["pipe_proofs"] == (3 if native else 2)
    assert summary["passed"] == summary["total"] == 9
    assert summary["cold_restart_preserved_pipe"] is False


def find(data, kind, **match):
    return next(
        e for e in data["events"] if e["kind"] == kind and all(e[k] == v for k, v in match.items())
    )


@pytest.mark.parametrize(
    "native,kind,field,value",
    [
        (False, "local_child", "pid", 43),
        (False, "local_child", "machine_id", "other"),
        (False, "fresh_launch_intent", "role", "other"),
        (True, "machine_ready", "machine_id", "other"),
        (True, "point_ready", "ready", False),
        (True, "awake", "kind", "missing"),
        (True, "hibernated", "phase", "running"),
        (True, "restore_intent", "point_id", "other"),
        (True, "restore_intent", "kind", "fresh_launch_intent"),
        (True, "fresh_launch_intent", "role", "restore"),
        (True, "machine_ready", "disk_id", "wrong"),
    ],
)
def test_external_observations(native, kind, field, value):
    data = trial(native)
    find(data, kind)[field] = value
    with pytest.raises(ValueError):
        verifier.verify(data)


def test_local_journal_cannot_be_relabeled_native():
    data = trial(False)
    data["backend"] = "virtax"
    with pytest.raises(ValueError):
        verifier.verify(data)


@pytest.mark.parametrize(
    "label,field,value",
    [
        ("boundary", "seq", 1),
        ("wake", "pid", 43),
        ("wake", "incarnation", "f" * 32),
        ("wake_proof", "pipe_payload", "aa" * 32),
        ("wake_proof", "challenge", "aa" * 16),
        ("restore", "session_sha256", "f" * 64),
        ("restore_proof", "pipe_digest", "0" * 64),
        ("restart", "incarnation", "c" * 32),
        ("restart_proof", "sha256", "a" * 64),
        ("cap_request", "seq", 10),
        ("complete", "phase", "boundary"),
        ("complete", "passed", True),
    ],
)
def test_sample_evidence(label, field, value):
    data = trial()
    find(data, "sample", label=label)["status"][field] = value
    with pytest.raises(ValueError):
        verifier.verify(data)


def test_cold_process_cannot_reuse_resident_pipe_even_with_matching_payload():
    data = trial()
    positive = find(data, "sample", label="restore_proof")["status"]
    for label in ("restart", "restart_proof"):
        find(data, "sample", label=label)["status"]["pipe_digest"] = positive["pipe_digest"]
    find(data, "sample", label="restart_proof")["status"]["pipe_payload"] = positive["pipe_payload"]
    with pytest.raises(ValueError, match="Cold process"):
        verifier.verify(data)


@pytest.mark.parametrize(
    "changes",
    [
        dict(checked="2027-01-01T16:56:00+00:00"),
        dict(checked="2027-01-01T10:00:00-07:00"),
        dict(other_claim=True),
        dict(model="other"),
        dict(unbilled=1),
    ],
)
def test_only_reviewed_free_proof(changes):
    data = trial(live=True)
    find(data, "model_result", stage="cap")["proof"].update(changes)
    with pytest.raises(ValueError):
        verifier.verify(data)


def test_guest_prompt_and_artifact_are_recomputed():
    data = trial()
    status = find(data, "sample", label="initial")["status"]
    prompt = verifier.resident_guest.prompt("base", "0")
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    status.update(prompt_sha256=digest, stage="base", attempt=1)
    for kind in ("model_request", "model_result"):
        find(data, kind, stage="base")["prompt_sha256"] = digest
    complete = find(data, "sample", label="complete")["status"]
    complete.update(data["artifact"])
    assert verifier.verify(data)["verified"]
    complete["source"] = "modified"
    with pytest.raises(ValueError, match="Guest artifact"):
        verifier.verify(data)
    complete.update(data["artifact"])
    for kind in ("model_request", "model_result"):
        find(data, kind, stage="base")["prompt_sha256"] = "0" * 64
    status["prompt_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="Rebuilt prompt"):
        verifier.verify(data)


def test_uncapped_edit_must_solve_every_minute():
    data = trial()
    wrong = "0 if minutes == 877 else " + BASE
    find(data, "model_result", stage="base")["expression"] = wrong
    edit = workload.execute("fee:" + wrong)
    for event in data["events"]:
        state = event.get("status", {})
        if state.get("expression") == BASE:
            state.update(expression=wrong, sha256=edit["sha256"], passed=edit["passed"])
    with pytest.raises(ValueError, match="Uncapped rule"):
        verifier.verify(data)


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_point",
        "duplicate_nonce",
        "wrong_machine",
        "reused_id",
        "pending",
        "unbilled",
        "timestamp",
        "wrong_edit",
        "tampered_artifact",
        "test_outcome",
        "cleanup",
        "clock",
        "index",
        "extra_result",
    ],
)
def test_lifecycle(fault):
    data = trial(live=True)
    result = find(data, "model_result", stage="cap")
    if fault == "wrong_point":
        find(data, "action", name="restart")["point_id"] = "other"
    elif fault == "duplicate_nonce":
        nonce = find(data, "challenge", label="wake_proof")["challenge"]
        find(data, "challenge", label="restore_proof")["challenge"] = nonce
        find(data, "sample", label="restore_proof")["status"]["challenge"] = nonce
    elif fault == "wrong_machine":
        find(data, "sample", label="restore")["machine_id"] = "launch-vm"
    elif fault == "reused_id":
        for kind in ("model_request", "model_result"):
            find(data, kind, stage="cap")["request_id"] = "request-1"
    elif fault == "pending":
        result["kind"] = "ignored"
    elif fault == "unbilled":
        result["proof"]["unbilled"] = False
    elif fault == "timestamp":
        result["proof"]["checked"] = "2026-12-29T00:00:00"
    elif fault == "wrong_edit":
        result["expression"] = BASE
    elif fault == "tampered_artifact":
        data["artifact"]["source"] = "# other source"
    elif fault == "test_outcome":
        data["artifact"]["tests"][0]["passed"] = False
    elif fault == "cleanup":
        data["events"][-1]["remaining"]["disk"].append("disk")
    elif fault == "clock":
        result["ms"] = 0
    elif fault == "index":
        result["index"] = 0
    elif fault == "extra_result":
        find(data, "action", name="wake")["kind"] = "model_result"
    with pytest.raises(ValueError):
        verifier.verify(data)
