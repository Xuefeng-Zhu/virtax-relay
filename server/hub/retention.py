"""Durable task archives, incident evidence holds and independent Point collection."""

from psycopg.types.json import Jsonb

from ..db import uid
from .catalog import environment, record
from .development import note
from .identity import audit, digest, grant, once, require
from .jobs import enqueue
from .lifecycle import archive, fork, point, release_expired, retained


def _now(db):
    return db.execute("SELECT clock_timestamp() AS ts").fetchone()["ts"]


def stage(db, access, tid):
    """Called by the project operator. Freeze writers before requesting their release."""
    pid = access.project_id
    require(grant(db, access.actor_id, pid, "owner") == access)
    task = record(db, pid, "tasks", tid, lock=True)
    if task["expires_at"]:
        return []
    require(
        db.execute(
            "SELECT 1 FROM hub_archive_request WHERE task_id=%s AND disposition=%s",
            (tid, task["status"]),
        ).fetchone()
    )
    ids = {
        r["preview_id"]
        for r in db.execute(
            "SELECT preview_id FROM hub_candidate WHERE task_id=%s AND preview_id IS NOT NULL", (tid,)
        )
    }
    if task["environment_id"]:
        ids.add(task["environment_id"])
    # An already dispatched preview transition must settle before any
    # sibling freeze. The task lock prevents a new wake during this pass.
    if db.execute(
        """SELECT 1 FROM hub_environment WHERE project_id=%s AND id=ANY(%s)
        AND kind='preview' AND status IN ('suspending','resuming')""",
        (pid, list(ids)),
    ).fetchone():
        return []
    jobs = []
    for eid in sorted(ids):
        env = environment(db, pid, eid, lock=True)
        require(env["kind"] in ("task", "preview"))
        if env["status"] == "suspended":
            continue
        require(env["status"] in ("ready", "freezing"))
        if env["status"] == "ready":
            db.execute(
                "UPDATE hub_environment SET status='freezing',generation=generation+1 WHERE id=%s",
                (eid,),
            )
        jobs.append(enqueue(db, access, f"freeze/{tid}/{eid}", "archive_freeze", eid, {"task_id": tid}))
    if not jobs:
        _seal(db, access, task)
    return jobs


def _seal(db, access, task):
    pid, tid = task["project_id"], task["id"]
    envs = db.execute(
        """SELECT id,status,source_point FROM hub_environment WHERE project_id=%s AND
        (id=%s OR id IN (SELECT preview_id FROM hub_candidate WHERE task_id=%s)) ORDER BY id FOR UPDATE""",
        (pid, task["environment_id"], tid),
    ).fetchall()
    if any(e["status"] != "suspended" for e in envs):
        return
    snapshots = {e["id"]: e["source_point"] for e in envs}
    archive(db, task, snapshots, _now(db))
    for eid, snap in snapshots.items():
        db.execute(
            """UPDATE hub_environment SET expires_at=(SELECT expires_at FROM hub_archive
            WHERE task_id=%s AND environment_id=%s) WHERE id=%s""",
            (tid, eid, eid),
        )
        if db.execute(
            "SELECT 1 FROM hub_resource WHERE environment_id=%s AND released_at IS NULL", (eid,)
        ).fetchone():
            enqueue(
                db,
                access,
                f"release/{tid}/{eid}",
                "archive_release",
                eid,
                {"task_id": tid, "point_id": snap},
            )
    db.execute("DELETE FROM hub_archive_request WHERE task_id=%s", (tid,))
    note(
        db, pid, tid, "All development and review snapshots verified. Recovery available for seven days."
    )


def request_restore(db, access, tid, eid, key):
    """Restore a separate copy. The original acceptance, branch and preview stay immutable."""
    pid = access.project_id
    require(grant(db, access.actor_id, pid, "developer") == access)
    task = record(db, pid, "tasks", tid, lock=True)
    prior = db.execute(
        """SELECT id,intent FROM hub_operation WHERE project_id=%s AND actor_id=%s
        AND request_key=%s""",
        (pid, access.actor_id, key),
    ).fetchone()
    if prior:
        require(
            prior["intent"].get("archive_source") == eid and prior["intent"].get("task_id") == tid,
            409,
            "conflict",
            "Restore key changed",
        )
        return prior["id"]
    snap = retained(db, access, tid, eid, _now(db))
    kind = environment(db, pid, eid, internal=True)["kind"]
    target = fork(db, pid, kind, task["name"] + " · restored", snap, archive_source=eid)
    return enqueue(
        db, access, key, "restore", target, {"task_id": tid, "archive_source": eid, "point_id": snap}
    )


def project(db, op, receipt):
    pid, eid, info = op["project_id"], op["environment_id"], op["intent"]
    tid = info["task_id"]
    task = record(db, pid, "tasks", tid, lock=True)
    env = environment(db, pid, eid, lock=True)
    require(task["status"] in ("merged", "abandoned") and env["kind"] in ("task", "preview"))
    if op["kind"] == "archive_freeze":
        require(env["status"] == "freezing" and receipt["frozen"] is True)
        observed = point(db, pid, receipt["point_id"])
        require(
            observed["environment_id"] == eid
            and observed["generation"] == op["generation"]
            and observed["revision_id"] == env["revision_id"]
            and observed["captured_at"] >= op["created_at"]
        )
        db.execute(
            "UPDATE hub_environment SET status='suspended',source_point=%s WHERE id=%s",
            (observed["id"], eid),
        )
        _seal(db, grant(db, op["actor_id"], pid, "owner"), task)
    elif op["kind"] == "archive_release":
        require(
            env["status"] == "suspended"
            and env["source_point"] == info["point_id"]
            and receipt["released"] is True
            and receipt["point_id"] == info["point_id"]
        )
        db.execute(
            "UPDATE hub_resource SET released_at=now() WHERE environment_id=%s AND released_at IS NULL",
            (eid,),
        )
    else:
        require(
            op["kind"] == "restore"
            and receipt["point_id"] == env["source_point"] == info["point_id"]
            and receipt["ready"] is True
            and receipt["isolated"] is True
            and receipt["production_access"] is False
        )
        db.execute(
            """INSERT INTO hub_resource(kind,external_id,project_id,environment_id,generation)
            VALUES ('vm',%s,%s,%s,%s)""",
            (receipt["external_id"], pid, eid, op["generation"]),
        )
        db.execute("UPDATE hub_environment SET status='ready' WHERE id=%s", (eid,))
        note(db, pid, tid, "Archive restored into a separate environment.")


def pin(db, pid, snap, owner, kind):
    point(db, pid, snap)
    db.execute("INSERT INTO hub_point_pin VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (snap, owner, kind))


def incident_pins(db, access, iid, *, release_digest=None):
    """Review or release only the named incident's holds. Storage expiry is a separate pass."""
    pid, actor = access.project_id, access.actor_id
    require(grant(db, actor, pid, "owner") == access)
    # Serialize with the monitor, which reads open incidents under the production lock.
    env = environment(db, pid, lock=True)
    row = record(db, pid, "incidents", iid, lock=True)
    require(row["environment_id"] == env["id"])
    pins = db.execute(
        """SELECT r.point_id,r.kind FROM hub_point_pin r JOIN hub_point p ON p.id=r.point_id
        WHERE r.owner_id=%s AND r.kind IN ('before','additional')
        AND p.project_id=%s AND p.environment_id=%s ORDER BY r.point_id,r.kind FOR UPDATE OF r""",
        (iid, pid, env["id"]),
    ).fetchall()
    review = dict(
        project_id=pid,
        environment_id=env["id"],
        incident_id=iid,
        version=row["version"],
        status=row["status"],
        pins=pins,
    )
    if release_digest is None:
        return dict(review, sha256=digest(review))
    require(row["status"] == "closed" and row["resolved"], 409, "open", "Close the incident first")

    def release():
        require(pins and digest(review) == release_digest, 409, "changed", "Review incident pins again")
        require(
            not db.execute(
                """SELECT 1 FROM hub_operation WHERE project_id=%s AND kind IN ('capture','investigate')
                AND intent->>'incident_id'=%s AND status IN ('queued','running','held')""",
                (pid, iid),
            ).fetchone(),
            409,
            "pending",
            "Reconcile incident operations first",
        )
        removed = db.execute(
            """DELETE FROM hub_point_pin WHERE owner_id=%s AND kind IN ('before','additional')
            AND point_id=ANY(%s)""",
            (iid, [p["point_id"] for p in pins]),
        ).rowcount
        require(removed == len(pins))
        audit(db, actor, pid, "incident.release_pins", iid, sha256=release_digest, **review)
        return dict(incident_id=iid, released=removed, sha256=release_digest)

    return once(db, actor, "release-pins:" + release_digest, [pid, iid, release_digest], release)


def referenced(db, snap):
    return db.execute("SELECT 1 FROM hub_point_reference WHERE point_id=%s LIMIT 1", (snap,)).fetchone()


def expire_captures(db, pid, eid, candidates):
    """Lock in Point order, then read references again in a fresh statement snapshot."""
    rows = db.execute(
        """SELECT p.id FROM hub_point p JOIN hub_capture c
           ON c.point_id=p.id AND c.environment_id=p.environment_id
        WHERE p.project_id=%s AND p.environment_id=%s AND p.id=ANY(%s)
        AND p.status='ready' AND p.expires_at IS NULL
        ORDER BY p.id FOR UPDATE OF p SKIP LOCKED""",
        (pid, eid, candidates),
    ).fetchall()
    if not rows:
        return set()
    expired = db.execute(
        """UPDATE hub_point p SET expires_at=clock_timestamp()
        WHERE p.id=ANY(%s) AND NOT EXISTS (
            SELECT 1 FROM hub_point_reference r WHERE r.point_id=p.id)
        RETURNING id""",
        ([r["id"] for r in rows],),
    )
    return {r["id"] for r in expired}


def collect(db, pid, now=None):
    """Fence expired points before external deletion. A retained borrower blocks reclamation."""
    now = now or _now(db)
    release_expired(db, now, pid=pid)
    db.execute(
        """UPDATE hub_environment e SET status='expired',source_point=NULL
        FROM hub_archive a WHERE e.project_id=%s AND a.environment_id=e.id AND a.status='cleanup_due'
        AND e.status='suspended' AND NOT EXISTS (SELECT 1 FROM hub_resource r
            WHERE r.environment_id=e.id AND r.released_at IS NULL)""",
        (pid,),
    )
    points = db.execute(
        """SELECT p.id FROM hub_point p WHERE p.project_id=%s AND p.status='ready'
        AND (p.expires_at<=%s OR EXISTS (SELECT 1 FROM hub_archive a WHERE a.point_id=p.id
          AND a.status='cleanup_due')) ORDER BY p.id FOR UPDATE SKIP LOCKED""",
        (pid, now),
    ).fetchall()
    if points:
        # Point locks fence new borrowers. Recheck existing ones in this statement.
        db.execute(
            """WITH due AS (
              UPDATE hub_point p SET status='removing'
              FROM unnest(%s::text[],%s::text[]) AS jobs(point_id,request_key)
              WHERE p.id=jobs.point_id AND NOT EXISTS (
                SELECT 1 FROM hub_point_reference r WHERE r.point_id=p.id)
              RETURNING p.id,jobs.request_key
            ) INSERT INTO hub_point_removal(point_id,request_key) SELECT id,request_key FROM due""",
            ([p["id"] for p in points], [uid("remove") for _ in points]),
        )
    return db.execute(
        """SELECT r.point_id,r.request_key FROM hub_point_removal r JOIN hub_point p
        ON p.id=r.point_id WHERE p.project_id=%s AND p.status='removing' AND r.receipt IS NULL
        ORDER BY coalesce(r.last_attempt_at,r.requested_at),r.point_id""",
        (pid,),
    ).fetchall()


def reclaim(database, access, provider):
    """Provider.remove must be idempotent by key and fail closed on live references."""
    pid = access.project_id
    with database.connect() as db, db.transaction():
        require(grant(db, access.actor_id, pid, "owner") == access)
        jobs = collect(db, pid)
    for job in jobs:
        snap, key = job["point_id"], job["request_key"]
        with database.connect() as db, db.transaction():
            require(grant(db, access.actor_id, pid, "owner") == access)
            if not db.execute(
                """UPDATE hub_point_removal SET last_attempt_at=clock_timestamp()
                WHERE point_id=%s AND request_key=%s AND receipt IS NULL""",
                (snap, key),
            ).rowcount:
                continue
        receipt = provider.lookup(pid, snap, key)
        if receipt is None:
            with database.connect() as db, db.transaction():
                require(grant(db, access.actor_id, pid, "owner") == access)
            receipt = provider.remove(pid, snap, key)
        require(
            receipt
            and receipt.get("project_id") == pid
            and receipt.get("point_id") == snap
            and receipt.get("request_key") == key
            and receipt.get("removed") is True,
            409,
            "unknown",
            "No confirmed removal",
        )
        with database.connect() as db, db.transaction():
            changed = db.execute(
                """UPDATE hub_point_removal SET receipt=%s WHERE point_id=%s
                AND request_key=%s AND receipt IS NULL RETURNING point_id""",
                (Jsonb(receipt), snap, key),
            ).fetchone()
            if changed:
                db.execute(
                    "UPDATE hub_point SET status='removed' WHERE id=%s AND project_id=%s", (snap, pid)
                )
                db.execute("UPDATE hub_archive SET status='removed' WHERE point_id=%s", (snap,))
                audit(db, access.actor_id, pid, "expired", snap, request_key=key)
    return len(jobs)
