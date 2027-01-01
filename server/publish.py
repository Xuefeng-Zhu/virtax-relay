"""Synthetic publication for CI artifacts and purchase-order exceptions. The receiver stores its own decision in SQLite.

The production gap is explicit: this cooperative receiver can consult the local
authorization ledger while it commits. A third party need not offer this fence.
"""

import hashlib
import os
import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.client import HTTPException

from . import actions, workload
from .actions import Denied, lock_run
from .db import DB, budget
from .provider import Pending, ReviewRequired

# "/" excludes collisions with user-supplied mock report keys.
KEY = "ci/publish"
BINDING = ("branch_id", "generation", "policy_version", "base_revision", "artifact_sha256")
TRANSPORT = (HTTPException, OSError)
MALFORMED = (KeyError, ValueError, TypeError, OverflowError, RecursionError)


def key(op):
    return op["params"].get("effect_key", KEY)


def effect_id(rid, name=KEY):
    return hashlib.sha256(f"{name}/{rid}".encode()).hexdigest()


def payload(op):
    return dict(
        op["params"],
        effect_id=effect_id(op["run_id"], key(op)),
        operation_id=op["id"],
        run_id=op["run_id"],
    )


def gate(db, run, op):
    rid, params = run["id"], op["params"]
    if run["provider"] != "emulator" or op["run_id"] != rid:
        raise Denied("Publication is restricted to the local CI experiment")
    if (
        run.get("deadline_at")
        and db.execute("SELECT clock_timestamp() >= %s AS expired", (run["deadline_at"],)).fetchone()[
            "expired"
        ]
    ):
        raise Denied("Job deadline elapsed")
    if run.get("deadline_at"):
        # A delayed POST can arrive after the heartbeat expired, without a
        # scheduler tick to observe the outage. Check at the receiver too.
        placement = db.execute(
            """SELECT j.pool_id,cp.status='ready'
            AND cp.last_seen>=statement_timestamp()-interval '45 seconds'
            AND j.pool_generation=cp.generation AND j.placed_node=ANY(cp.nodes) AS current
            FROM fleet_jobs j LEFT JOIN compute_pools cp ON cp.tenant=j.tenant AND cp.pool_id=j.pool_id
            WHERE j.run_id=%s AND j.tenant=%s""",
            (rid, run["tenant"]),
        ).fetchone()
        if not placement or (placement["pool_id"] and not placement["current"]):
            raise Denied("Compute link is stale or changed since dispatch")
    if actions.authorize(db, rid, params) != params["policy_version"]:
        raise Denied("Policy changed since review")
    if run.get("task") == "invoice":
        from . import po

        if key(op) != po.KEY:
            raise Denied("Wrong destination")
        po.authorize(db, rid, params)
    else:
        if key(op) != KEY:
            raise Denied("Wrong destination")
        verify_file(db, rid, params)
    if op["kind"] == "publish":
        approval = db.execute(
            """SELECT id,params FROM operations WHERE run_id=%s AND kind='approve' AND status='succeeded'
               ORDER BY seq DESC LIMIT 1""",
            (rid,),
        ).fetchone()
        if (
            not approval
            or approval["id"] != params["approval_id"]
            or approval["params"]
            != {k: params[k] for k in (BINDING if key(op) == KEY else (*BINDING, "effect_key"))}
        ):
            raise Denied("No current approval for this exact revision and artifact")


def verify_file(db, rid, params):
    selected = db.execute(
        """SELECT a.*, b.state FROM artifacts a JOIN branches b ON b.id=a.branch_id AND b.run_id=a.run_id
           WHERE a.run_id=%s AND a.branch_id=%s AND a.generation=%s""",
        (rid, params["branch_id"], params["generation"]),
    ).fetchone()
    if not selected or selected["sha256"] != params["artifact_sha256"]:
        raise Denied("Only the selected artifact and generation can publish")
    state = selected["state"]
    expected = workload.execute(state["strategy"])
    if (
        expected["passed"] != expected["total"]
        or expected["sha256"] != selected["sha256"]
        or expected["source"] != selected["source"]
        or any(state[k] != expected[k] for k in ("source", "sha256", "tests", "passed", "total"))
    ):
        raise Denied("The tested branch changed after selection")


@contextmanager
def commit_gate(message):
    """Receiver-side authorization immediately around its independent commit."""
    rid = message["run_id"]
    with DB(os.environ["RELAY_DATABASE_URL"]).connect() as db, db.transaction():
        db.execute("SET LOCAL lock_timeout='2s'")
        run = lock_run(db, rid)
        op = db.execute(
            """SELECT o.* FROM operations o JOIN reservations r ON r.operation_id=o.id AND r.run_id=o.run_id
               WHERE o.id=%s AND o.run_id=%s AND o.status='running' AND o.kind='publish'
               AND r.effect_key=%s AND r.status='sent' AND r.version=%s""",
            (message["operation_id"], rid, message.get("effect_key", KEY), message["policy_version"]),
        ).fetchone()
        if not run or not op or not workload.same_state(payload(op), message):
            raise Denied("Unknown publication or reservation")
        gate(db, run, op)
        usage = budget(db, run)
        if usage["held"] + usage["spent"] > usage["limit"]:
            raise Denied("Publication exceeds current run budget")
        yield


def prepare(db, op):
    rid, oid = op["run_id"], op["id"]
    with db.transaction():
        run = lock_run(db, rid)
        previous = db.execute(
            "SELECT * FROM reservations WHERE run_id=%s AND effect_key=%s AND status!='released'",
            (rid, key(op)),
        ).fetchone()
        if previous and previous["operation_id"] == oid:
            return previous["status"]  # Reconcile even after revocation or rewind.
        gate(db, run, op)
        if previous:
            if previous["status"] != "spent":
                raise ReviewRequired("Publication already held. Check the original operation.")
            return "reused"
        # Worker.tick supplies the operation as observed before claiming it.
        # On recovery, an absent marker is never permission to dispatch.
        if op["status"] != "queued" or op["attempts"] != 0:
            raise ReviewRequired("Missing original CI reservation. Do not resend.")
        request = dict(op, params=dict(op["params"], effect_key=key(op)))
        if actions.reserve(db, request) != "held":
            raise ReviewRequired("Unexpected reservation state")
        # Commit a one-way send marker *before* the first external request.
        db.execute("UPDATE reservations SET status='sent' WHERE operation_id=%s", (oid,))
        return "dispatch"


def validate_receipt(op, record):
    """Check the entire independent response before importing or spending."""
    expected = payload(op)
    revision = hashlib.sha256(
        (expected["base_revision"] + expected["effect_id"] + expected["artifact_sha256"]).encode()
    )
    try:
        if (
            not isinstance(record, dict)
            or set(record) != {"receipt_id", "payload", "accepted_at", "revision"}
            or not workload.same_state(record["payload"], expected)
            or not re.fullmatch(
                ("ci_" if key(op) == KEY else "po_") + r"[0-9a-f]{32}", record["receipt_id"]
            )
            or record["revision"] != revision.hexdigest()
        ):
            raise ValueError
        at = datetime.fromisoformat(record["accepted_at"])
        if at.utcoffset() != timedelta(0):
            raise ValueError
    except MALFORMED:
        raise ReviewRequired("CI returned inconsistent evidence. Keep the reservation held.") from None
    return at


def receipt(db, op, record, lookup):
    rid, oid = op["run_id"], op["id"]
    at = validate_receipt(op, record)
    with db.transaction():
        lock_run(db, rid)
        if not db.execute(
            """SELECT 1 FROM reservations WHERE run_id=%s AND operation_id=%s AND effect_key=%s
               AND version=%s AND status IN ('sent','spent')""",
            (rid, oid, key(op), op["params"]["policy_version"]),
        ).fetchone():
            raise ReviewRequired("Missing matching CI reservation. Do not resend.")
        db.execute(
            "INSERT INTO receipts VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (record["receipt_id"], rid, key(op), oid, op["params"]["policy_version"], at),
        )
        saved = db.execute(
            "SELECT * FROM receipts WHERE run_id=%s AND effect_key=%s", (rid, key(op))
        ).fetchone()
        if (
            not saved
            or saved["id"] != record["receipt_id"]
            or saved["operation_id"] != oid
            or saved["version"] != op["params"]["policy_version"]
            or saved["created_at"] != at
        ):
            raise ReviewRequired("Contradictory CI receipt")
        db.execute(
            "UPDATE reservations SET status='spent' WHERE operation_id=%s AND status='sent'", (oid,)
        )
    return dict(
        receipt_id=saved["id"],
        effect_id=effect_id(rid, key(op)),
        effect_key=key(op),
        revision=record["revision"],
        lookup=lookup,
        reused=False,
        synthetic=True,
    )


def reconcile(db, lookup):
    """Resolve the original sent identity. An operator cannot direct this read to another run."""
    p = lookup["params"]
    original = db.execute(
        """SELECT o.* FROM operations o JOIN reservations r
             ON r.operation_id=o.id AND r.run_id=o.run_id
           WHERE o.id=%s AND o.run_id=%s AND o.kind='publish' AND o.status='review'
             AND r.effect_key=%s AND r.status IN ('sent','spent')""",
        (p["publication_id"], lookup["run_id"], key(lookup)),
    ).fetchone()
    if not original or any(original["params"][k] != p[k] for k in ("branch_id", "generation")):
        raise Denied("No matching publication to reconcile")
    return original


def perform(db, op, folder):
    if folder is None:
        raise ReviewRequired("Synthetic CI receiver is unavailable. Check the original ledger.")
    from .receiver import request

    rid = op["run_id"]
    if op["kind"] == "approve":
        if key(op) != KEY:
            from . import invoice, po

            if invoice.revision(po.read(folder, rid)) != op["params"]["base_revision"]:
                raise Denied("Purchase order changed. Resume and review the new record.")
        else:
            code, head = request(folder, "GET", "/head/" + rid)
            if code != 200 or head != {"revision": op["params"]["base_revision"]}:
                raise Denied("Synthetic CI base revision changed")
        with db.transaction():
            gate(db, lock_run(db, rid), op)
        return dict(
            approval_id=op["id"], effect_id=effect_id(rid, key(op)), synthetic=True, **op["params"]
        )
    if op["kind"] == "reconcile_ci":
        # The only network operation allowed from this path is the GET below.
        # It can account for a past acceptance even after the branch was replaced.
        op = reconcile(db, op)
        status = "lookup"
    elif op["kind"] == "publish":
        status = prepare(db, op)
    else:
        raise Denied("Unsupported CI operation")
    if status == "reused":
        saved = db.execute(
            "SELECT id FROM receipts WHERE run_id=%s AND effect_key=%s", (rid, key(op))
        ).fetchone()
        if not saved:
            raise ReviewRequired("Missing prior publication receipt")
        return dict(
            receipt_id=saved["id"],
            effect_id=effect_id(rid, key(op)),
            effect_key=key(op),
            reused=True,
            synthetic=True,
        )
    name = "CI" if key(op) == KEY else "Exception register"
    if status == "dispatch":
        try:
            code, record = request(folder, "POST", "/publish", payload(op))
        except MALFORMED:
            raise ReviewRequired("Malformed CI reply. Keep the reservation held.") from None
        except TRANSPORT:
            raise Pending(
                f"{name} response lost. Look up the existing effect before proceeding."
            ) from None
        if code in (403, 409):
            if record != {}:
                raise ReviewRequired("Inconsistent CI refusal. Keep the reservation held.")
            with db.transaction():
                lock_run(db, rid)
                db.execute(
                    "UPDATE reservations SET status='released' WHERE operation_id=%s AND status='sent'",
                    (op["id"],),
                )
            raise Denied(f"{name} refused stale authorization or a changed base revision")
        if code in (200, 201):
            return receipt(db, op, record, False)
        raise Pending("Uncertain publication. Check existing effect.")
    try:
        code, record = request(folder, "GET", "/effects/" + effect_id(rid, key(op)))
    except TRANSPORT + MALFORMED:
        code = 0
    if code != 200:
        raise ReviewRequired(f"{name} outcome unknown. Budget held for manual review. Do not resend.")
    return receipt(db, op, record, True)
