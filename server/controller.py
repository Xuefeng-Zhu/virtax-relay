"""Commands persist before dispatch. A worker taking over always observes first."""

import logging
from typing import Literal

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import actions, recovery, workload
from .actions import Denied, lock_run
from .db import policy, uid
from .execution import operation_intent
from .provider import Pending, ReviewRequired


class Conflict(Exception):
    pass


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["emulator", "virtax"]
    task: Literal["duration", "fee"] = "duration"


class InvoiceStart(Start):
    task: Literal["invoice"]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal[
        "checkpoint",
        "fork",
        "restore",
        "hibernate",
        "wake",
        "mutate",
        "inspect",
        "effect",
        "approve",
        "publish",
        "reconcile_ci",
        "policy",
        "select",
        "move",
        "worker_loss",
        "advance",
        "destroy",
    ]
    branch_id: str | None = Field(None, max_length=80)
    generation: int | None = Field(None, ge=1, le=2**31 - 1)
    checkpoint_id: str | None = Field(None, max_length=80)
    name: str | None = Field(None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_./-]{0,31}$")
    strategy: Literal["quick", "robust", "baseline"] | None = None
    expression: str | None = Field(None, min_length=1, max_length=160)
    effect_key: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    base_revision: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    artifact_sha256: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    policy_version: int | None = Field(None, ge=1, le=2**31 - 1)
    approval_id: str | None = Field(None, pattern=r"^op_[a-f0-9]{32}$")
    publication_id: str | None = Field(None, pattern=r"^op_[a-f0-9]{32}$")
    simulate: Literal["normal", "lost_ack", "unknown"] = "normal"
    allowed: bool | None = None
    worker_id: str | None = Field(None, pattern=r"^[a-zA-Z0-9_.-]{1,100}$")
    resource_id: str | None = Field(None, max_length=100)

    @model_validator(mode="after")
    def validate_intent(self):
        required = {
            "fork": {"name", "checkpoint_id"},
            "restore": {"checkpoint_id"},
            "mutate": {"expression"} if self.expression is not None else {"strategy"},
            "effect": {"effect_key"},
            "approve": {"artifact_sha256", "base_revision", "policy_version"},
            "publish": {"artifact_sha256", "base_revision", "policy_version", "approval_id"},
            "reconcile_ci": {"publication_id"},
            "policy": {"allowed"},
            "move": {"worker_id"},
            "advance": {"base_revision"},
            "destroy": {"resource_id"},
        }.get(self.kind, set())
        if self.kind not in {"policy", "destroy"}:
            required.update({"branch_id", "generation"})
        for key in required:
            if getattr(self, key) is None:
                raise ValueError(f"{self.kind} requires {key}")
        extra = self.model_fields_set - required - {"kind"}
        if extra and not (self.kind in ("effect", "publish") and extra == {"simulate"}):
            raise ValueError("Unexpected parameters for this operation")
        if self.expression is not None:
            workload.validate_fee(self.expression)
        return self


def finish(db, oid, status, result=None, error=None):
    return db.execute(
        """UPDATE operations SET status=%s,result=%s,error=%s,finished_at=clock_timestamp()
                         WHERE id=%s RETURNING *,round(1000*extract(epoch from (finished_at-created_at)),2)::float AS elapsed_ms""",
        (status, Jsonb(result) if result is not None else None, error, oid),
    ).fetchone()


def submit(db, provider, key, command, rid=None, *, tenant=None):
    params = command.model_dump(exclude_none=True)
    kind = params.pop("kind", "start")
    if kind not in ("effect", "publish"):
        params.pop("simulate", None)
    if rid is None:
        # Keep old start retries byte-for-byte compatible. "/" isn't a valid caller key.
        if params.get("task") == "duration":
            del params["task"]
        if tenant is not None:
            key = tenant + "/" + key
        elif params.get("task") == "fee":
            raise Conflict("Fee jobs require a scoped operator")
    with db.transaction():
        # Serialize identical submissions, including start before a run exists.
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 1))", ((rid or "") + key,))
        if rid is None:
            if provider != params["provider"]:
                raise Conflict("Provider mismatch")
            prior = db.execute(
                "SELECT * FROM operations WHERE kind='start' AND request_key=%s", (key,)
            ).fetchone()
        else:
            run = lock_run(db, rid)
            if not run or run["provider"] != provider or run["tenant"] != tenant:
                raise Conflict("Run unavailable on this provider")
            if kind == "advance" and run["task"] != "invoice":
                raise Conflict("Document changes require an invoice job")
            if run["task"] == "invoice" and kind in ("approve", "publish", "reconcile_ci"):
                from .po import KEY

                params["effect_key"] = KEY
            if kind == "worker_loss" and provider != "emulator":
                raise Conflict("Worker loss trials require the emulator")
            if kind == "mutate" and ("expression" in params) != (run["task"] == "fee"):
                raise Conflict("Patch does not match this task")
            prior = db.execute(
                "SELECT * FROM operations WHERE run_id=%s AND request_key=%s", (rid, key)
            ).fetchone()
        if prior:
            if prior["kind"] != kind or prior["params"] != params:
                raise Conflict("This Idempotency-Key belongs to a different intent")
            return prior
        if rid is None:
            rid = uid("run")
            db.execute(
                "INSERT INTO runs(id,provider,tenant,task) VALUES (%s,%s,%s,%s)",
                (rid, provider, tenant, params.get("task", "duration")),
            )
            db.execute("INSERT INTO policies(run_id,version,allowed) VALUES (%s,1,true)", (rid,))
        oid = uid("op")
        intent = operation_intent(rid, kind, key, params)
        op = db.execute(
            """INSERT INTO operations(id,run_id,request_key,kind,params,status)
               VALUES (%(id)s,%(run_id)s,%(request_key)s,%(kind)s,%(params)s,%(status)s)
               RETURNING *""",
            dict(intent, id=oid, params=Jsonb(intent["params"])),
        ).fetchone()
        if kind == "policy":
            version = policy(db, rid)["version"] + 1
            db.execute(
                "INSERT INTO policies(run_id,version,allowed) VALUES (%s,%s,%s)",
                (rid, version, params["allowed"]),
            )
            return finish(db, oid, "succeeded", dict(params, version=version))
        if kind == "worker_loss":
            try:
                return recovery.fence(db, op)
            except Denied as exc:
                raise Conflict(str(exc)) from None
        return op


def prepare(db, op):
    rid, p, kind = op["run_id"], op["params"], op["kind"]
    args = {"run_id": rid}
    if kind == "reconcile_ci":
        # Bind to the historical send, never to a replacement VM.
        return args
    if kind == "worker_loss":
        return op["provider_args"]
    if kind == "start":
        if p.get("task") == "fee":
            args["task"] = "fee"
        return args
    if kind == "destroy":
        obj = db.execute(
            "SELECT * FROM resources WHERE id=%s AND run_id=%s AND NOT destroyed AND NOT removing FOR UPDATE",
            (p["resource_id"], rid),
        ).fetchone()
        if not obj:
            raise Denied("Resource unavailable or already pending removal")
        db.execute("UPDATE resources SET removing=true WHERE id=%s", (obj["id"],))
        args["owner_op_id"] = obj["operation_id"]
        args[obj["kind"] + "_id"] = obj["id"]
        if obj["disk_id"]:
            args["disk_id"] = obj["disk_id"]
        if obj["kind"] == "machine":
            db.execute(
                "UPDATE branches SET phase='uncertain',worker_id=NULL WHERE machine_id=%s",
                (obj["id"],),
            )
        return args
    branch = db.execute(
        """SELECT b.*,r.destroyed,r.operation_id,r.disk_id FROM branches b JOIN resources r ON b.machine_id=r.id
                           WHERE b.id=%s AND b.run_id=%s FOR UPDATE OF b""",
        (p["branch_id"], rid),
    ).fetchone()
    if not branch or branch["generation"] != p["generation"]:
        raise Denied("Stale or unknown branch generation")
    if kind == "restore" and recovery.superseded(db, op):
        raise Denied("Restore superseded by worker loss")
    if branch["destroyed"] and kind not in ("restore", "fork"):
        raise Denied("Machine removed. Restore a checkpoint first.")
    if kind in ("restore", "fork"):
        cp = db.execute(
            """SELECT c.*,r.operation_id FROM checkpoints c JOIN resources r ON c.point_id=r.id
                           WHERE c.id=%s AND c.run_id=%s AND NOT r.destroyed AND NOT r.removing""",
            (p["checkpoint_id"], rid),
        ).fetchone()
        if not cp or (kind == "fork" and cp["branch_id"] != branch["id"]):
            raise Denied("Checkpoint unavailable for this branch")
        if (
            kind == "fork"
            and db.execute(
                "SELECT 1 FROM branches WHERE run_id=%s AND name=%s", (rid, p["name"])
            ).fetchone()
        ):
            raise Denied("Choose a unique branch name")
        return dict(args, point_id=cp["point_id"], point_owner=cp["operation_id"])
    required = "hibernated" if kind in ("wake", "advance") else "running"
    if branch["phase"] != required:
        raise Denied(f"{kind.capitalize()} requires a {required} branch")
    args.update(owner_op_id=branch["operation_id"], disk_id=branch["disk_id"])
    if kind in ("checkpoint", "hibernate"):
        # A read can safely restart. Commit the change to dispatch mode separately.
        args["checking"] = True
    if kind == "select":
        if db.execute("SELECT 1 FROM artifacts WHERE run_id=%s", (rid,)).fetchone():
            raise Denied("An immutable artifact was already selected")
        if branch["state"]["passed"] != branch["state"]["total"]:
            raise Denied("Every test must pass before selection")
    if kind == "mutate":
        args["strategy"] = patch_strategy(p)
    if kind == "move":
        if branch["worker_id"] == p["worker_id"]:
            raise Denied("Choose a different worker")
        args.update(worker_id=p["worker_id"], source_worker_id=branch["worker_id"])
    if kind in ("wake", "hibernate", "move", "mutate"):
        db.execute("UPDATE branches SET phase='uncertain',worker_id=NULL WHERE id=%s", (branch["id"],))
        args["previous_worker"] = branch["worker_id"]
    return dict(args, machine_id=branch["machine_id"])


def patch_strategy(params):
    return "fee:" + params["expression"] if "expression" in params else params["strategy"]


def validate_state(db, op, state):
    """Check guest observations against trusted fixture code, never execute a guest artifact."""
    p, kind = op["params"], op["kind"]
    if op.get("run_task") == "invoice":
        from .po import check_state

        check_state(state)
        return
    if not isinstance(state, dict) or not isinstance(state.get("marker"), str):
        raise ReviewRequired("Missing guest evidence")
    if kind == "start":
        initial = workload.INITIAL_FEE if p.get("task") == "fee" else "baseline"
        expected = dict(workload.execute(initial), marker=state["marker"])
        if not state["marker"]:
            raise ReviewRequired("Missing memory marker")
    elif kind in ("fork", "restore"):
        expected = db.execute(
            "SELECT state FROM checkpoints WHERE id=%s", (p["checkpoint_id"],)
        ).fetchone()["state"]
    else:
        expected = db.execute("SELECT state FROM branches WHERE id=%s", (p["branch_id"],)).fetchone()[
            "state"
        ]
        if kind == "mutate":
            expected = workload.execute(patch_strategy(p), expected)
        if kind == "select":
            verified = workload.execute(expected["strategy"], expected)
            if not workload.same_state(verified, expected) or verified["passed"] != verified["total"]:
                raise ReviewRequired("Artifact failed controller verification")
    if not workload.same_state(state, expected):
        raise ReviewRequired("Guest evidence differs from expected memory, file or test state")


def authority(db, rid):
    current = policy(db, rid)
    return {
        "policy_version": current["version"],
        "allowed": current["allowed"],
        "budget": actions.budget(db, lock_run(db, rid)),
        "receipt_count": db.execute(
            "SELECT count(*) AS n FROM receipts WHERE run_id=%s", (rid,)
        ).fetchone()["n"],
    }


def register(db, op, kind, observation):
    values = (observation[kind + "_id"], op["run_id"], op["id"], kind, observation.get("disk_id"))
    db.execute(
        """INSERT INTO resources(id,run_id,operation_id,kind,disk_id) VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT DO NOTHING""",
        values,
    )
    if not db.execute(
        """SELECT 1 FROM resources WHERE id=%s AND run_id=%s AND operation_id=%s AND kind=%s
           AND disk_id IS NOT DISTINCT FROM %s AND NOT destroyed""",
        values,
    ).fetchone():
        raise ReviewRequired("Resource identity conflict")


def record_allocation(db, op, observed):
    """Commit provider identities before waiting for the guest or storage."""
    with db.transaction():
        previous = (
            db.execute(
                "SELECT allocation FROM operations WHERE id=%s FOR UPDATE", (op["id"],)
            ).fetchone()["allocation"]
            or {}
        )
        if any(previous[k] != observed[k] for k in previous.keys() & observed.keys()):
            raise ReviewRequired("Provider identity changed during reconciliation")
        data = previous | observed
        db.execute("UPDATE operations SET allocation=%s WHERE id=%s", (Jsonb(data), op["id"]))
        if "machine_id" in data:
            register(db, op, "machine", data)
        elif "point_id" in data:
            register(db, op, "point", data)


def review(db, op, message, result=None):
    # A reviewed live mutation, move or deletion may have changed the machine.
    # Do not authorize reports from its previously cached placement.
    with db.transaction():
        lock_run(db, op["run_id"])
        if op["kind"] == "worker_loss":
            result = op["result"]
        if op["kind"] in ("inspect", "select") or (
            op["kind"] == "checkpoint" and op["provider_args"].get("checking")
        ):
            db.execute(
                "UPDATE branches SET phase='uncertain',worker_id=NULL WHERE id=%s AND run_id=%s",
                (op["params"]["branch_id"], op["run_id"]),
            )
        return finish(db, op["id"], "review", result=result, error=message)


def commit_observation(db, op, result):
    kind, rid, p = op["kind"], op["run_id"], op["params"]
    bid = p.get("branch_id")
    if not isinstance(result, dict):
        raise ReviewRequired("Missing provider result")
    if kind in ("start", "fork", "restore", "checkpoint"):
        resource = "point" if kind == "checkpoint" else "machine"
        if not result.get(resource + "_id"):
            raise ReviewRequired("Missing resource ID")
        register(db, op, resource, result)
    if kind in ("restore", "inspect", "select", "checkpoint") and recovery.superseded(db, op):
        return review(db, op, "Observation superseded by worker loss", result)
    if kind == "worker_loss":
        result = recovery.activate(db, op, result)
        return finish(db, op["id"], "succeeded", dict(result, **authority(db, rid)))
    if kind == "advance":
        return finish(db, op["id"], "succeeded", result)
    if kind in ("hibernate", "wake"):
        phase = "hibernated" if kind == "hibernate" else "running"
        worker = result.get("worker_id")
        machine_id = db.execute("SELECT machine_id FROM branches WHERE id=%s", (bid,)).fetchone()[
            "machine_id"
        ]
        if (
            result.get("machine_id") != machine_id
            or result.get("phase") != phase
            or (kind == "hibernate" and worker is not None)
            or (kind == "wake" and not worker)
        ):
            raise ReviewRequired("Machine identity or placement unconfirmed")
        if op.get("run_task") == "invoice":
            from .po import check_state

            check_state(result["state"])
            db.execute("UPDATE branches SET state=%s WHERE id=%s", (Jsonb(result["state"]), bid))
        elif kind == "wake":
            validate_state(db, op, result.get("state"))
        result.update(branch_id=bid, **authority(db, rid))
        db.execute(
            "UPDATE branches SET phase=%s, worker_id=%s WHERE id=%s",
            (phase, worker, bid),
        )
    elif kind == "destroy":
        db.execute("UPDATE resources SET destroyed=true,removing=false WHERE id=%s", (p["resource_id"],))
    elif kind == "checkpoint":
        result["checkpoint_id"] = uid("cp")
        result["evidence"] = "verified before capture"
        db.execute(
            """INSERT INTO checkpoints(id,run_id,branch_id,generation,state,point_id,shared_ready,simulated)
                      SELECT %s,b.run_id,b.id,b.generation,b.state,%s,
                             CASE WHEN r.provider='emulator' THEN %s END, r.provider='emulator'
                      FROM branches b JOIN runs r ON r.id=b.run_id WHERE b.id=%s""",
            (result["checkpoint_id"], result["point_id"], result.get("shared_ready") is True, bid),
        )
    elif kind not in ("effect", "approve", "publish", "reconcile_ci"):
        s = result.get("state")
        try:
            if kind in ("start", "fork", "restore") and not result.get("worker_id"):
                raise ReviewRequired("Missing machine placement")
            if kind == "move" and (
                result.get("machine_id") != op["provider_args"]["machine_id"]
                or result.get("worker_id") != p["worker_id"]
                or result.get("safe_to_drain") is not False
            ):
                raise ReviewRequired("Move destination or identity not verified")
            validate_state(db, op, s)
        except ReviewRequired as exc:
            # The provider allocated the replacement. Retain its cleanup handle
            # even when continuity fails, without replacing the active branch.
            return review(db, op, str(exc), result)
        if kind in ("start", "fork"):
            bid = uid("br")
            db.execute(
                """INSERT INTO branches(id,run_id,name,machine_id,worker_id,state,checkpoint_id)
                          VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (
                    bid,
                    rid,
                    p.get("name", "main"),
                    result["machine_id"],
                    result["worker_id"],
                    Jsonb(s),
                    p.get("checkpoint_id"),
                ),
            )
        elif kind == "restore":
            db.execute(
                """UPDATE branches SET machine_id=%s, worker_id=%s, phase='running', state=%s, generation=generation+1,
                          checkpoint_id=%s WHERE id=%s""",
                (result["machine_id"], result["worker_id"], Jsonb(s), p["checkpoint_id"], bid),
            )
            # Record the current authority alongside the observation, never in the guest.
            result.update(authority(db, rid))
        elif kind == "select":
            db.execute(
                """INSERT INTO artifacts(run_id,branch_id,generation,sha256,source)
                          VALUES (%s,%s,%s,%s,%s)""",
                (rid, bid, p["generation"], s["sha256"], s["source"]),
            )
        else:
            db.execute(
                """UPDATE branches SET state=%s,phase='running',worker_id=coalesce(%s,worker_id) WHERE id=%s""",
                (Jsonb(s), result.get("worker_id") or op["provider_args"].get("previous_worker"), bid),
            )
        result["branch_id"] = bid
    return finish(db, op["id"], "succeeded", result)


class Worker:
    ci_folder = None
    residents = None

    def __init__(self, database, provider, adapter):
        self.database, self.provider, self.adapter = database, provider, adapter

    def tick(self, *, run_id=None):
        if run_id is not None and self.provider != "emulator":
            raise ValueError("Only the dedicated local fleet can dispatch by run")
        # Session lock spans the out-of-transaction RPC. A dead session releases
        # it; the next claimant sees 'running' and may only observe the outcome.
        with self.database.connect() as db:
            if not db.execute(
                "SELECT pg_try_advisory_lock(hashtext(%s), 8741) AS ok",
                (self.provider if run_id is None else "fleet/" + run_id,),
            ).fetchone()["ok"]:
                return False
            with db.transaction():
                op = db.execute(
                    """SELECT o.*,r.task AS run_task FROM operations o JOIN runs r ON r.id=o.run_id
                    WHERE r.provider=%s AND (%s::text IS NULL OR o.run_id=%s) AND o.status IN ('queued','pending','running') AND o.next_attempt <= now()
                    AND NOT EXISTS (SELECT 1 FROM operations earlier WHERE earlier.run_id=o.run_id
                      AND earlier.seq<o.seq AND earlier.status IN ('queued','pending','running'))
                    ORDER BY o.seq LIMIT 1 FOR UPDATE OF o""",
                    (self.provider, run_id, run_id),
                ).fetchone()
                if not op:
                    return False
                recover = op["status"] != "queued"
                try:
                    args = op["provider_args"] if recover else prepare(db, op)
                except Denied as exc:
                    finish(db, op["id"], "denied", error=str(exc))
                    return True
                db.execute(
                    "UPDATE operations SET status='running', attempts=attempts+1,provider_args=%s WHERE id=%s",
                    (Jsonb(args), op["id"]),
                )
            op["provider_args"] = args
            result = None
            try:
                if op["kind"] == "effect":
                    result = actions.perform(db, op)
                elif op["kind"] in ("approve", "publish", "reconcile_ci"):
                    from .publish import perform

                    if (
                        op["run_task"] == "invoice"
                        and op["kind"] != "reconcile_ci"
                        and not recover
                        and not self.residents.alive(op["run_id"])
                    ):
                        raise ReviewRequired(
                            "Resident context unavailable. No new exception authorized."
                        )
                    result = perform(db, op, self.ci_folder)
                elif op["run_task"] == "invoice":
                    result = self.residents.apply(op, recover)
                else:
                    kind = "inspect" if op["kind"] == "select" else op["kind"]
                    if args.get("checking"):
                        evidence = self.adapter.apply(
                            "inspect", op["id"] + "-verify", args, recover=False
                        )
                        validate_state(db, op, evidence.get("state"))
                        # Crash before this commit means only the inspect was attempted.
                        del args["checking"]
                        db.execute(
                            "UPDATE operations SET provider_args=%s WHERE id=%s", (Jsonb(args), op["id"])
                        )
                        recover = False
                    options = {}
                    if self.provider == "virtax" and kind in ("start", "fork", "restore", "checkpoint"):
                        options["record"] = lambda data: record_allocation(db, op, data)
                        args = dict(args, allocation=op["allocation"] or {})
                    result = self.adapter.apply(kind, op["id"], args, recover=recover, **options)
                with db.transaction():
                    lock_run(db, op["run_id"])
                    commit_observation(db, op, result)
            except Denied as exc:
                finish(db, op["id"], "denied", error=str(exc))
            except ReviewRequired as exc:
                review(db, op, str(exc), result)
            except Exception as exc:
                # Transport errors are ambiguous, even on create. Never send
                # raw provider exception details (which can contain credentials).
                message = (
                    str(exc) if isinstance(exc, Pending) else f"{type(exc).__name__} · checking outcome"
                )
                if not isinstance(exc, Pending):
                    logging.warning("Uncertain %s %s: %s", op["kind"], op["id"], type(exc).__name__)
                if op["attempts"] >= 30:
                    review(db, op, message)
                else:
                    db.execute(
                        """UPDATE operations SET status='pending',error=%s,
                                  next_attempt=now() + interval '2 seconds' WHERE id=%s""",
                        (message, op["id"]),
                    )
            return True
