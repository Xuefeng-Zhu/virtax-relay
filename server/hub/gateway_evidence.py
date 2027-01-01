"""Bounded request evidence from the current, independently observed production gateway.

Only the trusted worker can reach the gateway reader. Its read-only request_samples
method must check the deployed containers and active route before and after reading.
Never keep a control transaction open while waiting for the runtime.
"""

import json
import re
import time

from .catalog import environment
from .identity import digest
from .runtime import _deployed, _manifest
from .telemetry import MAX_AGE, MAX_BATCH

FIELDS = {
    "target",
    "method",
    "status",
    "timeout",
    "observed_at",
    "duration_ms",
    "trace_id",
    "span_id",
    "epoch",
}


def _valid_id(value, size):
    return (
        isinstance(value, str)
        and len(value) == size
        and re.fullmatch("[0-9a-f]+", value)
        and value != "0" * size
    )


def _pair(line, binding, now):
    if not isinstance(line, str) or len(line) > 512:
        return None

    def unique(fields):
        data = dict(fields)
        if len(data) != len(fields):
            raise ValueError("Ambiguous gateway fields")
        return data

    try:
        row = json.loads(line, object_pairs_hook=unique)
    except ValueError:
        return None
    if not isinstance(row, dict) or row.keys() not in (FIELDS, FIELDS | {"parent_span_id"}):
        return None
    actual = binding["actual"]
    kind = "api" if row["target"] == actual["target"] else "web"
    parent = {}
    if "parent_span_id" in row:
        value = row["parent_span_id"]
        if kind != "api" or not _valid_id(value, 16) or value == row["span_id"]:
            return None
        parent["parent_span_id"] = value
    status, stamp, elapsed = row["status"], row["observed_at"], row["duration_ms"]
    if not (
        row["target"] in ("web", actual["target"])
        and row["epoch"] == actual["gateway"]["epoch"]
        and row["method"] in ("GET", "POST")
        and type(status) is int
        and 100 <= status <= 599
        and type(row["timeout"]) is bool
        and (not row["timeout"] or status == 503)
        and type(stamp) is int
        and 0 <= now - stamp < MAX_AGE
        and type(elapsed) is int
        and 0 <= elapsed <= 3_600_000
        and _valid_id(row["trace_id"], 32)
        and _valid_id(row["span_id"], 16)
    ):
        return None
    common = dict(
        **binding["scope"],
        service_id=binding["services"][kind],
        observed_at=stamp,
        trace_id=row["trace_id"],
        span_id=row["span_id"],
    )
    # Keep identities independent of poll time and provider order.
    key = (row["trace_id"], row["span_id"])
    result = "timeout" if row["timeout"] else "ok" if status < 400 else "error"
    code = {"ok": "request_ok", "timeout": "request_timeout", "error": "request_failed"}[result]
    return (
        dict(**common, id=digest(["gateway-log", *key])[:32], kind="log", code=code),
        dict(
            **common,
            id=digest(["gateway-span", *key])[:32],
            kind="span",
            operation="http",
            status=result,
            duration_ms=elapsed,
            **parent,
        ),
    )


class GatewayEvidence:
    def __init__(self, database, reader):
        self.database, self.reader = database, reader
        self.scope = tuple(reader.scope)

    def _binding(self, pid):
        with self.database.connect() as db:
            env = environment(db, pid)
            eid, gen, rid = env["id"], env["generation"], env["revision_id"]
            if self.scope != (pid, eid, gen) or not rid or env["status"] != "ready":
                return None
            # Keep interventions in the ordering. They invalidate the previous
            # binding even when the generation and approved revision did not change.
            row = db.execute(
                """SELECT CASE WHEN kind='deploy' OR receipt->>'recovery'='succeeded'
                THEN receipt->'actual' END AS actual FROM hub_operation
                WHERE project_id=%s AND environment_id=%s AND generation=%s
                AND kind IN ('deploy','recover') AND status='completed'
                AND NOT EXISTS (SELECT 1 FROM hub_production_write WHERE environment_id=%s)
                ORDER BY created_at DESC,id DESC LIMIT 1""",
                (pid, eid, gen, eid),
            ).fetchone()
            if not row or not row["actual"]:
                return None
            actual = row["actual"]
            rev = _manifest(db, pid, rid)
            if not (
                actual.get("gateway")
                and actual.get("project_id") == pid
                and actual.get("environment_id") == eid
                and actual.get("generation") == gen
                and actual.get("revision_id") == rev["id"]
                and _deployed(actual, rev)
            ):
                return None
            services = {
                s["name"]: s["id"]
                for s in db.execute(
                    "SELECT name,id FROM hub_service WHERE project_id=%s AND name IN ('web','api')",
                    (pid,),
                )
            }
            if services.keys() != {"web", "api"}:
                return None
            for name, sid in services.items():
                observed = env["observed"].get(sid, {})
                if any(observed.get(k) != actual["services"][name][k] for k in ("version", "image")):
                    return None
            return dict(
                scope=dict(project_id=pid, environment_id=eid, generation=gen, revision_id=rid),
                services=services,
                actual=actual,
            )

    def evidence(self, project_id):
        if project_id != self.scope[0] or tuple(self.reader.scope) != self.scope:
            return []
        binding = self._binding(project_id)
        if not binding:
            return []
        lines = self.reader.request_samples(binding["actual"])
        if tuple(self.reader.scope) != self.scope or self._binding(project_id) != binding:
            return []
        now, events, seen = int(time.time()), [], set()
        # Retain complete log/span pairs. Leave room for a separate recovery index.
        for line in reversed(lines[-200:]):
            pair = _pair(line, binding, now)
            if pair and pair[0]["id"] not in seen:
                events.append(pair)
                seen.add(pair[0]["id"])
                if len(events) >= (MAX_BATCH - 1) // 2:
                    break
        return [event for pair in reversed(events) for event in pair]
