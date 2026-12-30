"""Workstreams: scoped local demonstration service (synthetic design).

Fixed author-created feature request (fortnight / fortnights / fn / ftn
abbreviations, 2-5 acceptance rows, optional single 'repair' correction for
branch B only) evaluated against a recorded public library of Vibe 5 Flash
patches for MIT vercel/ms pinned at 1c6264b795492e8fdecbc82cb8802fcfbfc08d26.
Local POSIX fork in an isolated helper plus explicit filesystem copies, with
independent Node checks on the controller. No network, no billable operations,
no new inference, no GitHub writes, no VM or native Point in local mode.
Workstream definitions are durable here. Fleet dispatches through the shared run ledger.
"""

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Literal

import fastapi
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from . import compute, controller, line_ledger, line_records, line_runtime
from .access import Access
from .db import policy
from .execution import snapshot, workstream_plan
from .jobs import event
from .task_view import task_view

ADVISORY_LOCK = 204185
BASE_PIN = "1c6264b795492e8fdecbc82cb8802fcfbfc08d26"
PUBLIC_REVISION = "vibe5-flash-recorded-public-patches@" + BASE_PIN
TITLE = "Parse fortnight durations"
ID_RE = re.compile(r"^ws_[0-9a-f]{32}$")
IDEM_RE = re.compile(
    r"^relay\.ui1:([A-Za-z0-9._-]+):([A-Za-z0-9._-]+):"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)
INTERNAL_VERSION_KEYS = ("reservations",)


def plan(repair):
    return workstream_plan(repair)


def _now():
    return datetime.now(timezone.utc).isoformat()


def digest(v):
    """Stable sha256 over the version's semantic fields plus the fixed public revision."""
    payload = {
        "number": v["number"],
        "examples": v["examples"],
        "repair": v["repair"],
        "pool_id": v["pool_id"],
        "pool_generation": v["pool_generation"],
        "revision": PUBLIC_REVISION,
        "proposals": [line_runtime._ARCHIVE_A[1], line_runtime._ARCHIVE_B[1]],
        "tasks": plan(v["repair"]),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _fingerprint(action, path, body):
    blob = json.dumps(
        {"action": action, "path": path, "body": body},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _public(db, actor, data):
    """Strip internal run-accounting keys so responses match the Stream contract."""
    out = dict(data)
    out["versions"] = [
        {k: v for k, v in ver.items() if k not in INTERNAL_VERSION_KEYS} for ver in data["versions"]
    ]
    active = [v["run_id"] for v in out["versions"] if v.get("engine") == "fleet" and v.get("run_id")]
    observed = line_ledger.observations(db, actor.tenant, active)
    for v in out["versions"]:
        rid = v.get("run_id")
        if not rid:
            continue
        report = v.get("report")
        checkpoints = []
        if report and v.get("engine") == "fleet":
            versions = db.execute(
                """SELECT b.id,b.name,b.generation,c.id AS checkpoint_id,c.branch_id,c.generation AS origin
                   FROM branches b JOIN runs r ON r.id=b.run_id
                   JOIN checkpoints c ON c.id=b.checkpoint_id AND c.run_id=r.id
                   WHERE r.id=%s AND r.tenant=%s AND b.binding='posix' AND c.binding='posix'""",
                (rid, actor.tenant),
            ).fetchall()
            if versions:
                source = versions[0]
                checkpoints.append(
                    dict(
                        id=source["checkpoint_id"],
                        kind="local-fork",
                        readiness="exhausted",
                        restored_verified=False,
                        branch_id=source["branch_id"],
                        generation=source["origin"],
                    )
                )
                ids = {row["name"]: dict(id=row["id"], generation=row["generation"]) for row in versions}
                report = report | {"branches": [b | ids[b["name"]] for b in report["branches"]]}
        v["execution"] = snapshot(
            rid,
            "workstream",
            v["stage"],
            spec=v,
            report=report,
            revision=BASE_PIN,
            events=observed[rid]["events"] if rid in observed else v["events"],
            status=observed[rid]["status"] if rid in observed else None,
            selected=v.get("selection"),
            checkpoints=checkpoints,
        )
    out["task"] = task_view(out, BASE_PIN)
    return out


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class ExampleIn(_Strict):
    input: str
    expected: int


class CreateBody(_Strict):
    examples: list[ExampleIn]
    repair: bool
    pool_id: Literal["linux", "cluster"]
    pool_generation: int


class ReviseBody(CreateBody):
    version: int
    digest: str


class VersionBody(_Strict):
    version: int
    digest: str


class SelectBody(VersionBody):
    branch: Literal["A", "B"]
    sha256: str


class Service:
    def __init__(self, database):
        self.database = database
        self._started = False

    # ---- migration (explicitly called once at startup) -------------------
    def start(self):
        if self._started:
            return
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            db.execute(
                "CREATE TABLE IF NOT EXISTS ws_lines ("
                "tenant text NOT NULL, id text NOT NULL, data jsonb NOT NULL, "
                "created_at timestamptz NOT NULL DEFAULT now(), "
                "PRIMARY KEY (tenant, id))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS ws_actions ("
                "tenant text NOT NULL, key text NOT NULL, fingerprint text NOT NULL, "
                "id text NOT NULL, PRIMARY KEY (tenant, key))"
            )
            # Reconcile orphaned running claims to held, referencing old attempts.
            rows = db.execute("SELECT tenant, id, data FROM ws_lines FOR UPDATE").fetchall()
            for row in rows:
                data = row["data"]
                changed = False
                for v in data.get("versions", []):
                    if v.get("stage") == "running":
                        if v.get("engine") == "fleet":
                            self._close(db, v["run_id"], "held", "Interrupted after dispatch")
                        v["stage"] = "held"
                        v["events"].append(
                            {
                                "kind": "reconciled_held",
                                "at": _now(),
                                "run_id": v.get("run_id"),
                                "reservations": v.get("reservations", []),
                                "spent": v.get("spent", 0),
                            }
                        )
                        changed = True
                if changed:
                    db.execute(
                        "UPDATE ws_lines SET data=%s WHERE tenant=%s AND id=%s",
                        (Jsonb(data), row["tenant"], row["id"]),
                    )
        self._started = True

    # ---- helpers ----------------------------------------------------------
    @staticmethod
    def _role(actor, roles):
        if actor.role not in roles:
            raise fastapi.HTTPException(403, "role not permitted for this action")

    @staticmethod
    def _actor_name(actor):
        return f"{actor.tenant}-{actor.role}"

    def _load(self, db, actor, stream_id, for_update=True):
        if not ID_RE.match(stream_id or ""):
            raise fastapi.HTTPException(404, "workstream not found")
        sql = "SELECT data FROM ws_lines WHERE tenant=%s AND id=%s"
        if for_update:
            sql += " FOR UPDATE"
        row = db.execute(sql, (actor.tenant, stream_id)).fetchone()
        if row is None:
            raise fastapi.HTTPException(404, "workstream not found")
        return row["data"]

    def _save(self, db, actor, stream_id, data):
        db.execute(
            "UPDATE ws_lines SET data=%s WHERE tenant=%s AND id=%s",
            (Jsonb(data), actor.tenant, stream_id),
        )

    def _read(self, actor, stream_id):
        with self.database.connect() as db:
            compute.validate_actor(db, actor)
            return _public(db, actor, self._load(db, actor, stream_id, for_update=False))

    def _dedupe(self, db, actor, key, profile, action, path, body):
        """Return the existing stream id on exact replay, else None. Raises on misuse."""
        if not isinstance(key, str):
            raise fastapi.HTTPException(422, "invalid Idempotency-Key")
        m = IDEM_RE.match(key)
        if not m or m.group(1) != actor.tenant or m.group(2) != actor.role:
            raise fastapi.HTTPException(422, "invalid Idempotency-Key")
        try:
            if uuid.UUID(m.group(3)).version != 4:
                raise ValueError("not a v4 uuid")
        except ValueError:
            raise fastapi.HTTPException(422, "invalid Idempotency-Key")
        if profile != "%s-%s" % (actor.tenant, actor.role):
            raise fastapi.HTTPException(422, "invalid X-Relay-Profile")
        fp = _fingerprint(action, path, body)
        row = db.execute(
            "SELECT fingerprint, id FROM ws_actions WHERE tenant=%s AND key=%s FOR UPDATE",
            (actor.tenant, key),
        ).fetchone()
        if row is not None:
            if row["fingerprint"] != fp:
                raise controller.Conflict("Idempotency-Key already bound to a different request scope")
            return row["id"]
        return None

    def _record(self, db, actor, key, action, path, body, stream_id):
        db.execute(
            "INSERT INTO ws_actions (tenant, key, fingerprint, id) VALUES (%s,%s,%s,%s)",
            (actor.tenant, key, _fingerprint(action, path, body), stream_id),
        )

    @staticmethod
    def _latest(data, body):
        latest = data["versions"][-1]
        if (
            body.version != data["version"]
            or body.version != latest["number"]
            or body.digest != latest["digest"]
            or digest(latest) != latest["digest"]
        ):
            raise controller.Conflict("stale version/digest; only the latest version may be mutated")
        return latest

    @staticmethod
    def _pool_check(db, actor, v):
        gen = compute.require_pool(db, actor, v["pool_id"])
        if gen != v["pool_generation"]:
            raise controller.Conflict("pool generation changed; a fresh version is required")
        return gen

    def _new_version(self, number, body, generation):
        v = {
            "number": number,
            "examples": [e.model_dump() for e in body.examples],
            "repair": body.repair,
            "tasks": plan(body.repair),
            "pool_id": body.pool_id,
            "pool_generation": generation,
        }
        try:
            line_runtime.validate_spec(v)
        except ValueError as exc:
            raise fastapi.HTTPException(422, "invalid examples: %s" % exc)
        v["digest"] = digest(v)
        v.update(
            {
                "stage": "review",
                "approved_by": None,
                "run_id": None,
                "report": None,
                "selection": None,
                "events": [{"kind": "created" if number == 1 else "revised", "at": _now()}],
                "budget": 2 + int(body.repair),
                "spent": 0,
                "reservations": [],
            }
        )
        return v

    @staticmethod
    def _find_version(data, number):
        return next((x for x in data["versions"] if x["number"] == number), None)

    # ---- writes -----------------------------------------------------------
    def create(self, actor, key, profile, body):
        action, path = "create", "/api/workstreams"
        payload = body.model_dump(mode="json")
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            compute.validate_actor(db, actor, lock=True)
            replay = self._dedupe(db, actor, key, profile, action, path, payload)
            if replay is not None:
                return _public(db, actor, self._load(db, actor, replay))
            self._role(actor, {"owner", "operator"})
            gen = compute.require_pool(db, actor, body.pool_id)
            if gen != body.pool_generation:
                raise controller.Conflict("pool_generation is stale")
            v = self._new_version(1, body, gen)
            stream_id = "ws_" + uuid.uuid4().hex
            data = {"id": stream_id, "title": TITLE, "version": 1, "versions": [v]}
            db.execute(
                "INSERT INTO ws_lines (tenant, id, data) VALUES (%s,%s,%s)",
                (actor.tenant, stream_id, Jsonb(data)),
            )
            self._record(db, actor, key, action, path, payload, stream_id)
            return _public(db, actor, data)

    def revise(self, actor, key, profile, stream_id, body):
        action, path = "revise", "/api/workstreams/%s/revise" % stream_id
        payload = body.model_dump(mode="json")
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            compute.validate_actor(db, actor, lock=True)
            replay = self._dedupe(db, actor, key, profile, action, path, payload)
            if replay is not None:
                return _public(db, actor, self._load(db, actor, replay))
            self._role(actor, {"owner", "operator"})
            data = self._load(db, actor, stream_id)
            latest = self._latest(data, body)
            if latest["stage"] in ("queued", "running", "held"):
                raise controller.Conflict("queued, running or held versions cannot be revised")
            gen = compute.require_pool(db, actor, body.pool_id)
            if gen != body.pool_generation:
                raise controller.Conflict("pool_generation is stale")
            new_v = self._new_version(latest["number"] + 1, body, gen)
            if latest["stage"] not in ("selected", "tested"):
                latest["stage"] = "superseded"
                latest["events"].append({"kind": "superseded", "at": _now()})
            data["versions"].append(new_v)
            data["version"] = new_v["number"]
            self._save(db, actor, stream_id, data)
            self._record(db, actor, key, action, path, payload, stream_id)
            return _public(db, actor, data)

    def approve(self, actor, key, profile, stream_id, body):
        action, path = "approve", "/api/workstreams/%s/approve" % stream_id
        payload = body.model_dump(mode="json")
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            compute.validate_actor(db, actor, lock=True)
            replay = self._dedupe(db, actor, key, profile, action, path, payload)
            if replay is not None:
                return _public(db, actor, self._load(db, actor, replay))
            self._role(actor, {"owner"})
            data = self._load(db, actor, stream_id)
            v = self._latest(data, body)
            if v["stage"] != "review":
                raise controller.Conflict("only a review-stage version can be approved")
            self._pool_check(db, actor, v)
            v["stage"] = "approved"
            v["approved_by"] = self._actor_name(actor)
            v["events"].append({"kind": "approved", "at": _now()})
            self._save(db, actor, stream_id, data)
            self._record(db, actor, key, action, path, payload, stream_id)
            return _public(db, actor, data)

    def run(self, actor, key, profile, stream_id, body):
        action, path = "run", "/api/workstreams/%s/run" % stream_id
        payload = body.model_dump(mode="json")
        # Node/Git preflight does not hold a placement lock or start an evaluation.
        # A previously accepted key still replays even if the host changed.
        ready = line_runtime.environment()["ready"]
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            compute.validate_actor(db, actor, lock=True)
            replay = self._dedupe(db, actor, key, profile, action, path, payload)
            if replay is not None:
                return _public(db, actor, self._load(db, actor, replay))
            self._role(actor, {"owner", "operator"})
            data = self._load(db, actor, stream_id)
            v = self._latest(data, body)
            if v["stage"] != "approved" or not v.get("approved_by"):
                raise controller.Conflict("human approval is required before run")
            if not ready:
                raise controller.Conflict("local environment not ready")
            self._pool_check(db, actor, v)
            run_id = "wr_" + uuid.uuid4().hex
            v["engine"] = "fleet"
            v["stage"] = "queued"
            v["run_id"] = run_id
            v["budget"] = 2 + int(bool(v["repair"]))
            v["spent"] = 0
            v["reservations"] = []
            line_ledger.admit(db, actor, key, stream_id, v, PUBLIC_REVISION)
            v["events"].append({"kind": "queued", "at": _now(), "run_id": run_id})
            self._save(db, actor, stream_id, data)
            self._record(db, actor, key, action, path, payload, stream_id)
            return _public(db, actor, data)

    @staticmethod
    def _close(db, rid, stage, reason):
        # Completion releases local capacity. A held intent stays in manual review,
        # with any unknown evaluation's reservation still held, never refunded.
        ops = db.execute(
            """UPDATE fleet_jobs SET status=%s, stage=%s, reason=%s
               WHERE run_id=%s AND status IN ('queued','running') RETURNING operation_id""",
            ("held" if stage == "held" else "completed", stage, reason, rid),
        ).fetchone()
        if not ops:
            raise controller.Conflict("Run already settled")
        if stage == "held":
            db.execute(
                """UPDATE operations SET status='review',finished_at=clock_timestamp(),error=%s
                   WHERE run_id=%s AND status IN ('running','queued')""",
                (reason, rid),
            )
        else:
            controller.finish(db, ops["operation_id"], "succeeded", {"stage": stage})
        event(db, rid, stage, reason)

    def claim(self, db, job):
        """Called under Fleet placement lock; claim once before any process starts."""
        rid = job["run_id"]
        op = db.execute(
            "SELECT * FROM operations WHERE id=%s FOR UPDATE", (job["operation_id"],)
        ).fetchone()
        stream_id = job["manifest"]["stream_id"]
        actor = Access(job["tenant"], op["params"]["role"], fleet=True)
        data = self._load(db, actor, stream_id)
        v = data["versions"][-1]
        if v.get("run_id") != rid:
            self._close(db, rid, "held", "Spec no longer current")
            return False
        try:
            compute.validate_actor(db, actor, lock=True)
            self._role(actor, {"owner", "operator"})
            self._pool_check(db, actor, v)
            if (
                job["expired"]
                or op["kind"] != "evaluate_line"
                or op["attempts"]
                or op["status"] != "queued"
                or v["stage"] != "queued"
                or not v["approved_by"]
                or digest(v) != v["digest"]
                or v["tasks"] != plan(v["repair"])
                or not job["allowed"]
                or policy(db, rid)["version"] != 1
            ):
                raise controller.Conflict("Invalid or interrupted claim")
        except (controller.Conflict, fastapi.HTTPException):
            self._close(db, rid, "held", "Check current authorization or interrupted claim")
            v["stage"] = "held"
            v["events"].append(
                {"kind": "held", "at": _now(), "reason": "Grant or claim no longer current"}
            )
            self._save(db, actor, stream_id, data)
            return False
        db.execute("UPDATE operations SET status='running',attempts=1 WHERE id=%s", (op["id"],))
        v["stage"] = "running"
        v["events"].append({"kind": "run_claimed", "at": _now(), "run_id": rid})
        self._save(db, actor, stream_id, data)
        return True

    def advance(self, run_id):
        """One slot, one bounded process group. Never replay an unresolved claim."""
        with self.database.connect() as db, db.transaction():
            ctx = db.execute(
                """SELECT j.tenant,j.manifest,o.params FROM fleet_jobs j
                   JOIN operations o ON o.id=j.operation_id WHERE j.run_id=%s""",
                (run_id,),
            ).fetchone()
            actor = Access(ctx["tenant"], ctx["params"]["role"], fleet=True)
            stream_id = ctx["manifest"]["stream_id"]
            version = self._load(db, actor, stream_id, for_update=False)["versions"][-1]
        number, run_digest = version["number"], version["digest"]
        report, error = None, None
        try:
            if not line_runtime.environment()["ready"]:
                raise controller.Conflict("local environment not ready")
            with self.database.connect() as db, db.transaction():
                compute.validate_actor(db, actor, lock=True)
                self._pool_check(db, actor, version)
                line_ledger.current(db, actor, stream_id, version, PUBLIC_REVISION)

            def reserve(name, attempt):
                self._reserve(actor, stream_id, number, run_id, run_digest, name, attempt)

            report = line_runtime.execute(version, reserve)
            line_runtime.validate_report(version, report)
        except Exception as exc:  # any failure records held, never success
            error = type(exc).__name__
        self._finalize(actor, stream_id, number, run_id, run_digest, report, error)

    def _reserve(self, actor, stream_id, number, run_id, run_digest, name, attempt):
        """Synchronous durable reservation; rechecks role, grant and claim."""
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            compute.validate_actor(db, actor, lock=True)
            self._role(actor, {"owner", "operator"})
            data = self._load(db, actor, stream_id)
            v = self._find_version(data, number)
            if v is None or v["stage"] != "running" or v.get("run_id") != run_id:
                raise controller.Conflict("run claim is no longer current")
            self._pool_check(db, actor, v)
            if (
                digest(v) != run_digest
                or v["digest"] != run_digest
                or not v.get("approved_by")
                or v["tasks"] != plan(v["repair"])
            ):
                raise controller.Conflict("reviewed plan changed")
            expected = [[k[0], int(k[1])] for k in plan(v["repair"]) if k[0] in "AB"]
            if v["spent"] >= v["budget"] or v["spent"] >= len(expected):
                raise controller.Conflict("reservation budget exhausted")
            if expected[v["spent"]] != [name, attempt]:
                raise controller.Conflict("reservations must be claimed in order")
            line_ledger.current(db, actor, stream_id, v, PUBLIC_REVISION)
            line_ledger.reserve(db, run_id, name, attempt, run_digest)
            v["reservations"].append([name, attempt])
            v["spent"] += 1
            v["events"].append({"kind": "reserved", "at": _now(), "branch": name, "attempt": attempt})
            self._save(db, actor, stream_id, data)

    def _finalize(self, actor, stream_id, number, run_id, run_digest, report, error):
        try:
            with self.database.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
                compute.validate_actor(db, actor, lock=True)
                data = self._load(db, actor, stream_id)
                v = self._find_version(data, number)
                if v is None or v["stage"] != "running" or v.get("run_id") != run_id:
                    raise controller.Conflict("run claim is no longer current")
                if (
                    digest(v) != run_digest
                    or v["digest"] != run_digest
                    or not v["approved_by"]
                    or v["tasks"] != plan(v["repair"])
                ):
                    raise controller.Conflict("version digest changed during run")
                self._pool_check(db, actor, v)
                if error is not None:
                    raise RuntimeError(error)
                if report["mode"] != "local-fork" or v["reservations"] != [
                    [b["name"], i + 1] for b in report["branches"] for i in range(len(b["attempts"]))
                ]:
                    raise controller.Conflict("attempts do not match durable reservations")
                passed = any(
                    br.get("attempts") and br["attempts"][-1].get("passed") is True
                    for br in report.get("branches", [])
                )
                line_ledger.current(db, actor, stream_id, v, PUBLIC_REVISION)
                line_ledger.resolve(db, run_id, report, run_digest)
                line_records.record(db, run_id, report)
                v["report"] = report
                v["stage"] = "tested" if passed else "blocked"
                self._close(db, run_id, v["stage"], "Independent checks complete")
                v["events"].append({"kind": v["stage"], "at": _now()})
                self._save(db, actor, stream_id, data)
        except Exception as exc:  # record held; never assume success
            self._mark_held(actor, stream_id, number, run_id, type(exc).__name__)

    def _mark_held(self, actor, stream_id, number, run_id, reason):
        try:
            with self.database.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
                # A revoked initiator must still leave a fenced record for the owner.
                data = self._load(db, actor, stream_id)
                v = self._find_version(data, number)
                if v is None or v["stage"] != "running" or v.get("run_id") != run_id:
                    return
                v["stage"] = "held"
                self._close(db, run_id, "held", reason)
                v["report"] = None
                v["events"].append({"kind": "held", "at": _now(), "reason": reason})
                self._save(db, actor, stream_id, data)
        except Exception:
            # Leave the claim untouched; Service.start reconciles orphaned
            # running versions to held on the next startup.
            pass

    def select(self, actor, key, profile, stream_id, body):
        action, path = "select", "/api/workstreams/%s/select" % stream_id
        payload = body.model_dump(mode="json")
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            compute.validate_actor(db, actor, lock=True)
            replay = self._dedupe(db, actor, key, profile, action, path, payload)
            if replay is not None:
                return _public(db, actor, self._load(db, actor, replay))
            self._role(actor, {"owner"})
            data = self._load(db, actor, stream_id)
            v = self._latest(data, body)
            if v["stage"] != "tested" or not v.get("approved_by") or v.get("report") is None:
                raise controller.Conflict("only an approved, tested version can be selected")
            branch = next(
                (b for b in v["report"].get("branches", []) if b.get("name") == body.branch),
                None,
            )
            attempts = (branch or {}).get("attempts") or []
            if not attempts or attempts[-1].get("passed") is not True:
                raise controller.Conflict("selected branch has no passing final attempt")
            if attempts[-1].get("sha256") != body.sha256:
                raise controller.Conflict("sha256 does not match the recorded final attempt")
            self._pool_check(db, actor, v)
        # Recompute against the pinned code without blocking another workspace's
        # scheduler or grant revocation. Reacquire authority at the commit boundary.
        reviewed = v
        try:
            line_runtime.validate_report(reviewed, reviewed["report"])
            source = line_runtime._load_sources()[body.branch + str(len(attempts))]
        except (KeyError, RuntimeError, ValueError, TypeError) as exc:
            raise controller.Conflict("The recorded report cannot be reproduced") from exc
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            compute.validate_actor(db, actor, lock=True)
            replay = self._dedupe(db, actor, key, profile, action, path, payload)
            if replay is not None:
                return _public(db, actor, self._load(db, actor, replay))
            self._role(actor, {"owner"})
            data = self._load(db, actor, stream_id)
            v = self._latest(data, body)
            if v != reviewed:
                raise controller.Conflict("Review changed during verification")
            self._pool_check(db, actor, v)
            v["selection"] = {"branch": body.branch, "sha256": body.sha256}
            if v.get("engine") == "fleet":
                live = policy(db, v["run_id"])
                if not live["allowed"] or live["version"] != 1:
                    raise controller.Conflict("Evaluation authorization changed")
                line_records.select(db, v["run_id"], v["selection"], source)
            v["stage"] = "selected"
            v["events"].append({"kind": "selected", "at": _now(), "branch": body.branch})
            self._save(db, actor, stream_id, data)
            self._record(db, actor, key, action, path, payload, stream_id)
            return _public(db, actor, data)

    # ---- reads ------------------------------------------------------------
    def list(self, actor):
        with self.database.connect() as db:
            compute.validate_actor(db, actor)
            rows = db.execute(
                "SELECT data FROM ws_lines WHERE tenant=%s ORDER BY created_at DESC",
                (actor.tenant,),
            ).fetchall()
            items = [_public(db, actor, r["data"]) for r in rows]
        return {"items": items, "environment": line_runtime.environment()}

    def get(self, actor, stream_id):
        return self._read(actor, stream_id)

    def draft(self, actor, stream_id, version):
        with self.database.connect() as db:
            compute.validate_actor(db, actor)
            data = self._load(db, actor, stream_id, for_update=False)
        v = self._find_version(data, version)
        if v is None:
            raise fastapi.HTTPException(404, "version not found")
        if v["stage"] != "selected" or v.get("selection") is None:
            raise controller.Conflict("drafts are retained only for selected versions")
        try:
            if digest(v) != v["digest"] or v["report"]["mode"] != "local-fork" or not v["approved_by"]:
                raise ValueError("invalid specification")
            content = line_runtime.bundle(stream_id, v)
        except (KeyError, RuntimeError, ValueError, TypeError) as exc:
            raise controller.Conflict("The selected draft cannot be reproduced") from exc
        return fastapi.Response(content=content, media_type="application/zip")


def install(app, database, Actor, Key, wake):
    service = Service(database)

    @app.get("/api/workstreams")
    def list_workstreams(actor: Actor):
        return service.list(actor)

    @app.post("/api/workstreams")
    def create_workstream(
        body: CreateBody,
        actor: Actor,
        key: Key,
        profile: str = fastapi.Header(..., alias="X-Relay-Profile"),
    ):
        return service.create(actor, key, profile, body)

    @app.get("/api/workstreams/{stream_id}")
    def get_workstream(stream_id: str, actor: Actor):
        return service.get(actor, stream_id)

    @app.post("/api/workstreams/{stream_id}/revise")
    def revise_workstream(
        stream_id: str,
        body: ReviseBody,
        actor: Actor,
        key: Key,
        profile: str = fastapi.Header(..., alias="X-Relay-Profile"),
    ):
        return service.revise(actor, key, profile, stream_id, body)

    @app.post("/api/workstreams/{stream_id}/approve")
    def approve_workstream(
        stream_id: str,
        body: VersionBody,
        actor: Actor,
        key: Key,
        profile: str = fastapi.Header(..., alias="X-Relay-Profile"),
    ):
        return service.approve(actor, key, profile, stream_id, body)

    @app.post("/api/workstreams/{stream_id}/run", status_code=202)
    def run_workstream(
        stream_id: str,
        body: VersionBody,
        actor: Actor,
        key: Key,
        profile: str = fastapi.Header(..., alias="X-Relay-Profile"),
    ):
        result = service.run(actor, key, profile, stream_id, body)
        wake.set()
        return result

    @app.post("/api/workstreams/{stream_id}/select")
    def select_workstream(
        stream_id: str,
        body: SelectBody,
        actor: Actor,
        key: Key,
        profile: str = fastapi.Header(..., alias="X-Relay-Profile"),
    ):
        return service.select(actor, key, profile, stream_id, body)

    @app.get("/api/workstreams/{stream_id}/draft")
    def get_workstream_draft(stream_id: str, version: int, actor: Actor):
        return service.draft(actor, stream_id, version)

    return service
