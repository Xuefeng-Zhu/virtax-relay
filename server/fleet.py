"""Bounded dispatch over the normal durable operation ledger.

One controller owns the ledger. Trusted peers may share its workstream slots.
A turn covers one operation or its reconciliation, never an approval wait.
"""

from pathlib import Path

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from . import compute
from . import intermission as im
from .controller import Command, Conflict, InvoiceStart, Start, finish, submit
from .db import uid
from .jobs import FINAL, RUNNABLE, available, event, next_step, proposals
from .po import Residents

TENANT_LIMIT = 8
GLOBAL_LIMIT = 24
VIEW = f"""
 SELECT j.*, CASE WHEN i.run_id IS NOT NULL THEN jsonb_build_object(
    'phase',i.phase,'completed',i.completed,'total',i.total,'interruptions',i.interruptions,
    'reason',i.reason,'peer_id',i.peer_id,'digest',i.digest,'cpu',{im.SIZE.cpu},'mib',{im.SIZE.mib})
    END AS intermission, r.provider, r.created_at, r.deadline_at, r.deadline_at<=clock_timestamp() AS expired,
   p.allowed, a.run_id IS NOT NULL AS selected, receipt.id AS receipt_id,
   EXISTS(SELECT 1 FROM operations WHERE run_id=j.run_id AND kind='worker_loss') AS recovered,
   EXISTS(SELECT 1 FROM operations WHERE run_id=j.run_id AND kind='advance' AND status='succeeded') AS advanced,
   EXISTS(SELECT 1 FROM reservations WHERE run_id=j.run_id AND status='sent') AS unresolved,
   EXISTS(SELECT 1 FROM operations WHERE run_id=j.run_id AND kind='approve' AND status='succeeded'
     AND params->>'policy_version'=p.version::text) AS approved
 FROM fleet_jobs j JOIN runs r ON r.id=j.run_id AND r.tenant=j.tenant
 LEFT JOIN intermission i ON i.run_id=j.run_id AND i.tenant=j.tenant
 LEFT JOIN artifacts a ON a.run_id=j.run_id
 LEFT JOIN receipts receipt ON receipt.run_id=j.run_id
   AND receipt.effect_key=CASE WHEN r.task='invoice' THEN 'po/exception' ELSE 'ci/publish' END
 CROSS JOIN LATERAL (SELECT version,allowed FROM policies WHERE run_id=j.run_id ORDER BY version DESC LIMIT 1) p
"""


def change(db, rid, status, stage, reason):
    db.execute(
        "UPDATE fleet_jobs SET status=%s, stage=%s, reason=%s WHERE run_id=%s",
        (status, stage, reason, rid),
    )
    event(db, rid, status, reason)


def current(db, rid, actor=None):
    clause = " WHERE j.run_id=%s"
    params = (rid,)
    if actor:
        clause += " AND j.tenant=%s AND r.task=ANY(%s::text[])"
        params += (actor.tenant, actor.tasks)
    job = db.execute(VIEW + clause + " FOR UPDATE OF j", params).fetchone()
    if not job:
        raise HTTPException(404, "Job not found")
    return job


def enqueue(db, job, command):
    op = submit(db, job["provider"], uid("intent"), command, job["run_id"], tenant=job["tenant"])
    db.execute("UPDATE fleet_jobs SET operation_id=%s WHERE run_id=%s", (op["id"], job["run_id"]))
    return op


def permission(db, job, allow):
    op = submit(
        db,
        job["provider"],
        uid("intent"),
        Command(kind="policy", allowed=allow),
        job["run_id"],
        tenant=job["tenant"],
    )
    version = op["result"]["version"]
    event(
        db,
        job["run_id"],
        "policy",
        f"Publication {'allowed' if allow else 'revoked'} · policy v{version}",
    )


def cleanup(db, job, target):
    rid = job["run_id"]
    if job["allowed"]:
        permission(db, job, False)
    db.execute("UPDATE fleet_jobs SET target=%s WHERE run_id=%s", (target, rid))
    change(
        db,
        rid,
        "cleaning",
        "Release resources",
        f"Target {target} · reconcile outstanding work before removal",
    )


def operate(db, job, body):
    rid = job["run_id"]
    action = body.action
    invoice = job["manifest"]["task"] == "invoice"
    if action in ("revoke", "grant"):
        permission(db, job, action == "grant")
    elif action in ("cancel", "cleanup"):
        cleanup(db, job, "completed" if action == "cleanup" else "cancelled")
    elif action == "pause":
        if im.manual_pause(db, job):
            change(db, rid, "paused", "Paused", "Operator hold · explicit resume required")
            return
        change(
            db,
            rid,
            "pausing",
            "Pausing",
            "Wait in the local worker" if invoice else "Hibernate at the next operation boundary",
        )
    elif action == "resume":
        if job["intermission"]:
            db.execute(
                """UPDATE intermission SET waiting_since=now(),
                          reason='Operator requested resume · waiting for capacity' WHERE run_id=%s""",
                (rid,),
            )
        change(db, rid, "running", "Resuming", "Wake and verify branch state before continuing")
    else:
        command = body.command(db, job)
        enqueue(db, job, command)
        if action == "advance":
            change(
                db, rid, "pausing", "Independent PO edit", "Change only the synthetic destination record"
            )
        elif action in ("publish", "reconcile"):
            change(
                db,
                rid,
                "publishing",
                "Synthetic exception register" if invoice else "Synthetic CI",
                "Look up original receipt"
                if action == "reconcile"
                else "Check current authority and destination revision",
            )
        elif action == "worker_loss":
            change(
                db,
                rid,
                "running",
                "Recover worker",
                "Generation fenced · verify the last shared-ready emulator Point",
            )
        else:
            change(db, rid, "running", action.capitalize(), "Verify the submitted record and revision")


def require_capacity(db, actor):
    db.execute("SELECT pg_advisory_xact_lock(204184)")
    counts = db.execute(
        """SELECT count(*) AS total,count(*) FILTER(WHERE tenant=%s) AS own
         FROM fleet_jobs WHERE status<>ALL(%s::text[])""",
        (actor.tenant, list(FINAL)),
    ).fetchone()
    if counts["total"] >= GLOBAL_LIMIT or counts["own"] >= TENANT_LIMIT:
        raise HTTPException(
            429,
            "Active job limit reached. Clean up or cancel a job before retrying.",
            headers={"Retry-After": "5"},
        )


def admission(db, actor, manifest, *, cloud=False, provider="emulator"):
    generation = compute.require_pool(db, actor, manifest.pool_id) if cloud else None
    require_capacity(db, actor)
    if provider == "virtax" and db.execute("SELECT 1 FROM runs LIMIT 1").fetchone():
        raise Conflict("This dedicated native trial allows one run")
    data = manifest.resolve()
    if cloud and data.pop("pool_generation", generation) != generation:
        raise Conflict("Pool generation changed. Select the current pool and retry.")
    if manifest.task != "invoice":
        proposals(data)
    start = InvoiceStart if manifest.task == "invoice" else Start
    op = submit(
        db,
        provider,
        uid("intent"),
        start(provider=provider, task=manifest.task),
        tenant=actor.tenant,
    )
    rid = op["run_id"]
    db.execute(
        """UPDATE runs SET budget_limit=%s,deadline_at=created_at+make_interval(secs=>%s)
         WHERE id=%s""",
        (manifest.budget, manifest.deadline_seconds, rid),
    )
    db.execute(
        """INSERT INTO fleet_jobs(run_id,tenant,manifest,status,stage,reason,operation_id,pool_id,pool_generation)
        VALUES(%s,%s,%s,'queued','Prepare workspace','Waiting for a dispatch slot',%s,%s,%s)""",
        (rid, actor.tenant, Jsonb(data), op["id"], data.get("pool_id"), generation),
    )
    event(
        db,
        rid,
        "queued",
        f"{data['workspace']} · {manifest.model} · {manifest.deadline_seconds}s deadline",
    )
    if cloud:
        event(
            db,
            rid,
            "placement",
            f"Bound to {manifest.pool_id} · generation {generation} · "
            + ("native Virtax" if provider == "virtax" else "simulated dispatch"),
        )
    if manifest.priority:
        im.admit(db, rid, actor.tenant, manifest.priority, pool_scope=data.get("pool_id", ""))
    return rid


class Fleet:
    def __init__(self, worker, slots, tenant_slots, *, cloud=False, native_pool=None, replay=None):
        self.workstreams = replay
        self.replay_only = replay is not None
        self.native_pool = native_pool
        if self.replay_only:
            if not cloud or worker is not None or native_pool is not None:
                raise ValueError("A task worker cannot operate a provider")
        elif native_pool is not None:
            if (
                not cloud
                or slots != 1
                or tenant_slots != 1
                or worker.provider != "virtax"
                or worker.adapter is not native_pool
            ):
                raise ValueError("Native Fleet requires a dedicated one-worker connector")
        elif (
            worker.provider != "emulator"
            or worker.ci_folder is None
            or not (1 <= slots <= 8 and 1 <= tenant_slots <= 8)
        ):
            raise ValueError("Fleet requires local synthetic CI and 1–8 dispatch slots")
        self.cloud = cloud
        self.preemption = True  # The matched FIFO experiment disables interruption.
        self.worker = worker
        if native_pool is None and not self.replay_only:
            worker.residents = Residents(worker.ci_folder)
        self.database = replay.database if self.replay_only else worker.database
        self.slots, self.tenant_slots = slots, tenant_slots

    def migrate(self, *, scoped=False):
        if self.replay_only:
            raise RuntimeError("Only the controller can initialize a Fleet ledger")
        with self.database.connect() as db, db.transaction():
            db.execute(Path(__file__).with_name("fleet.sql").read_text())
            db.execute(
                "INSERT INTO fleet_mode(scoped,cloud,native) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (scoped, self.cloud, self.native_pool is not None),
            )
            if db.execute("SELECT native FROM fleet_mode").fetchone()["native"] != (
                self.native_pool is not None
            ):
                raise RuntimeError("Use a dedicated native Fleet ledger")
            if self.native_pool is not None:
                self.native_pool.check_ledger(db)
            if db.execute("SELECT cloud FROM fleet_mode").fetchone()["cloud"] != self.cloud:
                raise RuntimeError("Use a dedicated workspace ledger")
            if self.cloud:
                db.execute(
                    "INSERT INTO cloud_workspaces SELECT unnest(%s::text[]) ON CONFLICT DO NOTHING",
                    (list(compute.TENANTS),),
                )
            if db.execute("SELECT scoped FROM fleet_mode").fetchone()["scoped"] != scoped:
                raise RuntimeError("Use a separate fleet ledger for scoped operators")
            if db.execute(
                "SELECT id FROM runs WHERE id NOT IN (SELECT run_id FROM fleet_jobs) LIMIT 1"
            ).fetchone():
                raise RuntimeError("Fleet requires a dedicated local ledger")
            # A local child exits on controller EOF. A saved PID or a previous
            # document is never a continuation. Sent effects can still settle.
            for row in db.execute("""SELECT j.run_id FROM fleet_jobs j JOIN runs r ON r.id=j.run_id
                WHERE r.task='invoice' AND j.operation_id IS NULL AND j.status IN ('paused','review','running','pausing')"""):
                if not self.worker.residents.alive(row["run_id"]):
                    change(
                        db,
                        row["run_id"],
                        "blocked",
                        "Manual review",
                        "Local resident ended. Cancel and start a new reconciliation.",
                    )
            if self.workstreams:
                self.workstreams.workflow.configure(db, self.slots, self.tenant_slots)
            # A workstream lease can outlive the controller. The dispatch
            # path reclaims those slots only after checking database time.
            for row in db.execute(
                """UPDATE fleet_jobs SET slot=NULL WHERE slot IS NOT NULL
                   AND manifest->>'task' IS DISTINCT FROM 'workstream'
                   AND pg_try_advisory_xact_lock(204186,slot) RETURNING run_id"""
            ):
                event(db, row["run_id"], "restart", "Controller restarted · reconcile persisted intent")

    def post(self, actor, key, body, rid=None):
        if self.native_pool is not None:
            self.native_pool.authorize(actor, body, rid)
        if rid is None:
            actor.require_start(body.task)
        elif actor.role not in ("operator", "owner"):
            raise HTTPException(403, "An operator must control the job")
        compute.bind_request(actor, key)
        intent = {"id": rid, "body": body.model_dump(exclude_none=rid is None)}
        if self.cloud:
            intent["profile"] = actor.role
        with self.database.connect() as db, db.transaction():
            db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 2))", (actor.tenant + "/" + key,)
            )
            if self.cloud:
                compute.validate_actor(db, actor, lock=True)
            prior = db.execute(
                "SELECT * FROM fleet_requests WHERE tenant=%s AND key=%s", (actor.tenant, key)
            ).fetchone()
            if prior:
                if prior["intent"] != intent:
                    raise Conflict("This Idempotency-Key belongs to a different job intent")
                return {"id": prior["run_id"]}
            if rid is None:
                rid = admission(db, actor, body, cloud=self.cloud, provider=self.worker.provider)
            else:
                # Acquire the queue row first. Read policy and artifact bindings
                # from a fresh statement after any competing operator commits.
                db.execute(
                    "SELECT 1 FROM fleet_jobs WHERE run_id=%s AND tenant=%s FOR UPDATE",
                    (rid, actor.tenant),
                )
                job = current(db, rid, actor)
                if self.cloud and body.action not in compute.OFFLINE_ACTIONS:
                    compute.require_pool(db, actor, job["pool_id"])
                if body.action not in available(job, actor.role):
                    raise Conflict("Action unavailable. Refresh the job and current authority.")
                if job["status"] in FINAL:
                    # A read-only receipt check can briefly re-enter dispatch.
                    require_capacity(db, actor)
                operate(db, job, body)
            db.execute(
                "INSERT INTO fleet_requests VALUES (%s,%s,%s,%s)",
                (actor.tenant, key, Jsonb(intent), rid),
            )
            return {"id": rid}

    def listing(self, db, actor, rid=None):
        jobs = db.execute(
            VIEW + """ WHERE j.tenant=%s AND r.task=ANY(%s::text[]) ORDER BY j.turn,r.created_at""",
            (actor.tenant, actor.tasks),
        ).fetchall()
        usage = db.execute(
            """SELECT count(slot) AS used,count(slot) FILTER(WHERE tenant=%s) AS own,
             count(*) FILTER(WHERE tenant=%s AND status<>ALL(%s::text[])) AS active FROM fleet_jobs""",
            (actor.tenant, actor.tenant, list(FINAL)),
        ).fetchone()
        if self.cloud:
            workspace = compute.workspace(
                db, actor, inventory=self.native_pool.inventory if self.native_pool else compute.catalog
            )
            pools = {p["id"]: p for p in workspace["pools"]}
        queue = 0
        items = []
        for j in jobs:
            waiting = j["slot"] is None and j["status"] in RUNNABLE
            queue += int(waiting)
            item = {
                k: j[k]
                for k in ("manifest", "status", "stage", "reason", "created_at", "deadline_at", "slot")
            }
            item.update(
                id=j["run_id"],
                actions=available(j, actor.role),
                # Facts for the read-only inbox survive cleanup and cancellation.
                receipt_id=j["receipt_id"],
                unresolved=j["unresolved"],
                queue_position=queue if waiting else None,
            )
            if self.cloud:
                if self.native_pool is not None:
                    item["actions"] = [a for a in item["actions"] if a in self.native_pool.actions]
                placement = compute.placement(j, pools)
                item["placement"] = placement
                if placement["status"] != "ready":
                    item["actions"] = [a for a in item["actions"] if a in compute.OFFLINE_ACTIONS]
                    if waiting and not j["target"] and not j["unresolved"]:
                        item["reason"] = f"Waiting for {placement['pool_name']} · {placement['status']}"
            if j["intermission"]:
                item["intermission"] = j["intermission"]
            if j["run_id"] == rid:
                return item
            items.append(item)
        if rid:
            raise HTTPException(404, "Job not found")
        capacity = dict(
            slots=self.slots,
            used=usage["used"],
            tenant_slots=self.tenant_slots,
            tenant_used=usage["own"],
            per_run=1,
            queue_limit=TENANT_LIMIT,
            active=usage["active"],
            queued=queue,
            global_limit=GLOBAL_LIMIT,
        )
        items.sort(key=lambda x: (x["status"] not in FINAL, x["created_at"]), reverse=True)
        response = dict(capacity=capacity, jobs=items, tenant=actor.tenant, role=actor.role)
        if self.cloud:
            capacity.update(
                slots=min(self.slots, self.tenant_slots), used=usage["own"], global_limit=TENANT_LIMIT
            )
            response["workspace"] = workspace
        return response

    def claim(self, db, slot):
        # Serialize only placement and intent persistence. There is no I/O to
        # a provider or receiver during this transaction. Least-recently
        # served tenant, then least-recently served job within that tenant.
        db.execute("SELECT pg_advisory_xact_lock(204185)")
        if self.native_pool is not None:
            if not self.native_pool.can_dispatch(db):
                return None
        elif self.cloud:
            compute.heartbeat(db)
        if not self.replay_only:
            im.plan(db, self.preemption)
        row = db.execute(
            f"""SELECT j.run_id,lane.node,cp.generation AS pool_epoch,{compute.CONTROL} AS control
          FROM fleet_jobs j JOIN runs r ON r.id=j.run_id AND r.tenant=j.tenant
          LEFT JOIN operations o ON o.id=j.operation_id
          LEFT JOIN intermission i ON i.run_id=j.run_id
          {compute.PLACEMENT}
          WHERE {self.workstreams.workflow.eligible if self.workstreams else 'TRUE'}
            AND {self.workstreams.workflow.local if self.replay_only else 'TRUE'}
            AND ((%s AND cp.pool_id IS NOT NULL AND ({compute.CONTROL} OR lane.node IS NOT NULL
             OR (r.task='workstream' AND (j.pool_generation<>cp.generation OR cp.status<>'ready'
                 OR cp.last_seen<statement_timestamp()-interval '45 seconds'))))
             OR (NOT %s AND j.pool_id IS NULL))
            AND j.slot IS NULL AND NOT EXISTS(SELECT 1 FROM fleet_jobs WHERE slot=%s)
            AND (j.status=ANY(%s::text[]) OR (r.task<>'workstream' AND r.deadline_at<=clock_timestamp()
                 AND j.target IS NULL))
            AND (i.run_id IS NULL OR j.status='cleaning' OR r.deadline_at<=clock_timestamp()
                 OR (i.phase IN ('allocated','suspending','resuming') AND NOT {im.UNSAFE}
                     AND (i.due<=clock_timestamp() OR j.status='pausing' OR j.operation_id IS NOT NULL)))
            AND (o.next_attempt IS NULL OR o.next_attempt<=clock_timestamp() OR
               (r.deadline_at<=clock_timestamp() AND j.target IS NULL))
            AND (SELECT count(*) FROM fleet_jobs f WHERE f.tenant=j.tenant AND f.slot IS NOT NULL)<%s
          ORDER BY (SELECT max(f.turn) FROM fleet_jobs f WHERE f.tenant=j.tenant),j.turn,r.created_at
          LIMIT 1 FOR UPDATE OF j SKIP LOCKED""",
            (self.cloud, self.cloud, slot, list(RUNNABLE), self.tenant_slots),
        ).fetchone()
        if not row:
            return None
        rid = row["run_id"]
        job = current(db, rid)
        if job["provider"] == "local-fork":
            # Never rebind a reviewed spec to whatever grant happens to be current.
            # Interrupted, expired or revoked intents settle without invoking a worker.
            if not self.workstreams:
                raise RuntimeError("Local workstream adapter unavailable")
            if not self.workstreams.claim(db, job):
                return False
        if job["expired"] and not job["target"]:
            cleanup(db, job, "completed" if job["status"] == "published" else "expired")
            job = current(db, rid)
        op = db.execute("SELECT * FROM operations WHERE id=%s", (job["operation_id"],)).fetchone()
        if (
            job["status"] == "cleaning"
            and op
            and op["status"] == "queued"
            and op["kind"] not in ("destroy", "reconcile_ci")
            and (op["kind"] != "worker_loss" or (self.cloud and op["attempts"] == 0))
        ):
            finish(db, op["id"], "denied", result=op["result"], error="Cancelled before dispatch")
            db.execute("UPDATE fleet_jobs SET operation_id=NULL WHERE run_id=%s", (rid,))
            event(db, rid, "skipped", op["kind"] + " cancelled before dispatch")
            op = None
        if not op:
            try:
                command = (
                    im.step(db, job)
                    if job["intermission"] and job["status"] != "cleaning"
                    else next_step(db, job)
                )
            except Conflict as exc:
                if job["intermission"] and job["intermission"]["phase"] in im.OWNING:
                    im.note(db, rid, "blocked", str(exc), "blocked")
                change(db, rid, "blocked", "Manual review", str(exc))
                return False
            if not command:
                if job["status"] == "cleaning":
                    if job["intermission"]:
                        try:
                            im.release(db, rid)
                        except Conflict as exc:
                            change(db, rid, "blocked", "Cleanup blocked", str(exc))
                            return False
                    note = "Compute released · ledger retained"
                    if job["unresolved"]:
                        note += " · unknown outcome, budget held"
                    change(db, rid, job["target"], "Resources released", note)
                elif job["manifest"]["task"] == "invoice":
                    if not self.worker.residents.alive(rid):
                        change(db, rid, "blocked", "Manual review", "Local worker context unavailable")
                    elif job["status"] == "pausing":
                        change(
                            db,
                            rid,
                            "paused",
                            "Awaiting operator",
                            "Local process waiting · no dispatch slot held",
                        )
                    else:
                        change(
                            db,
                            rid,
                            "review",
                            "Review exception",
                            "Check the exact record before approving",
                        )
                elif job["status"] == "pausing":
                    change(
                        db, rid, "paused", "Paused", "All branches hibernated · no dispatch slot held"
                    )
                else:
                    change(
                        db,
                        rid,
                        "review",
                        "Review artifacts",
                        "Candidates tested · waiting for operator decision",
                    )
                return False
            op = enqueue(db, job, command)
        if op["status"] not in ("queued", "running", "pending"):
            self.settle(db, job, op)
            return False
        stage = op["kind"].replace("_", " ").capitalize()
        node = row["node"] if self.cloud and not row["control"] else None
        detail = f"Slot {slot} · {op['kind']}"
        if self.cloud:
            place = f"{node} · pool generation {row['pool_epoch']}" if node else "Control plane"
            detail = f"{place} · {op['kind']}"
        # Acquire the node and global slot together. Reusing last turn's node,
        # even transiently, can conflict with a different job's current lease.
        db.execute(
            """UPDATE fleet_jobs SET turn=nextval('fleet_turn'),slot=%s,stage=%s,
            status=CASE WHEN status='queued' THEN 'running' ELSE status END,
            compute_turn=%s,placed_node=coalesce(%s,placed_node),
            pool_generation=coalesce(%s,pool_generation),
            reason=%s WHERE run_id=%s""",
            (
                slot,
                stage,
                bool(node),
                node,
                row["pool_epoch"] if node else None,
                detail if self.cloud else f"Local slot {slot} · oldest eligible turn for tenant",
                rid,
            ),
        )
        event(db, rid, "dispatch", detail)
        return rid

    def settle(self, db, job, op):
        rid = job["run_id"]
        status, kind = op["status"], op["kind"]
        if status in ("pending", "running", "queued"):
            reason = op["error"] or "Reconcile the original operation"
            db.execute("UPDATE fleet_jobs SET reason=%s WHERE run_id=%s", (reason, rid))
            event(db, rid, "waiting", reason)
            return
        db.execute("UPDATE fleet_jobs SET operation_id=NULL WHERE run_id=%s", (rid,))
        result = op["result"] or {}
        detail = kind + " · " + status
        if state := result.get("state"):
            if "witness" in state:
                detail += f" · R{state['document']['version']} · worker step {state['witness']['seq']}"
                if kind == "wake" and status == "succeeded":
                    prior = db.execute(
                        """SELECT params FROM operations WHERE run_id=%s AND kind='approve'
                      AND status='succeeded' ORDER BY seq DESC LIMIT 1""",
                        (rid,),
                    ).fetchone()
                    if prior and prior["params"]["base_revision"] != state["revision"]:
                        event(
                            db,
                            rid,
                            "stale_approval",
                            "R1 approval invalid · review the changed PO and exception",
                        )
            else:
                detail += f" · {state['passed']}/{state['total']} tests · {state['sha256'][:12]}"
        if kind == "worker_loss" and status == "succeeded":
            detail += f" · generation {result['generation']} · replay gap {result['replay_gap']} · drain unverified"
        if op["error"]:
            detail += " · " + op["error"]
        event(db, rid, "operation", detail)
        if job["status"] == "cleaning" and kind != "destroy":
            return
        if job["intermission"] and job["status"] != "cleaning":
            try:
                outcome = im.settle(db, job, op)
            except Conflict as exc:
                im.note(db, rid, "blocked", str(exc), "blocked")
                change(db, rid, "blocked", "Manual review", str(exc))
                return
            if outcome == "complete":
                cleanup(db, job, "completed")
            elif outcome == "paused":
                change(db, rid, "paused", "Paused", "Operator hold · explicit resume required")
            elif outcome == "failed":
                change(db, rid, "blocked", "Manual review", op["error"] or detail)
            else:
                phase = "Preempted" if outcome == "suspended" else "Duration sweep"
                db.execute(
                    """UPDATE fleet_jobs j SET stage=%s,reason=i.reason FROM intermission i
                              WHERE i.run_id=j.run_id AND j.run_id=%s""",
                    (phase, rid),
                )
            return
        if job["target"] and kind == "reconcile_ci":
            # A receipt lookup settles accounting only. A cancellation target
            # can already be set when an earlier removal failed.
            if db.execute(
                "SELECT 1 FROM resources WHERE run_id=%s AND (NOT destroyed OR removing) LIMIT 1",
                (rid,),
            ).fetchone():
                change(db, rid, "blocked", "Cleanup blocked", "Resource deletion is unconfirmed.")
                return
            change(db, rid, job["target"], "Resources released", op["error"] or "Past receipt imported")
        elif status != "succeeded":
            retry = status == "denied" and kind in ("approve", "publish", "select")
            change(db, rid, "review" if retry else "blocked", "Review required", op["error"] or detail)
        elif kind in ("publish", "reconcile_ci"):
            change(
                db,
                rid,
                "published",
                "Receipt verified",
                (
                    "One synthetic exception · "
                    if job["manifest"]["task"] == "invoice"
                    else "One synthetic publication · "
                )
                + ("confirmed by lookup" if result.get("lookup") else "acknowledged"),
            )
        else:
            db.execute(
                "UPDATE fleet_jobs SET reason=%s WHERE run_id=%s",
                ("Waiting for the next dispatch turn", rid),
            )

    def tick(self, slot=1):
        if not 1 <= slot <= self.slots:
            raise ValueError("Invalid dispatch slot")
        if self.native_pool is not None:
            self.native_pool.refresh(self.database)
        with self.database.connect() as db:
            with db.transaction():
                if self.workstreams:
                    db.execute("SET LOCAL idle_in_transaction_session_timeout='5s'")
                    db.execute("SET LOCAL lock_timeout='3s'")
                if not db.execute(
                    "SELECT pg_try_advisory_xact_lock(204186,%s) AS ok", (slot,)
                ).fetchone()["ok"]:
                    return False
                db.execute("SELECT pg_advisory_xact_lock(204185)")
                if self.replay_only:
                    limits = self.workstreams.workflow.limits(db)
                    if slot > limits["slots"]:
                        return False
                    self.tenant_slots = limits["tenant_slots"]
                if self.workstreams:
                    self.workstreams.workflow.reclaim(db, local_only=self.replay_only)
                if not self.replay_only:
                    stale = db.execute(
                        """UPDATE fleet_jobs SET slot=NULL WHERE slot=%s
                           AND manifest->>'task' IS DISTINCT FROM 'workstream' RETURNING run_id""",
                        (slot,),
                    ).fetchone()
                    if stale:
                        event(
                            db, stale["run_id"], "restart", f"Reclaimed slot {slot} · reconcile persisted intent"
                        )
                rid = self.claim(db, slot)
                local_fork = (
                    rid
                    and self.workstreams
                    and db.execute(
                        "SELECT 1 FROM runs WHERE id=%s AND provider='local-fork'", (rid,)
                    ).fetchone()
                )
                if local_fork:
                    # Claim the durable activity and its placement in the same commit.
                    lease = self.workstreams.workflow.begin(db, rid, slot)
                elif rid:
                    if self.replay_only:
                        raise Conflict("Expected a replayable local task")
                    # Only non-leased provider work needs the session lock.
                    db.execute("SELECT pg_advisory_lock(204186,%s)", (slot,))
            if not rid:
                return rid is False
            if local_fork:
                # No session lock or placement connection lives through the
                # work. The result transaction releases the slot on success.
                db.close()
                self.workstreams.advance(rid, lease)
                return True
            try:
                if self.native_pool is not None:
                    # A native Worker always takes its provider-wide lock. This
                    # private ledger admits one run and one dispatch at a time.
                    self.native_pool.check_ledger(db, rid)
                    self.worker.tick()
                else:
                    self.worker.tick(run_id=rid)
            finally:
                with db.transaction():
                    job = current(db, rid)
                    op = db.execute(
                        "SELECT * FROM operations WHERE id=%s", (job["operation_id"],)
                    ).fetchone()
                    db.execute("UPDATE fleet_jobs SET slot=NULL WHERE run_id=%s", (rid,))
                    event(db, rid, "release", f"Slot {slot}")
                    # An operator can withdraw an unsent wake after claim.
                    if op is not None and job["provider"] != "local-fork":
                        self.settle(db, job, op)
            return True
