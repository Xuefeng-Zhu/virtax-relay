"""Read-only, case-bound diagnostic tools for an operator's investigation adapter."""

from ..hub_incidents import IncidentError, diagnose, local_call, record
from .capacity import _host
from .identity import Problem, digest, require
from .lifecycle import epoch


def recordings(source, report):
    """Project a scoped trace into the receipt. Never attach raw provider records."""
    pairs = source.get("recordings", [])
    require(isinstance(pairs, list), 409, "trace", "Invalid investigation trace")
    clean = []
    for pair in pairs:
        require(isinstance(pair, dict), 409, "trace", "Invalid recording")
        try:
            item = record(pair.get("request"), pair.get("response"))
        except IncidentError:
            raise Problem(409, "trace", "Invalid recording") from None
        require(
            str(item["request"]["order_id"]) in report["orders"],
            409,
            "trace",
            "Recording outside captured orders",
        )
        # Keep duplicates. A repeated match must remain ambiguous.
        clean.append(item)
    return clean


def evidence(db, pid, iid, expected):
    """Only the still-pinned, live investigation that produced this receipt may answer."""
    rows = db.execute(
        """SELECT v.diagnostics, c.host_id, prod.observed->>'host' AS production_host,
            o.receipt, a.detail->>'receipt_digest' AS audit_digest
            FROM hub_incident i
            JOIN hub_investigation v ON v.incident_id=i.id
            JOIN hub_environment prod ON prod.id=i.environment_id AND prod.project_id=i.project_id
            JOIN hub_environment e ON e.id=v.environment_id AND e.project_id=i.project_id
            JOIN hub_capacity c ON c.environment_id=e.id AND c.node_id=v.node_id
            JOIN hub_point p ON p.id=v.point_id AND p.project_id=i.project_id
            JOIN hub_point_pin pin ON pin.point_id=p.id AND pin.owner_id=i.id
            JOIN hub_resource r ON r.environment_id=e.id AND r.generation=e.generation
            JOIN hub_operation o ON o.environment_id=e.id AND o.generation=e.generation
            JOIN hub_audit a ON a.project_id=o.project_id AND a.object_id=o.id
                AND a.actor_id=o.actor_id AND a.event='completed'
            WHERE i.project_id=%s AND i.id=%s AND i.status='investigating'
            AND i.internal->>'investigation_id'=e.id AND e.kind='investigation' AND e.status='ready'
            AND prod.kind='production' AND p.environment_id=prod.id AND e.source_point=p.id
            AND e.revision_id=p.revision_id AND p.revision_id=i.incident_version
            AND pin.kind IN ('before','additional') AND p.status='ready'
            AND (p.expires_at IS NULL OR p.expires_at>clock_timestamp())
            AND c.state='active' AND r.kind='vm' AND r.released_at IS NULL
            AND o.kind='investigate' AND o.status='completed' AND o.external_id=r.external_id
            AND o.intent->>'incident_id'=i.id AND o.receipt->>'point_id'=p.id
            AND o.receipt->>'node_id'=c.node_id AND o.receipt->'diagnostics'=v.diagnostics
            AND v.diagnostics->>'evidence_digest'=%s LIMIT 2 FOR SHARE""",
        (pid, iid, expected),
    ).fetchall()
    require(
        len(rows) == 1 and rows[0]["audit_digest"] == digest(rows[0]["receipt"]),
        409,
        "evidence",
        "Investigation evidence is unavailable or has changed",
    )
    (row,) = rows
    host = _host(row["production_host"])
    require(
        host
        and host != row["host_id"] == _host(row["receipt"].get("host"))
        and row["diagnostics"].get("investigable") is True,
        409,
        "isolation",
        "Investigation placement cannot be verified",
    )
    return row["diagnostics"]


def bind(controller, iid, expected):
    """Return only a scoped callable. Never return a connection, a guest, or the raw trace."""
    with controller._transaction() as (db, owner):
        require(not controller._closed)
        version = epoch(db, owner.project_id, "investigate")
        evidence(db, owner.project_id, iid, expected)

    def read(tool, *, order_id=None, request=None, origin=None, phase=None, allow_mock=False):
        with controller._transaction() as (db, current):
            require(
                not controller._closed
                and current == owner
                and epoch(db, owner.project_id, "investigate") == version,
                403,
                "revoked",
                "Investigation access changed",
            )
            report = evidence(db, owner.project_id, iid, expected)
            if tool == "replay":
                if not isinstance(request, dict) or str(request.get("order_id")) not in report["orders"]:
                    return {"mode": "blocked", "reason": "scope"}
                return local_call(
                    report,
                    request,
                    report.get("recordings", []),
                    origin=origin,
                    phase=phase,
                    allow_mock=allow_mock,
                )
            return diagnose(report, tool, order_id=order_id)

    return read
