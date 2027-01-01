"""Offline verified attribution. No implicit membership based on a legacy profile."""

from psycopg.types.json import Jsonb

from scripts.verify_workstream import check_ledger

from .identity import digest, require


def import_line(db, project_id, tenant, line_id, expected_digest):
    """The operator provides a per-line digest from the original tenant's export inventory."""
    require(db.execute("SELECT mode FROM hub_ledger").fetchone()["mode"] == "attached")
    row = require(
        db.execute(
            """SELECT data FROM ws_lines WHERE tenant=%s AND id=%s AND data->>'id'=id
        FOR SHARE""",
            (tenant, line_id),
        ).fetchone()
    )["data"]
    require(digest(row) == expected_digest, 409, "changed", "Source inventory changed")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (tenant + ":" + line_id,))
    other = db.execute(
        """SELECT 1 FROM hub_history WHERE tenant=%s AND old_id=%s AND project_id<>%s""",
        (tenant, line_id, project_id),
    ).fetchone()
    require(not other, 409, "attribution", "Original record already attributed")
    results = []
    for v in row["versions"]:
        if v.get("stage") in ("queued", "running", "claimed", "evaluating"):
            continue
        number = v.get("number")
        if not isinstance(number, int) or number < 1:
            continue
        status = "needs_review"
        if v.get("approved_by") == tenant + "-owner":
            try:
                check_ledger({"id": line_id, "version": v})
                status = "read_only"
            except (KeyError, ValueError, TypeError, IndexError):
                pass
        current = db.execute(
            """INSERT INTO hub_history(project_id,tenant,old_id,version,digest,evidence,status,href)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(tenant,old_id,version)
            DO UPDATE SET status=CASE WHEN hub_history.digest=excluded.digest THEN hub_history.status ELSE 'needs_review' END
            RETURNING status""",
            (
                project_id,
                tenant,
                line_id,
                number,
                digest(v),
                Jsonb(v),
                status,
                f"#/tasks/{line_id}?v={number}",
            ),
        ).fetchone()
        results.append(current["status"])
    return results
