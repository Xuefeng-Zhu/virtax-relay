"""Read business impact independently of recovery, release approval and compensation writes."""

import re
from copy import deepcopy

from .catalog import environment, record, service
from .development import note
from .identity import digest, grant, require


def _request(db, incident):
    pid = incident["project_id"]
    gate = db.execute(
        """SELECT epoch FROM hub_feature WHERE project_id=%s AND feature='compensation'
        AND enabled FOR SHARE""",
        (pid,),
    ).fetchone()
    env = environment(db, pid)
    signal = incident["internal"]
    if (
        not gate
        or incident["status"] == "closed"
        or incident["compensation_status"] in ("executing", "unknown")
        or signal.get("kind") != "missing_order"
        or not signal.get("objects")
        or incident["environment_id"] != env["id"]
        or env["status"] != "ready"
        or not env["revision_id"]
        or incident["production_version"] != env["revision_id"]
        or db.execute(
            "SELECT 1 FROM hub_production_write WHERE environment_id=%s", (env["id"],)
        ).fetchone()
    ):
        return None
    return dict(
        project_id=pid,
        incident_id=incident["id"],
        environment_id=env["id"],
        generation=env["generation"],
        production_version=env["revision_id"],
        incident_version=incident["incident_version"],
        service_id=incident["service_id"],
        service_version=service(db, pid, incident["service_id"])["version"],
        epoch=gate["epoch"],
        kind=signal["kind"],
        objects=sorted(signal["objects"]),
    )


def _latest(db, iid):
    return db.execute("SELECT * FROM hub_impact WHERE incident_id=%s FOR SHARE", (iid,)).fetchone()


def current(db, incident, *, closing=False, fingerprint=None):
    """Manual scopes predate readers and still have their own approval and receipt checks."""
    last = _latest(db, incident["id"])
    if not last:
        return True
    if not last["verified"] or last["request_digest"] != digest(_request(db, incident)):
        return False
    if closing:
        return last["fingerprint"] is None
    return (
        last["version"] == incident["version"]
        and last["fingerprint"] is not None
        and (fingerprint is None or last["fingerprint"] == fingerprint)
    )


def _validate(request, result):
    require(
        isinstance(result, dict)
        and result.get("request_digest") == digest(request)
        and result.get("complete") is True
        and result.get("action") == "reconcile_order"
        and isinstance(result.get("items"), list),
        409,
        "impact",
        "Incomplete impact analysis",
    )
    ids = result["items"]
    require(
        all(type(i) is str and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", i) for i in ids)
        and len(set(ids)) == len(ids)
        and set(ids).issubset(request["objects"]),
        409,
        "impact",
        "Unexpected business records",
    )
    return sorted(ids)


def _save(db, row, request, ids):
    from .operations import scope_compensation

    pid, iid = row["project_id"], row["id"]
    version = row["version"]
    fingerprint = None
    if ids:
        require(
            not db.execute(
                """SELECT 1 FROM hub_compensation WHERE incident_id=%s AND status='completed'
            AND action='reconcile_order' AND item_id=ANY(%s)""",
                (iid, ids),
            ).fetchone(),
            409,
            "impact",
            "A previously applied compensation requires investigation",
        )
        version = scope_compensation(db, pid, iid, "reconcile_order", ids)
        fingerprint = digest([iid, "reconcile_order", ids])
    elif row["compensation_status"] == "review":
        db.execute(
            """UPDATE hub_review SET status='superseded' WHERE project_id=%s
            AND kind='compensation' AND target_id=%s AND status='pending'""",
            (pid, iid),
        )
        version += 1
        db.execute(
            """UPDATE hub_incident SET version=%s,compensation_status=NULL,
            compensation_count=NULL,resolved=false,updated_at=now() WHERE id=%s""",
            (version, iid),
        )
        note(db, pid, iid, "No affected orders remain. The previous review was withdrawn.")
    db.execute(
        """INSERT INTO hub_impact(incident_id, version, request_digest, fingerprint, verified)
        VALUES (%s,%s,%s,%s,true) ON CONFLICT(incident_id) DO UPDATE SET
        version=excluded.version,request_digest=excluded.request_digest,
        fingerprint=excluded.fingerprint,verified=true,checked_at=clock_timestamp()""",
        (iid, version, digest(request), fingerprint),
    )
    return version


def refresh(database, actor, pid, iid, reader):
    """No open transaction while a registered project adapter reads business data."""
    with database.connect() as db, db.transaction():
        access = grant(db, actor, pid, "owner")
        row = record(db, pid, "incidents", iid, lock=True)
        request = _request(db, row)
        previous = _latest(db, iid)
        if not request or (not previous and row["compensation_status"] is not None):
            return None
        if (
            row["resolved"]
            and previous
            and previous["verified"]
            and previous["request_digest"] == digest(request)
        ):
            return None
        if not previous:
            db.execute(
                """INSERT INTO hub_impact(incident_id,version,request_digest,verified)
                VALUES (%s,%s,%s,false)""",
                (iid, row["version"], digest(request)),
            )
            previous = _latest(db, iid)
    try:
        ids = _validate(request, reader(deepcopy(request)))
        with database.connect() as db, db.transaction():
            require(grant(db, actor, pid, "owner") == access)
            updated = record(db, pid, "incidents", iid, lock=True)
            if (
                updated["version"] != row["version"]
                or request != _request(db, updated)
                or _latest(db, iid) != previous
            ):
                return None
            return _save(db, updated, request, ids)
    except Exception:
        # Never let an earlier result authorize a write after an inconclusive scan.
        if previous:
            with database.connect() as db, db.transaction():
                db.execute(
                    """UPDATE hub_impact SET verified=false WHERE incident_id=%s AND version=%s
                    AND checked_at=%s""",
                    (iid, previous["version"], previous["checked_at"]),
                )
        raise
