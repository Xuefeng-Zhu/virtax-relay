"""Read the cross-process fault record offline, without PostgreSQL, SQLite or network."""

import argparse
import hashlib
import json
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[1] / "results" / "ci" / "trial.json"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def check(passed, label):
    if not passed:
        raise ValueError(label)


def single(rows):
    if len(rows) != 1:
        raise ValueError("Expected exactly one record")
    return rows[0]


def verify(report):
    check(
        report["compute"] == "emulator" and report["stores"] == ["PostgreSQL", "SQLite"], "Invalid setup"
    )
    pids = report["pids"]
    check(
        len({pids[k] for k in ("controller", "receiver", "replacement", "receiver_reopened")}) == 4,
        "Missing process replacements",
    )
    first, second, third, other = (
        report[k] for k in ("before_kill", "after_restart", "after_rewind", "no_lookup")
    )
    check(report["external_before_kill"] == report["external_after_rewind"], "External store changed")
    record = single(report["external_before_kill"])
    msg = record["payload"]
    rid, oid = report["run_id"], report["publication_id"]
    check(
        msg["run_id"] == rid and msg["operation_id"] == oid and msg["simulate"] == "lost_ack",
        "Wrong publication",
    )
    check(
        msg["effect_id"] == digest("ci/publish/" + rid)
        and msg["base_revision"] == digest("relay-ci-base-v1"),
        "Wrong logical effect or base",
    )
    check(
        record["revision"] == digest(msg["base_revision"] + msg["effect_id"] + msg["artifact_sha256"]),
        "Unbound revision",
    )
    check(first["receipts"] == [] and second["receipts"] == third["receipts"], "Rewind lost a receipt")
    receipt = single(second["receipts"])
    check(
        receipt["id"] == record["receipt_id"]
        and receipt["operation_id"] == oid
        and receipt["run_id"] == rid
        and receipt["version"] == msg["policy_version"],
        "Receipt identity",
    )
    for index, snap in enumerate((first, second, third)):
        op = single([o for o in snap["operations"] if o["id"] == oid])
        check(
            op["kind"] == "publish"
            and op["attempts"] == (2 if index else 1)
            and op["status"] == ("succeeded" if index else "pending"),
            "Unexpected attempts or status",
        )
        check(
            dict(op["params"], run_id=rid, operation_id=oid, effect_id=msg["effect_id"]) == msg,
            "Wrong payload",
        )
        approval = single([o for o in snap["operations"] if o["id"] == msg["approval_id"]])
        check(
            approval["kind"] == "approve"
            and approval["status"] == "succeeded"
            and all(
                approval["params"][k] == msg[k]
                for k in (
                    "branch_id",
                    "generation",
                    "artifact_sha256",
                    "base_revision",
                    "policy_version",
                )
            ),
            "Unapproved effect",
        )
        branch = single([b for b in snap["branches"] if b["id"] == msg["branch_id"]])
        check(
            branch["generation"] == msg["generation"] + int(index == 2)
            and (branch["sha256"] == msg["artifact_sha256"]) == (index != 2),
            "Invalid rewind",
        )
        policy = snap["policy"]
        check(
            policy["allowed"] is False and policy["version"] > msg["policy_version"], "Revocation lost"
        )
        reservation = single(snap["reservations"])
        check(
            reservation["operation_id"] == oid
            and reservation["status"] == ("spent" if index else "sent")
            and snap["budget"] == dict(held=int(not index), spent=int(bool(index)), limit=2),
            "Wrong charge",
        )
    check(
        third["operations"][-1]["status"] == "denied"
        and third["operations"][-1]["params"] == op["params"],
        "Stale retry escaped",
    )
    unknown = single(report["external_no_lookup"])["payload"]
    check(
        unknown["simulate"] == "unknown"
        and unknown["run_id"] != rid
        and unknown["effect_id"] == digest("ci/publish/" + unknown["run_id"])
        and not other["receipts"]
        and other["budget"] == dict(held=1, spent=0, limit=2)
        and all(o["status"] == "review" for o in other["operations"][-2:])
        and single(other["reservations"])["operation_id"] == unknown["operation_id"],
        "Unknown outcome not held",
    )
    check(report["temporary_stores_removed"] is True, "Missing cleanup record")
    return dict(
        consistent=True, acceptance_count=1, imported_receipts=1, spent=1, separate_unknown_hold=1
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, default=DEFAULT)
    try:
        print(json.dumps(verify(json.loads(parser.parse_args().file.read_bytes())), indent=2))
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        raise SystemExit("FAIL  Missing or inconsistent CI record") from exc
