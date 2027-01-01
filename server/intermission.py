"""Opt-in placement rules at Fleet operation boundaries. No provider I/O here.

The partial unique index is the allocation. Slot release, process death, a
timeout or a missing lookup must never be interpreted as reclaimed capacity.
"""

import hashlib
from collections import defaultdict

from . import workload
from .controller import Command, Conflict
from .intermission_policy import AGING_MS, Candidate, Resources, choose_victim
from .jobs import event

SIZE = Resources(2, 1024)
BATCH_MS = 1_000
TARGET_MS = 2_000
SLEEP_MS, WAKE_MS = 500, 750  # Scheduling assumptions, not measured VM timings.
OWNING = ("allocated", "resuming", "suspending", "blocked")


UNSAFE = """(EXISTS(SELECT 1 FROM reservations x WHERE x.run_id=i.run_id
                       AND x.status IN ('held','sent'))
             OR EXISTS(SELECT 1 FROM operations x WHERE x.run_id=i.run_id
                     AND x.kind IN ('approve','effect','publish','reconcile_ci')
                     AND x.status IN ('queued','pending','running','review')))"""


def admit(db, rid, tenant, priority, *, pool_scope=""):
    db.execute(
        """INSERT INTO intermission(run_id,tenant,priority,total,pool_scope) VALUES (%s,%s,%s,%s,%s)""",
        (rid, tenant, priority, 16 if priority == "batch" else 2, pool_scope),
    )


def note(db, rid, phase, message, kind=None):
    db.execute(
        "UPDATE intermission SET phase=%s, reason=%s WHERE run_id=%s",
        (phase, message, rid),
    )
    if kind:
        event(db, rid, "intermission_" + kind, message)


def manual_pause(db, job):
    item = job["intermission"]
    if not item:
        return False
    phase = item["phase"]
    if phase == "resuming":
        # The placement transaction can commit just before the controller
        # exits. The worker locks this operation before marking it running.
        # Cancel only a wake it has never attempted. A pending or running
        # wake must be observed before we can establish an operator hold.
        if job["operation_id"]:
            cancelled = db.execute(
                """UPDATE operations SET status='denied',finished_at=clock_timestamp(),
                       error='Operator paused before wake dispatch'
                   WHERE id=%s AND run_id=%s AND kind='wake' AND status='queued' AND attempts=0
                   RETURNING id""",
                (job["operation_id"], job["run_id"]),
            ).fetchone()
            if not cancelled:
                return False
            db.execute("UPDATE fleet_jobs SET operation_id=NULL WHERE run_id=%s", (job["run_id"],))
            event(db, job["run_id"], "skipped", "Operator paused before wake dispatch")
        phase = "suspended"
    if phase not in ("waiting", "suspended"):
        return False
    # Take over a scheduler hold without waking the worker. A start may
    # still be queued when the operator pauses before admission.
    note(db, job["run_id"], phase, "Operator paused · explicit resume required")
    return True


def bound(db, row):
    return db.execute(
        """SELECT b.* FROM branches b
        JOIN resources r ON r.id=b.machine_id AND r.run_id=b.run_id
        JOIN operations o ON o.id=r.operation_id AND o.run_id=r.run_id
        WHERE b.run_id=%s AND b.id=%s AND b.generation=%s AND b.machine_id=%s
          AND r.operation_id=%s AND r.kind='machine' AND NOT r.destroyed AND NOT r.removing
          AND o.kind='start' AND o.status='succeeded' AND b.name='main'""",
        (row["run_id"], row["branch_id"], row["generation"], row["machine_id"], row["owner_op"]),
    ).fetchone()


def observed(db, b):
    """Independently match the emulator inventory, not just a reply or cached phase."""
    record = db.execute("SELECT data FROM fake_objects WHERE id=%s", (b["machine_id"],)).fetchone()
    if not record:
        return False
    vm = record["data"]
    return (
        vm.get("run_id") == b["run_id"]
        and vm.get("machine_id") == b["machine_id"]
        and vm.get("worker_id") == b["worker_id"]
        and bool(b["worker_id"]) == (b["phase"] == "running")
        and workload.same_state(vm.get("state"), b["state"])
    )


def reserve(db, row):
    wake = row["phase"] == "suspended"
    reason = (
        "Allocation reserved · verify wake before continuing"
        if wake
        else "Allocation reserved · 2 modelled vCPU / 1,024 MiB"
    )
    if row["age"] >= AGING_MS:
        reason += " · aged request"
    note(db, row["run_id"], "resuming" if wake else "allocated", reason, "wake" if wake else "reserved")
    db.execute("UPDATE intermission SET due=clock_timestamp() WHERE run_id=%s", (row["run_id"],))


def dispatch_order(row):
    # Promotion is bounded in wall time. Once promoted even new urgent
    # requests cannot jump the queue. A displaced owner gets first return.
    aged = row["age"] >= AGING_MS
    return (
        not aged,
        not aged and row["phase"] != "suspended",
        not aged and row["priority"] != "urgent",
        row["waiting_since"],
        row["run_id"],
    )


def plan(db, enabled):
    """Under Fleet's placement lock, reserve before the dispatch transaction commits."""
    groups = defaultdict(list)
    for row in db.execute(
        f"""SELECT i.*,j.status,j.slot,j.operation_id,r.deadline_at<=now() AS expired,
             greatest(0,floor(1000*extract(epoch FROM statement_timestamp()-i.waiting_since)))::bigint AS age,
             greatest(0,ceil(1000*extract(epoch FROM i.due-now())))::bigint AS delay,
             {UNSAFE} AS unsafe
           FROM intermission i JOIN fleet_jobs j USING(run_id,tenant)
           JOIN runs r ON r.id=i.run_id AND r.tenant=i.tenant
           LEFT JOIN compute_pools cp ON cp.pool_id=j.pool_id AND cp.tenant=j.tenant
           WHERE (j.pool_id IS NULL OR (cp.status='ready' AND cp.pool_id=i.pool_scope
                   AND cp.last_seen>=statement_timestamp()-interval '45 seconds'))
           AND i.phase<>'released' AND r.provider='emulator'
           ORDER BY i.tenant,i.run_id FOR UPDATE OF j,i"""
    ):
        groups[row["tenant"], row["pool_scope"]].append(row)
    for rows in groups.values():
        owner = next((r for r in rows if r["phase"] in OWNING), None)
        waiting = [
            r
            for r in rows
            if r["phase"] in ("waiting", "suspended")
            and r["status"] in ("queued", "running")
            and not r["expired"]
            and not r["unsafe"]
        ]
        if not waiting:
            continue
        if not owner:
            # Give a confirmed handoff to its intended recipient exactly once.
            promised = {r["peer_id"] for r in rows if r["phase"] == "suspended"}
            first = next(
                (r for r in waiting if r["run_id"] in promised and r["priority"] == "urgent"), None
            )
            reserve(
                db,
                first or min(waiting, key=dispatch_order if enabled else lambda r: r["waiting_since"]),
            )
            continue
        if (
            not enabled
            or owner["phase"] != "allocated"
            or owner["priority"] != "batch"
            or owner["status"] != "running"
            or owner["operation_id"]
            or owner["slot"]
            or owner["unsafe"]
            or owner["expired"]
            or not owner["completed"]
        ):
            continue
        urgent = min(waiting, key=dispatch_order)
        if urgent["priority"] != "urgent" or urgent["phase"] != "waiting":
            continue
        remaining = (owner["total"] - owner["completed"] - 1) * BATCH_MS + owner["delay"]
        candidate = Candidate(
            owner["run_id"],
            SIZE,
            max(0, remaining),
            SLEEP_MS,
            WAKE_MS,
            interruptions=owner["interruptions"],
        )
        slack = max(0, TARGET_MS - urgent["age"])
        if not choose_victim(SIZE, Resources(0, 0), [candidate], slack_ms=slack):
            reason = (
                "Wait · interruption limit reached"
                if owner["interruptions"]
                else "Wait · remaining sweep fits urgency or costs less than sleep and wake"
            )
            if urgent["reason"] != reason:
                note(db, urgent["run_id"], "waiting", reason, "wait")
            continue
        b = bound(db, owner)
        if not b or b["phase"] != "running" or not observed(db, b):
            continue
        vid, uid = owner["run_id"], urgent["run_id"]
        # Persist the pair, ownership fence and intent before any hibernate RPC.
        db.execute("UPDATE intermission SET peer_id=%s,due=now() WHERE run_id=%s", (uid, vid))
        db.execute("UPDATE intermission SET peer_id=%s WHERE run_id=%s", (vid, uid))
        note(
            db,
            vid,
            "suspending",
            f"Urgent {uid[4:12]} · estimated {remaining} ms remaining vs {candidate.cost} ms "
            f"sleep + wake · {slack} ms start slack · generation {b['generation']}",
            "preempt",
        )
        note(db, uid, "waiting", "Waiting for confirmed hibernation · allocation still occupied", "wait")


def step(db, job):
    row = db.execute("SELECT * FROM intermission WHERE run_id=%s", (job["run_id"],)).fetchone()
    b = bound(db, row)
    if not b or not observed(db, b):
        raise Conflict("Intermission owner, generation or emulator observation changed")
    target = dict(branch_id=b["id"], generation=b["generation"])
    if job["status"] == "pausing" or row["phase"] == "suspending":
        if b["phase"] != "running":
            raise Conflict("Cannot suspend an unverified worker")
        return Command(kind="hibernate", **target)
    if row["phase"] == "resuming":
        if b["phase"] != "hibernated":
            raise Conflict("Expected the previously hibernated worker")
        return Command(kind="wake", **target)
    if row["phase"] != "allocated" or b["phase"] != "running":
        raise Conflict("No verified allocation")
    if b["state"]["strategy"] == "baseline":
        return Command(kind="mutate", strategy="robust", **target)
    return Command(kind="inspect", **target)


def sweep(index, previous):
    """Exercise the trusted fixture, never run guest-supplied Python."""
    digest = hashlib.sha256(previous.encode("ascii"))
    for n in range(index * 256, (index + 1) * 256):
        actual = workload._robust(f"{n}m{n % 60}s{n % 1000}ms")
        if actual != n * 60000 + n % 60 * 1000 + n % 1000:
            raise Conflict("Duration verification failed")
        digest.update(f"{n}:{actual}\n".encode())
    return digest.hexdigest()


def settle(db, job, op):
    """Called once with a terminal result, in the same transaction as event history."""
    rid, kind = job["run_id"], op["kind"]
    row = db.execute("SELECT * FROM intermission WHERE run_id=%s FOR UPDATE", (rid,)).fetchone()
    if op["status"] != "succeeded":
        if (
            kind == "start"
            and op["status"] == "denied"
            and not db.execute(
                "SELECT 1 FROM resources WHERE run_id=%s AND NOT destroyed", (rid,)
            ).fetchone()
        ):
            release(db, rid)
        else:
            note(db, rid, "blocked", "Allocation retained · reconcile or cancel safely", "blocked")
        return "failed"
    if kind == "start":
        db.execute(
            """UPDATE intermission i SET branch_id=b.id, machine_id=b.machine_id,
               generation=b.generation,owner_op=%s FROM branches b
               WHERE i.run_id=b.run_id AND i.run_id=%s AND b.name='main'""",
            (op["id"], rid),
        )
        row = db.execute("SELECT * FROM intermission WHERE run_id=%s", (rid,)).fetchone()
    b = bound(db, row)
    if (
        not b
        or not observed(db, b)
        or b["phase"] != ("hibernated" if kind == "hibernate" else "running")
    ):
        raise Conflict("Machine, owner, generation or observed phase changed")
    count = row["completed"]
    if kind == "hibernate":
        manual = job["status"] == "pausing"
        db.execute(
            """UPDATE intermission SET waiting_since=clock_timestamp(),
                   interruptions=interruptions+%s WHERE run_id=%s""",
            (int(not manual), rid),
        )
        note(
            db,
            rid,
            "suspended",
            (
                "Operator paused · explicit resume required"
                if manual
                else f"Hibernation confirmed · allocation released at {count}/{row['total']} · "
                f"generation {b['generation']}"
            ),
            "paused" if manual else "suspended",
        )
        return "paused" if manual else "suspended"
    if kind == "wake":
        note(
            db,
            rid,
            "allocated",
            f"Wake verified · same marker, file and generation {b['generation']} · "
            f"continuing after {count}/{row['total']} · policy v{op['result']['policy_version']}",
            "resumed",
        )
    if kind == "inspect":
        state = b["state"]
        if state["strategy"] != "robust" or state["passed"] != state["total"]:
            raise Conflict("Expected a verified duration patch")
        digest = sweep(count, row["digest"])
        db.execute(
            """UPDATE intermission SET completed=completed+1,digest=%s,
                       due=clock_timestamp()+make_interval(secs=>%s) WHERE run_id=%s""",
            (digest, BATCH_MS / 1000, rid),
        )
        event(
            db,
            rid,
            "intermission_check",
            f"{count + 1}/{row['total']} · 256 cases passed · {digest[:12]}",
        )
        if count + 1 == row["total"]:
            return "complete"
    return "continue"


def release(db, rid):
    if db.execute("SELECT 1 FROM fake_objects WHERE data->>'run_id'=%s LIMIT 1", (rid,)).fetchone():
        raise Conflict("Emulator still lists a resource · allocation retained")
    note(db, rid, "released", "Synthetic allocation released · history retained", "release")
