"""A closed task catalog and operator contract. No paths or executable input from clients."""

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .controller import Command, Conflict
from .publish import BINDING

ARCHIVE = Path(__file__).resolve().parents[1] / "results/agent-point/trial.json"
ARCHIVE_HASH = "1f5946934f7534f70a222945b82255132314062cda96a36b8f7d604764add67d"
CANDIDATES = ("candidate-a", "candidate-b")
FINAL = ("completed", "cancelled", "expired", "held")
RUNNABLE = ("queued", "running", "publishing", "pausing", "cleaning")


def event(db, rid, kind, detail):
    db.execute("INSERT INTO fleet_events(run_id,kind,detail) VALUES (%s,%s,%s)", (rid, kind, detail))


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=64, pattern=r"^[^\p{C}]+$")
    task: Literal["duration", "fee", "invoice"]
    model: Literal["fixture", "recorded"]
    budget: int = Field(ge=1, le=2)
    priority: Literal["batch", "urgent"] | None = None
    deadline_seconds: int = Field(ge=60, le=3600)

    @model_validator(mode="after")
    def supported(self):
        if self.priority and (self.task != "duration" or self.model != "fixture"):
            raise ValueError("Intermission supports only the duration fixture")
        if self.model == "recorded" and self.task != "fee":
            raise ValueError("The recorded proposals cover fee.py only")
        return self

    def resolve(self):
        if self.task == "invoice":
            return dict(
                **self.model_dump(exclude_none=True),
                workspace="synthetic/procurement",
                artifact="PO exception",
                oracle="Invoice lines against current PO",
                max_branches=1,
                max_points=0,
                max_recoveries=0,
            )
        fee = self.task == "fee"
        return dict(
            **self.model_dump(exclude_none=True),
            workspace="synthetic/parking" if fee else "synthetic/timers",
            artifact=self.task + ".py",
            oracle="Fee thresholds · 0–1440 min" if fee else "Duration grammar · milliseconds",
            max_branches=1 if self.priority else 3,
            max_points=0 if self.priority else 3,
            max_recoveries=0 if self.priority else 1,
        )


def proposals(manifest):
    if manifest["task"] == "duration":
        return [dict(strategy=s) for s in ("quick", "robust")]
    if manifest["model"] == "fixture":
        expressions = ["125 * ((minutes + 14) // 30)", "min(1000, 125 * ((minutes + 14) // 30))"]
    else:
        try:
            data = ARCHIVE.read_bytes()
        except OSError:
            raise Conflict("Recorded proposals unavailable") from None
        if hashlib.sha256(data).hexdigest() != ARCHIVE_HASH:
            raise Conflict("Recorded proposals failed the archive hash check")
        expressions = [
            e["expression"] for e in json.loads(data)["events"] if e["kind"] == "model_result"
        ]
    return [dict(expression=e) for e in expressions]


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal[
        "pause",
        "resume",
        "cancel",
        "cleanup",
        "revoke",
        "grant",
        "select",
        "approve",
        "publish",
        "reconcile",
        "worker_loss",
        "advance",
    ]
    branch_id: str | None = Field(None, pattern="^br_[a-f0-9]{32}$")
    generation: int | None = Field(None, ge=1, le=2**31 - 1)
    artifact_sha256: str | None = Field(None, pattern="^[a-f0-9]{64}$")
    policy_version: int | None = Field(None, ge=1, le=2**31 - 1)
    base_revision: str | None = Field(None, pattern="^[a-f0-9]{64}$")
    approval_id: str | None = Field(None, pattern="^op_[a-f0-9]{32}$")
    simulate: Literal["normal", "lost_ack", "unknown"] = "normal"

    @model_validator(mode="after")
    def bound(self):
        required = {
            "worker_loss": {"branch_id", "generation"},
            "advance": {"base_revision"},
            "select": {"branch_id", "generation", "artifact_sha256"},
            "approve": set(BINDING),
            "publish": {*BINDING, "approval_id"},
        }.get(self.action, set())
        keys = self.model_fields_set - {"action"}
        if self.action == "publish":
            keys = keys - {"simulate"}
        if keys != required or any(getattr(self, k) is None for k in required):
            raise ValueError("Supply only the exact binding for this action")
        return self

    def command(self, db, job):
        data = self.model_dump(exclude_unset=True, exclude={"action"})
        kind = self.action
        if kind == "advance":
            branch = db.execute(
                "SELECT id,generation,state FROM branches WHERE run_id=%s AND name='main'",
                (job["run_id"],),
            ).fetchone()
            if (
                not branch
                or self.base_revision != branch["state"]["revision"]
                or branch["state"]["document"]["version"] != 1
            ):
                raise Conflict("Expected the worker's paused R1 document")
            return Command(
                kind="advance", branch_id=branch["id"], generation=branch["generation"], **data
            )
        if kind == "reconcile":
            sent = db.execute(
                """SELECT o.id,o.params FROM operations o JOIN reservations r ON o.id=r.operation_id
                 WHERE r.run_id=%s AND r.status='sent' AND o.kind='publish' AND o.status='review'""",
                (job["run_id"],),
            ).fetchone()
            if not sent:
                raise Conflict("No unresolved publication")
            return Command(
                kind="reconcile_ci",
                publication_id=sent["id"],
                branch_id=sent["params"]["branch_id"],
                generation=sent["params"]["generation"],
            )
        if kind == "select":
            candidate = db.execute(
                """SELECT state FROM branches WHERE run_id=%s AND id=%s AND generation=%s
                AND name IN ('candidate-a','candidate-b') AND phase='running'""",
                (job["run_id"], self.branch_id, self.generation),
            ).fetchone()
            if not candidate or candidate["state"]["sha256"] != self.artifact_sha256:
                raise Conflict("Candidate hash or generation changed")
            if candidate["state"]["passed"] != candidate["state"]["total"]:
                raise Conflict("Every test must pass before selection")
            data.pop("artifact_sha256")
        return Command(kind=kind, **data)


def available(job, role):
    state = job["status"]
    if role not in ("operator", "owner") or state == "cleaning":
        return []
    if job["unresolved"]:
        # Only historical GETs are legal, including after compute cleanup.
        return (["reconcile"] if not job["operation_id"] else []) + (
            [] if state in FINAL else ["cancel"] + (["revoke"] if job["allowed"] else [])
        )
    if state in FINAL or job["expired"]:
        return []
    if state == "published":
        return ["cleanup"]
    if state == "blocked":
        return ["cancel"]
    actions = ["cancel", "revoke" if job["allowed"] else "grant"]
    invoice = job["manifest"]["task"] == "invoice"
    if state == "paused":
        actions.append("resume")
        if invoice and not job["advanced"]:
            actions.append("advance")
    if state in ("queued", "running", "review"):
        actions.append("pause")
    if state == "review":
        if not invoice and not job["selected"]:
            actions.append("select")
            if not job["recovered"]:
                actions.append("worker_loss")
        elif job["allowed"]:
            actions.append("approve")
            if job["approved"]:
                actions.append("publish")
    return actions


def next_step(db, job):
    """Derive the next step from committed branch observations, including after rewind."""
    rid = job["run_id"]
    if job["status"] == "cleaning":
        item = db.execute(
            """SELECT id,removing FROM resources WHERE run_id=%s AND NOT destroyed
            ORDER BY kind,id LIMIT 1""",
            (rid,),
        ).fetchone()
        if item and item["removing"]:
            raise Conflict("Unconfirmed deletion. Inspect the resource ledger.")
        return Command(kind="destroy", resource_id=item["id"]) if item else None
    branches = {
        b["name"]: b
        for b in db.execute(
            """SELECT b.*, (SELECT c.id FROM checkpoints c
         WHERE c.branch_id=b.id AND c.run_id=b.run_id ORDER BY created_at LIMIT 1) AS own_point
         FROM branches b WHERE b.run_id=%s ORDER BY created_at""",
            (rid,),
        )
    }

    def step(kind, b, **kwargs):
        return Command(kind=kind, branch_id=b["id"], generation=b["generation"], **kwargs)

    if not branches or any(b["phase"] == "uncertain" for b in branches.values()):
        raise Conflict("Unverified placement. Operator review required.")
    pausing = job["status"] == "pausing"
    for b in branches.values():
        if b["phase"] == ("running" if pausing else "hibernated"):
            return step("hibernate" if pausing else "wake", b)
    if pausing or job["manifest"]["task"] == "invoice":
        return None
    main = branches["main"]
    if not main["own_point"]:
        return step("checkpoint", main)
    for name in CANDIDATES:
        if name not in branches:
            return step("fork", main, name=name, checkpoint_id=main["own_point"])
    for i, name in enumerate(CANDIDATES):
        b = branches[name]
        if not b["own_point"]:
            return step("checkpoint", b)
        if b["state"]["progress"] == main["state"]["progress"]:
            return step("mutate", b, **proposals(job["manifest"])[i])
    return None
