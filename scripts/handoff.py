"""Single-owner local review of a fixed native result.

Only the final ZIP needs approval. Source inspection and the worker's file
download remain available. No review operation is sent to the worker or CI.
"""

import hashlib
import io
import json
import re
import zipfile
from datetime import UTC, datetime

import psycopg
from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from scripts import byoc_web
from server import workload
from server.db import uid
from server.web_pool import PULSE_GRACE

PATH = re.compile(rf"/api/jobs/(?P<rid>{byoc_web.RID})/handoff(?P<export>/export)?")
APPROVAL = re.compile(r"handoff_[a-f0-9]{32}")
STALE = "Review the current selection, policy and connected worker before approving a handoff."


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: str = Field(pattern=rf"^{byoc_web.RID}$")
    branch_id: str = Field(pattern=r"^br_[0-9a-f]{32}$")
    generation: int = Field(ge=1, lt=2**31)
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    policy_version: int = Field(ge=1, lt=2**31)
    pool_generation: int = Field(ge=1, lt=2**31)


def read(path):
    response = byoc_web.forward("GET", path, None, None)
    if response.status_code != 200:
        if response.status_code >= 500:
            raise HTTPException(503, "Worker link offline. Reconnect and review the run.")
        raise HTTPException(409, STALE)
    return response.body


def verified(rid):
    # All paths are constructed here, never taken from the request body.
    # Read bytes first and close with fresh workspace + run observations.
    raw = read(f"/api/runs/{rid}/artifact")
    workspace = json.loads(read("/api/workspace"))
    detail = json.loads(read(f"/api/jobs/{rid}"))
    (pool,) = workspace["pools"]
    (node,) = pool["nodes"]
    job, run = detail["job"], detail["run"]
    placement, policy, item = job["placement"], run["policy"], run["selected"]
    (branch,) = [b for b in run["branches"] if b["id"] == item["branch_id"]]
    (machine,) = [r for r in run["resources"] if r["id"] == branch["machine_id"]]
    (select,) = [op for op in run["operations"] if op["kind"] == "select"]
    state = branch["state"]
    # Only execute our own local test oracle. Never execute downloaded code.
    expected = workload.execute("robust")
    now = datetime.now(UTC)
    age = (now - datetime.fromisoformat(pool["last_seen"])).total_seconds()
    if not (
        workspace["profile"] == byoc_web.PROFILE
        and workspace["tenant"] == "atlas"
        and workspace["role"] == "owner"
        and workspace["simulated"] is False
        and pool["id"] == placement["pool_id"] == "linux"
        and pool["status"] == placement["status"] == "ready"
        and pool["generation"] == placement["generation"]
        and -1 <= age < PULSE_GRACE
        and node["id"] == placement["node_id"] == branch["worker_id"] == "worker-0"
        and node["health"] == "alive"
        and node["membership"] == "serving"
        and node["placement"] == "included"
        and run["single_server"] is True
        and run["provider"] == "virtax"
        and run["tenant"] == "atlas"
        and run["task"] == "duration"
        and job["manifest"]["task"] == "duration"
        and job["manifest"]["model"] == "fixture"
        and job["manifest"]["artifact"] == "duration.py"
        and not job.get("intermission")
        and job["id"] == run["id"] == policy["run_id"] == item["run_id"] == branch["run_id"] == rid
        and job["status"] == "review"
        and job["unresolved"] is False
        and now < datetime.fromisoformat(run["deadline_at"])
        and policy["allowed"] is True
        and run["budget"] == {"limit": 1, "spent": 0, "held": 0}
        and not run["receipts"]
        and not run["reservations"]
        and all(op["status"] == "succeeded" and op["run_id"] == rid for op in run["operations"])
        and select["params"] == {"branch_id": branch["id"], "generation": item["generation"]}
        and machine["kind"] == "machine"
        and machine["run_id"] == rid
        and machine["destroyed"] is False
        and machine["removing"] is False
        and branch["phase"] == "running"
        and branch["name"] == "candidate-b"
        and branch["generation"] == item["generation"]
        and expected["passed"] == expected["total"] == 8
        and all(
            state[k] == expected[k] for k in ("strategy", "source", "sha256", "tests", "passed", "total")
        )
        and raw == item["source"].encode() == expected["source"].encode()
        and hashlib.sha256(raw).hexdigest() == item["sha256"] == expected["sha256"]
    ):
        raise HTTPException(409, STALE)
    return Binding(
        run_id=rid,
        branch_id=branch["id"],
        generation=item["generation"],
        artifact_sha256=item["sha256"],
        policy_version=policy["version"],
        pool_generation=pool["generation"],
    ), raw


# The gateway has its own private Fleet database. Keep handoff records
# independent of local emulator jobs and the remote, single-use worker ledger.
SCHEMA = """
CREATE TABLE native_handoffs (
    id text PRIMARY KEY, binding jsonb NOT NULL UNIQUE,
    approved_at timestamptz NOT NULL DEFAULT clock_timestamp(), actor text NOT NULL
);
CREATE TABLE native_handoff_requests (
    key text PRIMARY KEY, approval_id text NOT NULL REFERENCES native_handoffs
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON native_handoffs
    FOR EACH ROW EXECUTE FUNCTION relay_immutable();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON native_handoff_requests
    FOR EACH ROW EXECUTE FUNCTION relay_immutable();
"""


def receipt(database, binding, key):
    with database.connect() as db, db.transaction():
        # Serialize first use and deduplicate repeated clicks, including a new
        # intent key for an already-approved exact binding.
        db.execute("SELECT pg_advisory_xact_lock(204197)")
        if not db.execute("SELECT to_regclass('native_handoffs') AS ledger").fetchone()["ledger"]:
            if not key:
                return None
            db.execute(SCHEMA)
        encoded = Jsonb(binding.model_dump())
        row = db.execute(
            "SELECT id, approved_at, actor FROM native_handoffs WHERE binding=%s", (encoded,)
        ).fetchone()
        if key:
            prior = db.execute(
                "SELECT approval_id FROM native_handoff_requests WHERE key=%s", (key,)
            ).fetchone()
            if prior and (not row or prior["approval_id"] != row["id"]):
                raise HTTPException(409, "That approval key was used for a different selection.")
            if not row:
                row = db.execute(
                    """INSERT INTO native_handoffs(id,binding,actor) VALUES (%s,%s,%s)
                       RETURNING id,approved_at,actor""",
                    (uid("handoff"), encoded, byoc_web.PROFILE),
                ).fetchone()
            if not prior:
                db.execute("INSERT INTO native_handoff_requests VALUES (%s,%s)", (key, row["id"]))
        if row:
            return dict(row, approved_at=row["approved_at"].astimezone(UTC).isoformat())


def respond(database, rid, intent, key, export_id):
    try:
        current, raw = verified(rid)
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        raise HTTPException(409, STALE) from None
    if intent is not None and intent != current:
        raise HTTPException(409, STALE)
    try:
        approval = receipt(database, current, key)
    except psycopg.Error:
        raise HTTPException(503, "Local approval ledger unavailable. Check the run again.") from None
    result = dict(binding=current.model_dump(), approval=approval)
    if not export_id:
        return JSONResponse(result)
    if not approval or approval["id"] != export_id:
        raise HTTPException(409, "Approve this exact handoff before exporting.")
    report = dict(
        result,
        scope="local-handoff",
        provider="virtax",
        task="duration",
        model="fixture",
        branch="candidate-b",
        file="duration.py",
        passed=8,
        total=8,
        published=False,
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(zipfile.ZipInfo("duration.py"), raw)
        archive.writestr(zipfile.ZipInfo("approval.json"), json.dumps(report, indent=2) + "\n")
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="relay-handoff.zip"'},
    )


async def endpoint(request, match, fleet, lock):
    h, rid = request.headers, match["rid"]
    keys = h.getlist("idempotency-key")
    ids = h.getlist("x-relay-approval")
    lengths = h.getlist("content-length")
    intent = key = export_id = None
    if request.method == "POST":
        if (
            len(keys) != 1
            or not byoc_web.KEY.fullmatch(keys[0])
            or ids
            or h.getlist("content-type") != ["application/json"]
            or len(lengths) != 1
            or not re.fullmatch("[0-9]{1,4}", lengths[0])
            or not 2 <= int(lengths[0]) <= byoc_web.MAX_REQUEST
        ):
            raise HTTPException(400, "A scoped intent key and bounded JSON selection are required.")
        raw = await request.body()
        try:
            if len(raw) != int(lengths[0]):
                raise ValueError
            intent = Binding.model_validate(
                json.loads(raw.decode(), object_pairs_hook=byoc_web.unique_object)
            )
        except (ValueError, RecursionError):
            raise HTTPException(400, "Expected the exact handoff selection.") from None
        if intent.run_id != rid:
            raise HTTPException(409, STALE)
        key = keys[0]
    else:
        if keys or lengths not in ([], ["0"]) or (ids and not match["export"]):
            raise HTTPException(400, "Expected an observation only.")
        if match["export"]:
            if len(ids) != 1 or not APPROVAL.fullmatch(ids[0]):
                raise HTTPException(400, "The handoff approval ID is required.")
            export_id = ids[0]
    if fleet is None:
        raise HTTPException(503, "Local approval ledger unavailable.")
    async with lock:
        return await run_in_threadpool(respond, fleet.database, rid, intent, key, export_id)
