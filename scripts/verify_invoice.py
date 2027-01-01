"""Verify two synthetic PO revisions, the resident witness chain and both ledgers offline."""

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from server import invoice  # noqa: E402

DEFAULT = ROOT / "results/invoice/trial.json"
KEY = "po/exception"
MANIFEST = dict(
    task="invoice", model="fixture", title="Review supplier variance", budget=1, deadline_seconds=300
)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def equal(actual, expected, message):
    check(invoice.revision(actual) == invoice.revision(expected), message)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def stamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(dt.utcoffset() is not None, "Missing timestamp offset")
    return dt


def verify_case(mode, case, controller, unique):
    unknown = mode == "unknown"
    rid = unique(case["id"], "run_")
    receiver = case["receiver_pid"]
    effect = digest(KEY + "/" + rid)
    check(
        case["receiver_stopped"] is True and case["temporary_stores_removed"] is True,
        "Cleanup incomplete",
    )
    equal({k: case["manifest"][k] for k in MANIFEST}, MANIFEST, "Unexpected synthetic task")
    r1, r2 = invoice.document(1), invoice.document(2)
    base, updated = invoice.revision(r1), invoice.revision(r2)
    equal(case["documents"], {base: r1, updated: r2}, "Unexpected destination document")
    steps = iter(case["steps"])
    branch = case["steps"][0]["branch"]
    check(branch["machine_id"] == "resident_" + rid, "Wrong resident identity")
    bid = unique(branch["id"], "br_")
    target = dict(branch_id=bid, generation=1)
    state_id = None
    event_times = []
    held = []
    receipts = []
    accepted = []
    balance = dict(limit=1, spent=0, held=0)

    def step(label, status, body, kind, params, outcome="succeeded", attempts=1, wire=None):
        nonlocal state_id
        s = next(steps)
        final = label == "released"
        paused = label in ("paused", "advanced")
        equal(
            [s["label"], s["id"], s["request"], s["http"], s["status"]],
            [label, rid, body, 202, status],
            "Job action or status differs at " + label,
        )
        phase = "uncertain" if final else "hibernated" if paused else "running"
        equal(
            s["branch"],
            dict(id=bid, generation=1, machine_id=branch["machine_id"], phase=phase),
            "Branch changed",
        )
        equal(
            s["live"],
            dict(
                revision=base if label in ("initial", "approve_r1", "paused") else updated,
                alive=not final,
            ),
            "Unexpected live document or worker status",
        )
        equal(s["policy"], dict(version=2 if final else 1, allowed=not final), "Wrong policy")
        equal(
            [s["budget"], s["receipts"], s["reservations"], s["accepted"]],
            [balance, receipts, held, accepted],
            "Ledger mismatch at " + label,
        )
        equal(s["transport"], wire or [], "Unexpected receiver traffic at " + label)
        event_times.extend(stamp(event["at"]) for event in s["events"])
        kinds = [e["kind"] for e in s["events"]]
        transitions = {
            "initial": ["queued"],
            "paused": ["pausing"],
            "advanced": ["pausing"],
            "stale": ["publishing"],
            "delivery": ["publishing"],
            "lookup": ["publishing"],
            "released": ["policy", "cleaning"],
        }
        prefix = transitions.get(label, ["running"])
        expected = prefix + ["dispatch", "release"]
        if label == "delivery":
            expected += ["waiting", "dispatch", "release"]
        if label == "resumed":
            expected += ["stale_approval"]
        equal(kinds, expected + ["operation", status], "Wrong event sequence at " + label)
        details = [e["detail"] for e in s["events"] if e["kind"] in ("dispatch", "release")]
        for dispatch, release in zip(details[::2], details[1::2], strict=True):
            check(dispatch == release + " · " + kind, "Dispatch did not release its slot")
        ops = s["operations"]
        if final:
            policy, op = ops
            unique(policy["id"], "op_")
            equal(
                [policy["run_id"], policy["kind"], policy["params"], policy["status"]],
                [rid, "policy", dict(allowed=False), "succeeded"],
                "Cleanup policy missing",
            )
        else:
            (op,) = ops
        unique(op["id"], "op_")
        equal(
            [op["run_id"], op["kind"], op["params"], op["status"], op["attempts"]],
            [rid, kind, params, outcome, attempts],
            "Wrong operation at " + label,
        )
        detail = kind + " · " + outcome
        if outcome != "succeeded":
            check(op["error"] and op["result"] is None, "Unexpected successful operation")
            detail += " · " + op["error"]
        else:
            check(op["error"] is None, "Error in successful operation")
        if kind in ("start", "hibernate", "wake"):
            state_id = op["id"]
            state = op["result"]["state"]
            detail += f" · R{state['document']['version']} · worker step {state['witness']['seq']}"
        check(s["events"][-2]["detail"] == detail, "Event does not match operation")
        check(s["state_id"] == state_id, "Branch state detached from operation history")
        return op

    def approve(label, doc):
        record = dict(document=doc, result=invoice.calculate(doc))
        binding = dict(
            **target,
            base_revision=invoice.revision(doc),
            artifact_sha256=invoice.revision(record),
            policy_version=1,
        )
        params = dict(**binding, effect_key=KEY)
        op = step(label, "review", dict(action="approve", **binding), "approve", params)
        equal(
            op["result"],
            dict(**params, approval_id=op["id"], effect_id=effect, synthetic=True),
            "Wrong approval binding",
        )
        return dict(**binding, approval_id=op["id"])

    start = step("initial", "review", MANIFEST, "start", dict(provider="emulator", task="invoice"))
    old = approve("approve_r1", r1)
    pause = step("paused", "paused", dict(action="pause"), "hibernate", target)
    change = dict(base_revision=base)
    advanced = step(
        "advanced",
        "paused",
        dict(action="advance", **change),
        "advance",
        dict(**change, **target),
        wire=[dict(method="POST", path="/documents/" + rid, body=change, reply=201)],
    )
    equal(advanced["result"], dict(document=r2, revision=updated), "Independent edit did not persist")
    resume = step("resumed", "review", dict(action="resume"), "wake", target)
    prior = unique(case["commitment"], "", 64)
    for seq, (op, doc) in enumerate(((start, r1), (pause, r1), (resume, r2)), 1):
        state = op["result"]["state"]
        placement = dict(
            branch_id=bid,
            machine_id=branch["machine_id"],
            state=state,
            phase="hibernated" if seq == 2 else "running",
            worker_id=None if seq == 2 else "local-process",
        )
        if seq > 1:
            placement.update(policy_version=1, allowed=True, budget=balance, receipt_count=0)
        equal(op["result"], placement, "Witness detached from resident or current policy")
        witness = state["witness"]
        if seq == 1:
            pid = witness["pid"]
            check(
                all(type(n) is int and n > 0 for n in (pid, controller, receiver))
                and len({pid, controller, receiver}) == 3,
                "Missing separate local processes",
            )
        proof = unique(witness["proof"], "", 64)
        previous = hashlib.sha256(bytes.fromhex(proof)).hexdigest()
        check(previous == prior, "Broken process witness chain")
        prior = proof
        record = dict(document=doc, result=invoice.calculate(doc))
        expected = dict(
            pid=pid, seq=seq, context_sha256=invoice.context_sha256(r1), proof=proof, previous=previous
        )
        equal(
            state,
            dict(
                **record,
                revision=invoice.revision(doc),
                sha256=invoice.revision(record),
                witness=expected,
            ),
            "Wrong witness or exception",
        )
    stale = dict(simulate="normal", **old)
    denied = step(
        "stale",
        "review",
        dict(action="publish", **stale),
        "publish",
        dict(**stale, effect_key=KEY),
        "denied",
    )
    check("does not match the current purchase order" in denied["error"], "Wrong reason for denial")
    fresh = approve("approve_r2", r2)

    (receipt,) = case["audit"]
    delivery = next(s for s in case["steps"] if s["label"] == "delivery")
    identifier = unique(receipt["receipt_id"], "po_")
    at = stamp(receipt["accepted_at"])
    check(at.utcoffset() == timedelta(0), "Receipt time must be UTC")
    check(
        stamp(delivery["events"][1]["at"]) <= at <= stamp(delivery["events"][2]["at"]),
        "Acceptance outside original dispatch",
    )
    publication = receipt["payload"]["operation_id"]
    params = dict(**fresh, effect_key=KEY, simulate=mode)
    payload = dict(**params, effect_id=effect, operation_id=publication, run_id=rid)
    revision = digest(updated + effect + fresh["artifact_sha256"])
    equal(
        receipt,
        dict(
            payload=payload, receipt_id=identifier, accepted_at=receipt["accepted_at"], revision=revision
        ),
        "Wrong destination receipt",
    )
    equal(
        case["exceptions"],
        [dict(run_id=rid, effect_id=effect, record=dict(document=r2, result=invoice.calculate(r2)))],
        "Expected exactly one R2 exception",
    )
    accounting = dict(run_id=rid, effect_key=KEY, operation_id=publication, version=1)
    accepted.append(identifier)
    held.append(dict(**accounting, status="sent" if unknown else "spent"))
    balance.update(spent=int(not unknown), held=int(unknown))
    if not unknown:
        created = delivery["receipts"][0]["created_at"]
        check(stamp(created) == at, "Receipt time changed")
        receipts.append(dict(**accounting, id=identifier, created_at=created))
    lookup = dict(method="GET", path="/effects/" + effect, body=None, reply=501 if unknown else 200)
    sent = dict(method="POST", path="/publish", body=payload, reply="RemoteDisconnected")
    op = step(
        "delivery",
        "blocked" if unknown else "published",
        dict(action="publish", simulate=mode, **fresh),
        "publish",
        params,
        "review" if unknown else "succeeded",
        2,
        [sent, lookup],
    )
    check(op["id"] == publication, "Wrong publication ID")
    if unknown:
        step(
            "lookup",
            "blocked",
            dict(action="reconcile"),
            "reconcile_ci",
            dict(**target, publication_id=publication, effect_key=KEY),
            "review",
            wire=[lookup],
        )
    else:
        equal(
            op["result"],
            dict(
                receipt_id=identifier,
                effect_id=effect,
                effect_key=KEY,
                revision=revision,
                lookup=True,
                reused=False,
                synthetic=True,
            ),
            "Lost reply not resolved by lookup",
        )
    step(
        "released",
        "cancelled" if unknown else "completed",
        dict(action="cancel" if unknown else "cleanup"),
        "destroy",
        dict(resource_id=branch["machine_id"]),
    )
    check(not list(steps) and event_times == sorted(event_times), "Extra steps or unordered history")
    (resource,) = case["resources"]
    check(
        resource["run_id"] == rid
        and resource["operation_id"] == start["id"]
        and resource["id"] == branch["machine_id"]
        and resource["kind"] == "machine"
        and resource["destroyed"] is False
        and resource["removing"] is False,
        "Wrong resource identity",
    )
    equal(case["released"], [dict(resource, destroyed=True)], "Unreleased worker")
    return dict(
        stale="denied",
        accepted=len(accepted),
        receipts=len(receipts),
        spent=balance["spent"],
        held=balance["held"],
    )


def verify(report):
    seen = set()

    def unique(value, prefix, size=32):
        check(
            re.fullmatch(prefix + rf"[0-9a-f]{{{size}}}", value) and value not in seen,
            "Invalid or reused ID",
        )
        seen.add(value)
        return value

    try:
        equal([report["version"], report["provider"]], [1, "emulator"], "Wrong trial type")
        check(set(report["cases"]) == {"lost_ack", "unknown"}, "Missing or unexpected case")
        return {
            name: verify_case(name, case, report["controller_pid"], unique)
            for name, case in report["cases"].items()
        }
    except (KeyError, TypeError, IndexError, AttributeError, StopIteration, OverflowError) as error:
        raise ValueError("Malformed PO trial") from error


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?", default=DEFAULT)
    try:
        print(json.dumps(verify(json.loads(parser.parse_args().path.read_bytes())), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
