"""Reconstruct the four local CI races from the gateway and both ledger snapshots."""

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from server import workload  # noqa: E402

DEFAULT = ROOT / "results" / "ci" / "races.json"
CASES = ("head", "late", "revoked", "fenced")
KEY = "ci/publish"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


BASE = digest("relay-ci-base-v1")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def equal(actual, expected, message):
    check(workload.same_state(actual, expected), message)


def instant(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(stamp.utcoffset() is not None, "Missing timestamp offset")
    return stamp


def budget(spent=0, held=0):
    return dict(limit=2, spent=spent, held=held)


def verify_case(name, case, unique, artifact):
    head, late = name == "head", name == "late"
    rid = unique(case["run_id"])
    oid = case["publication_id"]
    effect = digest(KEY + "/" + rid)
    branch = unique(case["operations"][0]["params"]["branch_id"])
    operations = iter(case["operations"])
    expected_events = []

    def event(kind, **fields):
        expected_events.append(dict(event=kind, **fields))

    def operation(kind, status, params, attempts=1):
        op = next(operations)
        unique(op["id"])
        equal(
            [op["kind"], op["status"], op["attempts"], op["params"]],
            [kind, status, attempts, params],
            "Wrong operation, binding or attempts",
        )
        if status == "succeeded":
            check(op["error"] is None and op["result"], "Missing operation result")
        else:
            check(op["result"] is None and op["error"], "Unexpected successful operation")
        return op

    def publication(base, outcome):
        binding = dict(artifact_sha256=artifact, base_revision=base, policy_version=1)
        approved = dict(branch_id=branch, generation=1, **binding)
        op = operation("approve", "succeeded", approved)
        params = dict(approved, approval_id=op["id"])
        equal(op["result"], dict(params, effect_id=effect, synthetic=True), "Approval result")
        event("approved", approval_id=op["id"], **binding)
        params["simulate"] = "normal"
        sent = operation("publish", outcome, params, 1 if head else 2)
        body = dict(params, effect_id=effect, run_id=rid, operation_id=sent["id"])
        event("post", payload=body)
        return sent, body

    def reservation(operation_id, status):
        return dict(operation_id=operation_id, run_id=rid, effect_key=KEY, version=1, status=status)

    def snapshot(
        stage, policy, revision, balance, reservations, accepted=None, receipts=None, generation=1
    ):
        # PostgreSQL orders reservations by generated ID, not by creation.
        actual = dict(case[stage])
        actual["reservations"] = sorted(actual["reservations"], key=lambda r: r["operation_id"])
        expected = dict(
            policy=policy,
            generation=generation,
            head=revision,
            budget=balance,
            reservations=sorted(reservations, key=lambda r: r["operation_id"]),
            accepted=accepted or [],
            receipts=receipts or [],
        )
        equal(actual, expected, "Inconsistent " + stage + " snapshot")

    def policy(stage, allowed=True):
        observed = case[stage]["policy"]
        instant(observed["created_at"])
        equal(
            observed,
            dict(
                run_id=rid,
                version=1 if allowed else 2,
                allowed=allowed,
                created_at=observed["created_at"],
            ),
            "Wrong run policy",
        )
        return observed

    sent, body = publication(BASE, "denied" if head else "review")
    check(sent["id"] == oid, "Wrong original publication")
    held = budget(held=1)
    pending = [reservation(oid, "sent")]
    released = [reservation(oid, "released")] if head else []
    accepted = case["final"]["accepted"] if head or late else []
    if head:
        current = policy("refused")
        writer = "f" * 64
        revision = digest(BASE + writer)
        event("writer", status=201, revision=revision, base_revision=BASE, artifact_sha256=writer)
        event("delivered", operation_id=oid, status=409)
        snapshot("refused", current, revision, budget(), released)
        success, body = publication(revision, "succeeded")
        event("delivered", operation_id=success["id"], status=201)
    else:
        check(case["replayed_id"] == oid, "Replayed intent changed")
        current = policy("timeout", name != "revoked")
        if name == "revoked":
            event("revoked", policy=current)
        event("timeout", budget=held)
        snapshot("timeout", current, BASE, held, pending)
        path = "/effects/" + effect
        event("lookup", path=path, status=404)
        if name != "fenced":
            event("delivered", operation_id=oid, status=201 if late else 403)
        event("reply", status=404)
        event("review", attempts=2, budget=held)
        revision = digest(BASE + effect + artifact) if late else BASE
        snapshot("review", current, revision, held, pending, accepted)
        if name == "fenced":
            event("delivered", operation_id=oid, status=403)
        if late:
            operation("publish", "review", sent["params"])
            current = policy("before_lookup", False)
            event("rewound", generation=2, policy=current)
        snapshot(
            "before_lookup", current, revision, held, pending, accepted, generation=2 if late else 1
        )
        event("lookup", path=path, status=200 if late else 404)
        event("reply", status=200 if late else 404)
        success = operation(
            "reconcile_ci",
            "succeeded" if late else "review",
            dict(branch_id=branch, generation=1, publication_id=oid),
        )

    if head or late:
        [external] = accepted
        [receipt] = case["final"]["receipts"]
        pub = body["operation_id"]
        revision = digest(body["base_revision"] + effect + artifact)
        receipt_id = unique(external["receipt_id"])
        equal(
            external,
            dict(
                payload=body,
                receipt_id=receipt_id,
                accepted_at=external["accepted_at"],
                revision=revision,
            ),
            "Unbound external acceptance",
        )
        check(instant(receipt["created_at"]) == instant(external["accepted_at"]), "Receipt time changed")
        equal(
            receipt,
            dict(
                id=receipt_id,
                run_id=rid,
                effect_key=KEY,
                operation_id=pub,
                version=1,
                created_at=receipt["created_at"],
            ),
            "Receipt attribution",
        )
        equal(
            success["result"],
            dict(
                lookup=late,
                reused=False,
                revision=revision,
                synthetic=True,
                effect_key=KEY,
                effect_id=effect,
                receipt_id=receipt_id,
            ),
            "Import result",
        )
        snapshot(
            "final",
            current,
            revision,
            budget(spent=1),
            released + [reservation(pub, "spent")],
            accepted,
            [receipt],
            2 if late else 1,
        )
    else:
        snapshot("final", current, BASE, held, pending)

    check(not list(operations), "Unexpected operation")
    events = case["events"]
    times = [e["ns"] for e in events]
    check(all(type(ns) is int and ns >= 0 for ns in times) and times == sorted(times), "Event clock")
    equal(
        events,
        [dict(event, ns=ns) for event, ns in zip(expected_events, times, strict=True)],
        "Wrong gateway order, status or payload",
    )


def verify(report):
    identities = set()

    def unique(value):
        check(
            isinstance(value, str) and value.strip() and value not in identities, "Missing or reused ID"
        )
        identities.add(value)
        return value

    try:
        check(
            report["compute"] == "emulator"
            and report["receiver"] == "synthetic local HTTP"
            and report["stores"] == ["PostgreSQL", "SQLite"]
            and report["temporary_stores_removed"] is True,
            "Invalid setup or cleanup",
        )
        check(instant(report["started"]) <= instant(report["finished"]), "Trial time reversed")
        cases = report["cases"]
        check(set(cases) == set(CASES), "Wrong case set")
        artifact = workload.execute("robust")["sha256"]
        for name in CASES:
            pids = (report["receiver_pid"], cases[name]["controller_pid"])
            check(
                all(type(pid) is int and pid > 0 for pid in pids) and pids[0] != pids[1],
                "Process identity",
            )
            verify_case(name, cases[name], unique, artifact)
        return dict(
            consistent=True,
            cases=len(cases),
            posts=sum(e["event"] == "post" for c in cases.values() for e in c["events"]),
            accepted=sum(len(c["final"]["accepted"]) for c in cases.values()),
            spent=sum(c["final"]["budget"]["spent"] for c in cases.values()),
            held=sum(c["final"]["budget"]["held"] for c in cases.values()),
        )
    except (KeyError, IndexError, StopIteration, TypeError, AttributeError, RecursionError):
        raise ValueError("Malformed race record") from None


def unique_keys(pairs):
    result = dict(pairs)
    check(len(pairs) == len(result), "Repeated JSON key")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, default=DEFAULT)
    try:
        report = json.loads(parser.parse_args().file.read_bytes(), object_pairs_hook=unique_keys)
        print(json.dumps(verify(report), indent=2))
    except (OSError, ValueError, RecursionError):
        sys.exit("FAIL  Missing or inconsistent CI races")
