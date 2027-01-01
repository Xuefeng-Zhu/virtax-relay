"""Workstreams: scoped local demonstration service (synthetic design).

This controller exposes only the approved public app, form and order workflows, reached through the private opt-in Vibe CLI with browser QA and local POSIX isolation. Default templates require no external model and perform no writes.
Workstream definitions are durable here. Fleet dispatches through the shared run ledger.
"""

import hashlib
import json
import re
import uuid
from datetime import timezone
from typing import Literal, Optional

import fastapi
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from durable.worker import TRANSIENT_ERRORS

from . import (
    agents,
    app_loop,
    app_routes,
    brief_api,
    brief_author,
    brief_gate,
    brief_versions,
    catalog_source,
    compute,
    controller,
    factory_binding,
    factory_routes,
    flow_api,
    flow_gate,
    form_loop,
    form_routes,
    journey_loop,
    journey_policy,
    line_ledger,
    line_records,
    line_runtime,
    order_loop,
    order_runtime,
    review_plan,
    shop_auto,
    shop_gate,
    virtax_runner,
    virtax_target,
)
from .access import Access
from .db import policy
from .execution import snapshot, workstream_plan
from .jobs import event
from .task_requirement import validate_requirement
from .task_view import task_view
from .task_workflow import TaskWorkflow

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


def _app(v):
    return isinstance(v, dict) and v.get("blueprint") == "github_app"


def _form(v):
    return isinstance(v, dict) and v.get("blueprint") == "github_form"


def _journey(v):
    return v.get("blueprint") == "github_form" and (v.get("snapshot") or {}).get("schema") == "journey/1"


def _runtime_form(v):

    return journey_loop if _journey(v) else form_loop


def _bind_journey(service, v, body):
    submitted = body.journey
    gate = getattr(service.form_gate, "journey", False)
    if submitted is not None and not _journey(v):
        raise ValueError("journey submitted for a non-journey version")
    if _journey(v):
        if not gate or submitted is None:
            raise ValueError("journey version requires gate and submission")
        brief = v.get("brief")
        if not isinstance(brief, str) or not 12 <= len(brief) <= 450:
            raise ValueError("brief must be a string of 12..450 chars")
        v["journey"] = submitted.model_dump()
        field = journey_policy.field(v)
        v["question"] = journey_policy.clarify(field, v["brief"])["question"]
        if journey_policy.examples(v) != v["examples"]:
            raise ValueError("journey examples do not match version examples")
    elif gate and v.get("blueprint") == "github_form":
        raise ValueError("github_form blueprint requires a valid journey")


def _gate(service, v):
    if _app(v):
        return service.app_gate
    if _form(v):
        return service.form_gate
    return service.order_gate


def _live(v):
    return isinstance(v, dict) and v.get("blueprint") in (
        "orders_live",
        "github_form",
        "github_app",
    )


def is_pages(v):
    return v.get("blueprint") == "github_app" and v.get("field_id") == "completedPage"


def is_shop_auto(v):
    return (
        isinstance(v, dict)
        and v.get("blueprint") == "github_app"
        and v.get("field_id") == "shopAuto"
    )


def _require_atlas_owner(actor):
    if getattr(actor, "tenant", None) != "atlas" or getattr(actor, "role", None) != "owner":
        raise fastapi.HTTPException(403, "forbidden")


def resolve_shop(service, actor, body):
    _require_atlas_owner(actor)
    gate = getattr(service, "app_gate", None)
    if not isinstance(gate, shop_gate.OneShot):
        raise fastapi.HTTPException(403, "forbidden")
    if not gate.available():
        raise fastapi.HTTPException(403, "forbidden")
    if catalog_source.digest(gate.auto) != body.source_ref:
        raise fastapi.HTTPException(403, "forbidden")
    if getattr(body, "field_id", None) != "shopAuto":
        raise fastapi.HTTPException(403, "forbidden")
    return gate.auto


def arm_shop(service, actor, v, stream_id, permit):
    if not is_shop_auto(v):
        raise fastapi.HTTPException(403, "forbidden")
    _require_atlas_owner(actor)
    gate = getattr(service, "app_gate", None)
    if not isinstance(gate, shop_gate.OneShot):
        raise fastapi.HTTPException(403, "forbidden")
    if v.get("stage") != "approved" or not v.get("approved_by"):
        raise fastapi.HTTPException(403, "forbidden")
    if not gate.arm(stream_id, v, permit):
        raise fastapi.HTTPException(403, "forbidden")
    return True


def is_flow(v):
    return v.get("blueprint") == "github_app" and v.get("field_id") == "publicNext"


def accept_shop_event(v, kind, detail):
    if brief_versions.is_task(v):
        brief_api.event(kind,detail,v)
        return True
    if is_flow(v):
        flow_api.event(kind, detail, v)
        return True
    if kind.startswith("flow_"):
        raise ValueError("Wrong execution profile")
    if kind in ("shop_phase", "shop_intent", "shop_result"):
        if not is_shop_auto(v):
            raise ValueError("shop event kind requires a shopAuto task")
        shop_auto.shop_event(kind, detail, v)
        return True
    if is_shop_auto(v):
        raise ValueError("disallowed event kind for shopAuto: %r" % (kind,))
    return False


def is_discovery(v):
    return v.get("blueprint") == "github_app" and v.get("field_id") == "shopReview"

def resolve_app(service, db, actor, body):
    if body.field_id in ("publicNext","nextTask"):
        return service.app_gate.resolve(actor, body.source_ref)
    if body.field_id == "shopAuto":
        return resolve_shop(service, actor, body)
    if body.field_id != "shopReview":
        return app_routes.resolve(db, actor, body.source_ref)
    shop = getattr(service.app_gate, "shop", None)
    if (actor.tenant == "atlas" and actor.role == "owner" and isinstance(shop, dict)
            and catalog_source.digest(shop) == body.source_ref):
        return shop
    raise fastapi.HTTPException(403, "Unapproved review source")

def choose_app(v):
    if brief_versions.is_task(v):
        return brief_api
    if is_flow(v):
        return flow_api
    if is_shop_auto(v):
        return shop_auto
    if is_discovery(v):
        from . import discovery_review as mod
    elif is_pages(v):
        from . import pages_loop as mod
    else:
        mod = app_loop
    return mod

def allow_field(service, field_id):
    gate = service.app_gate
    if isinstance(gate, brief_gate.Gate):
        return field_id == "nextTask"
    if isinstance(gate, flow_gate.Gate):
        return field_id == "publicNext"
    if isinstance(gate, shop_gate.OneShot):
        return field_id == "shopAuto"
    return field_id == "duplicates" or (field_id == "completedPage" and bool(getattr(gate, "pages", False))) or (
        field_id == "shopReview" and isinstance(getattr(gate, "shop", None), dict))


def _title(v):
    if is_flow(v) or brief_versions.is_task(v):
        return v["brief"]
    if is_shop_auto(v):
        return "Check repeated cart additions · " + v["snapshot"]["repo"]
    if is_discovery(v):
        return "Prevent false cart confirmations · " + v["snapshot"]["repo"]
    prefix = "Reopen completed work in " if is_pages(v) else "Prevent duplicate tasks in "
    return prefix + v["snapshot"]["repo"]


def check_explore(v, kind, step, has):
    pages_b1 = is_pages(v) and step == "B1"
    if kind in ("explore_intent", "explore_result"):
        if not pages_b1:
            raise controller.Conflict("explore events are only allowed for pages at B1")
        required = "agent_result" if kind == "explore_intent" else "explore_intent"
        if not has(required, "B1"):
            raise controller.Conflict(f"{kind} requires {required} at B1")
    elif pages_b1 and kind == "browser_result" and not has("explore_result", "B1"):
        raise controller.Conflict("browser_result requires explore_result at B1")


def _orders(v):
    return isinstance(v, dict) and v.get("blueprint") in ("orders", "orders_live")


def _runtime(v):
    if _app(v):
        return choose_app(v)
    if _form(v):
        return _runtime_form(v)
    if _live(v):
        return order_loop
    if _orders(v):
        return order_runtime
    return line_runtime


def _revision(v):
    if _form(v) or _app(v):
        return v["snapshot"]["revision"]
    if _orders(v):
        return "northwind-local@" + order_runtime.REVISION
    return PUBLIC_REVISION


def plan(repair):
    return workstream_plan(repair)


def _now(db):
    # The controller and workers can have different clocks. Stamp events in
    # the same database that serializes writes to the reviewed version.
    at = db.execute("SELECT clock_timestamp() AS at").fetchone()["at"]
    return at.astimezone(timezone.utc).isoformat()


def digest(v, *, prior_pins=None):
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
    if _orders(v):
        payload["revision"] = _revision(v)
        payload["proposals"] = _runtime(v).pins()
        payload["blueprint"] = v["blueprint"]
        payload["scope"] = v["scope"]
        if _live(v):
            payload["brief"] = v.get("brief")
            payload["columns"] = v.get("columns")
    if _form(v):
        payload.update(
            revision=_revision(v),
            proposals=_runtime_form(v).pins(),
            blueprint="github_form",
            field_id=v["field_id"],
            source_ref=catalog_source.digest(v["snapshot"]),
            brief=v["brief"],
        )
    if _app(v):
        payload.update(
            blueprint="github_app",
            revision=_revision(v),
            proposals=choose_app(v).pins(),
            field_id=v["field_id"],
            source_ref=catalog_source.digest(v["snapshot"]),
            brief=v["brief"],
        )
    if brief_versions.is_task(v):
        if v.get("target") or (v.get("stage") == "selected" and not v.get("target")):
            payload["proposals"] = virtax_runner.digest_pins(v, payload["proposals"])
        payload.update(excluded=v.get("excluded",[]),design=v.get("design"),decision=v.get("decision"),amendment=v.get("amendment",""),plan_state=v.get("plan_state"))
    if _journey(v):
        payload.update({"journey": v["journey"], "question": v["question"]})
    if prior_pins is not None and _live(v) and "agents" not in v:
        payload["proposals"] = prior_pins
    if "agents" in v:
        payload["agents"] = v["agents"]
        payload["runtime_pin"] = agents.runtime_pin()
    payload.update(factory_binding.fields(v))
    if "requirement" in v:
        payload["requirement"] = v["requirement"]
    if v.get("guidance") is not None:
        payload["guidance"] = v["guidance"]
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _task_label(v):
    if v.get("requirement"):
        return v["requirement"].splitlines()[0][:90].rstrip()
    return factory_binding.label(v)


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
        if brief_versions.is_task(v) and v.get("design"):
            from . import brief_choice as ev
            from . import brief_spec
            if ev.modern(v):
                v["scope_choices"] = ev.preview(v)
                try:
                    v["effective_scope"] = brief_spec.scope(v)
                except ValueError:
                    v["effective_scope"] = None
            from .brief_limits import unsupported
            v["unsupported_checks"]=[i for i,c in enumerate(v["design"]["plan"]["checks"]) if unsupported(c)]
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
            revision=_revision(v)
            if _form(v) or _app(v)
            else (order_runtime.REVISION if _orders(v) else BASE_PIN),
            events=observed[rid]["events"] if rid in observed else v["events"],
            status=observed[rid]["status"] if rid in observed else None,
            selected=v.get("selection"),
            checkpoints=checkpoints,
        )
    out["task"] = task_view(out, BASE_PIN)
    if _app(out["versions"][-1]):
        latest = out["versions"][-1]
        out["task"].update(
            project=latest["snapshot"]["repo"],
            revision=latest["snapshot"]["revision"],
            blueprint=(latest["factory"]["name"] if latest.get("factory") else "github_app"),
        )
    if _form(out["versions"][-1]):
        latest = out["versions"][-1]
        out["task"].update(
            project=latest["snapshot"]["repo"],
            revision=latest["snapshot"]["revision"],
            blueprint="github_form",
        )
    if _orders(out["versions"][-1]):
        out["task"]["project"] = order_runtime.PROJECT
        out["task"]["revision"] = order_runtime.REVISION
        out["task"]["blueprint"] = out["versions"][-1]["blueprint"]
    return out


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class ExampleIn(_Strict):
    input: str
    expected: int


class Journey(_Strict):
    rule: Literal["minlength", "maxlength", "min", "max"]
    limit: int
    required: bool


class JourneyBody(_Strict):
    journey: Journey | None = None


class CreateBody(factory_binding.Fields, JourneyBody):
    blueprint: Optional[Literal["orders", "orders_live", "github_form", "github_app"]] = None
    requirement: str | None = None
    source_ref: Optional[str] = None
    field_id: Optional[str] = None
    brief: str | None = None
    columns: list[str] | None = None
    guidance: review_plan.Guidance | None = None
    scope: Literal["matching", "page"] | None = None
    examples: list[ExampleIn]
    repair: bool
    pool_id: Literal["linux", "cluster"]
    pool_generation: int


class ReviseBody(CreateBody):
    decision: int | None = None
    amendment: str = ""
    excluded: list[int] | None = None
    version: int
    digest: str


class VersionBody(_Strict):
    version: int
    digest: str


class SelectBody(VersionBody):
    branch: Literal["A", "B"]
    sha256: str


class Service:
    wire_for = factory_routes.wire_for

    def __init__(self, database):
        self.database = database
        self._started = False
        self.workflow = TaskWorkflow(database)
        self.order_gate = None
        self.form_gate = None
        self.app_gate = None
        self.github_wires = {}

    # ---- migration (explicitly called once at startup) -------------------
    def start(self):
        if self._started:
            return
        self.workflow.engine.migrate()
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            factory_routes.init(self, db)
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
            # Keep leased work for the scheduler. Legacy claims have no replay contract.
            rows = db.execute("SELECT tenant, id, data FROM ws_lines FOR UPDATE").fetchall()
            for row in rows:
                data = row["data"]
                changed = False
                for v in data.get("versions", []):
                    if brief_versions.is_task(v) and v.get("plan_state")=="pending":
                        v.update(stage="held",plan_state="held")
                        v["events"].append({"kind":"plan_held","at":_now(db),"reason":"interrupted"})
                        changed=True
                    if v.get("stage") == "running":
                        if self.workflow.recoverable(db, row["tenant"], v, startup=True):
                            continue
                        if v.get("engine") == "fleet" and v.get("run_id"):
                            self._close(db, v["run_id"], "held", "Interrupted after dispatch")
                        v["stage"] = "held"
                        v["events"].append(
                            {
                                "kind": "reconciled_held",
                                "at": _now(db),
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

    def _pool_check(self, db, actor, v):
        factory_binding.guard(self, db, actor, v)
        gen = compute.require_pool(db, actor, v["pool_id"])
        if gen != v["pool_generation"]:
            raise controller.Conflict("pool generation changed; a fresh version is required")
        return gen

    def _new_version(self, number, body, generation, db, actor, previous=None):
        v = {
            "number": number,
            "examples": [e.model_dump() for e in body.examples],
            "repair": body.repair,
            "tasks": plan(body.repair),
            "pool_id": body.pool_id,
            "pool_generation": generation,
        }
        requirement = body.requirement if body.requirement is not None else (previous or {}).get("requirement")
        if requirement is not None:
            if body.blueprint not in (None, "orders") or any(
                getattr(body, key) is not None or (previous or {}).get(key) is not None
                for key in ("factory", "github", "target")
            ):
                raise fastapi.HTTPException(422, "Task requirements are only supported on local examples.")
            try:
                v["requirement"] = validate_requirement(requirement.strip())
            except ValueError as exc:
                raise fastapi.HTTPException(422, str(exc)) from exc
        try:
            if body.blueprint == "github_app":
                if (
                    actor.role != "owner"
                    or actor.tenant != "atlas"
                    or self.app_gate is None
                    or not allow_field(self, body.field_id)
                    or body.scope is not None
                    or body.columns is not None
                ):
                    raise fastapi.HTTPException(403, "forbidden github_app version")
                v.update(
                    blueprint="github_app",
                    snapshot=resolve_app(self, db, actor, body),
                    field_id=body.field_id,
                    source_ref=body.source_ref,
                    brief=body.brief,
                )
            elif body.blueprint == "github_form":
                if actor.tenant != "atlas" or actor.role != "owner" or self.form_gate is None:
                    raise fastapi.HTTPException(403, "Atlas owner required")
                if body.scope is not None or body.columns is not None:
                    raise fastapi.HTTPException(403, "scope and columns are not allowed for github_form")
                snap = form_routes.resolve(db, actor, body.source_ref)
                v.update(
                    blueprint="github_form",
                    snapshot=snap,
                    source_ref=body.source_ref,
                    field_id=body.field_id,
                    brief=body.brief,
                )
            else:
                if body.field_id is not None or body.source_ref is not None:
                    raise fastapi.HTTPException(
                        403, "field_id and source_ref are only allowed for github_form or github_app"
                    )
            if body.blueprint in ("orders", "orders_live"):
                if body.scope is None:
                    raise ValueError("scope is required for order blueprints")
                v["blueprint"] = body.blueprint
                v["scope"] = body.scope
            elif body.scope is not None:
                raise ValueError("scope is only valid for order blueprints")
            if v.get("blueprint") == "orders_live":
                if self.order_gate is None:
                    raise fastapi.HTTPException(403, "orders_live requires a configured order gate")
                v["brief"] = body.brief
                v["columns"] = body.columns
            elif not _form(v) and not _app(v) and (body.brief is not None or body.columns is not None):
                raise ValueError("brief and columns are only valid for orders_live")
            _bind_journey(self, v, body)
            review_plan.attach(v, body.guidance, self._actor_name(actor))
            _runtime(v).validate_spec(v)
        except ValueError as exc:
            raise fastapi.HTTPException(422, "invalid examples: %s" % exc)
        if _live(v):
            try:
                agents.pin(_gate(self, v), v)
            except ValueError as exc:
                raise controller.Conflict(str(exc)) from exc
        factory_binding.bind(self, db, actor, body, v, previous)
        v["digest"] = digest(v)
        v.update(
            {
                "stage": "review",
                "approved_by": None,
                "run_id": None,
                "report": None,
                "selection": None,
                "events": [{"kind": "created" if number == 1 else "revised", "at": _now(db)}],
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
    def create(self, actor, key, profile, body, *, plan_permit=None, reviewed=False):
        action, path = "create", "/api/workstreams"
        payload = body.model_dump(mode="json", exclude_none=True)
        with self.database.connect() as db, db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
            compute.validate_actor(db, actor, lock=True)
            replay = self._dedupe(db, actor, key, profile, action, path, payload)
            if replay is not None:
                return _public(db, actor, self._load(db, actor, replay))
            self._role(actor, {"owner", "operator"})
            if body.blueprint == "orders_live":
                if actor.tenant != "atlas" or actor.role != "owner":
                    raise fastapi.HTTPException(403, "only atlas owners can create orders_live")
                if self.order_gate is None:
                    raise fastapi.HTTPException(403, "order gate is not available")
            gen = compute.require_pool(db, actor, body.pool_id)
            if gen != body.pool_generation:
                raise controller.Conflict("pool_generation is stale")
            v = self._new_version(1, body, gen, db, actor)
            stream_id = "ws_" + uuid.uuid4().hex
            factory_binding.claim(db, actor, stream_id, v)
            if brief_versions.is_task(v):
                if not reviewed:
                    raise fastapi.HTTPException(403, "Confirm source review and public sharing scope.")
                call = brief_versions.prepare(self,actor,v,stream_id,plan_permit,_now(db))
                v["digest"]=digest(v)
            data = {
                "id": stream_id,
                "title": _title(v)
                if _app(v)
                else _form(v)
                and (v["snapshot"]["repo"] + " · Validate " + v["field_id"])
                or (
                    "Reconcile filtered shipments"
                    if _live(v)
                    else (order_runtime.TITLE if _orders(v) else TITLE)
                ),
                "version": 1,
                "versions": [v],
            }
            data["title"] = _task_label(v) or data["title"]
            db.execute(
                "INSERT INTO ws_lines (tenant, id, data) VALUES (%s,%s,%s)",
                (actor.tenant, stream_id, Jsonb(data)),
            )
            self._record(db, actor, key, action, path, payload, stream_id)
            if not brief_versions.is_task(v):
                return _public(db, actor, data)
        return brief_author.complete(self,actor,stream_id,v,call)

    def revise(self, actor, key, profile, stream_id, body):
        action, path = "revise", "/api/workstreams/%s/revise" % stream_id
        payload = body.model_dump(mode="json", exclude_none=True)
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
            if body.blueprint == "orders_live":
                if actor.tenant != "atlas" or actor.role != "owner":
                    raise fastapi.HTTPException(403, "only atlas owners can create orders_live")
                if self.order_gate is None:
                    raise fastapi.HTTPException(403, "order gate is not available")
            gen = compute.require_pool(db, actor, body.pool_id)
            if gen != body.pool_generation:
                raise controller.Conflict("pool_generation is stale")
            if body.blueprint != latest.get("blueprint"):
                raise controller.Conflict("blueprint cannot change between revisions")
            if (_form(latest) or _app(latest)) and (
                body.field_id != latest["field_id"] or body.source_ref != latest["source_ref"]
            ):
                raise controller.Conflict(
                    "A revision cannot change field_id or source_ref. Resubmit with the current field_id and source_ref, or create a new stream for the changed field."
                )

            review_plan.preserve(latest, body.guidance)
            new_v = self._new_version(latest["number"] + 1, body, gen, db, actor, latest)
            if (
                _journey(new_v)
                and new_v.get("number") != 1
                and all(
                    new_v.get(key) == latest.get(key)
                    for key in ("journey", "brief", "pool_id", "pool_generation", "repair", "agents")
                )
            ):
                raise controller.Conflict("a journey revision must change a meaningful field")
            if brief_versions.is_task(new_v):
                self._role(actor, {"owner"})
                brief_versions.revise(latest,new_v,body,_now(db))
                new_v["digest"]=digest(new_v)
            elif body.decision is not None or body.amendment or body.excluded is not None:
                raise controller.Conflict("This plan does not support scoped answers.")
            review_plan.reject_unchanged(latest, new_v)
            self.workflow.supersede(db, actor.tenant, latest)
            if latest["stage"] not in ("selected", "tested"):
                latest["stage"] = "superseded"
                latest["events"].append({"kind": "superseded", "at": _now(db)})
            data["title"] = _task_label(new_v) or data.get("title")
            data["versions"].append(new_v)
            data["version"] = new_v["number"]
            self._save(db, actor, stream_id, data)
            self._record(db, actor, key, action, path, payload, stream_id)
            return _public(db, actor, data)

    def approve(self, actor, key, profile, stream_id, body):
        action, path = "approve", "/api/workstreams/%s/approve" % stream_id
        payload = body.model_dump(mode="json")
        if actor.role == "owner" and actor.tenant == "atlas" and self.form_gate is not None:
            latest = self.get(actor, stream_id)["versions"][-1]
            if (
                _form(latest)
                and latest["stage"] == "review"
                and latest["digest"] == body.digest
                and latest["number"] == body.version
            ):
                env = _runtime_form(latest).environment()
                if not env["ready"]:
                    raise controller.Conflict(
                        "Form preview is unavailable: "
                        + str(env.get("reason", "runtime not ready"))
                        + ". Install Node.js and the Playwright package, then retry the approval."
                    )
                try:
                    if _journey(latest):
                        observed = [
                            {"valid": c["actual"]} for c in journey_loop.make(latest, None, [])["checks"]
                        ]
                    else:
                        observed = form_loop.browser(latest, latest["snapshot"]["text"], 0)
                except Exception as exc:
                    raise controller.Conflict(
                        "Form preview could not be executed: "
                        + str(exc)
                        + ". Verify ../scripts/form-browser.cjs and retry the approval."
                    )
                if all(
                    obs["valid"] == bool(ex["expected"]) for obs, ex in zip(observed, latest["examples"])
                ):
                    raise controller.Conflict(
                        "Form gate stopped the approval: the browser preview matched every expected example result. Review the form and its examples, then resubmit a new version before approving."
                    )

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
            if _live(v) and not agents.matches(_gate(self, v), v):
                raise controller.Conflict("agent pin mismatch")
            if brief_versions.is_task(v):
                brief_versions.approve(v)
            review_plan.authorize(v)
            v["stage"] = "approved"
            v["approved_by"] = self._actor_name(actor)
            v["events"].append({"kind": "approved", "at": _now(db)})
            self._save(db, actor, stream_id, data)
            self._record(db, actor, key, action, path, payload, stream_id)
            return _public(db, actor, data)

    def run(self, actor, key, profile, stream_id, body, *, shop_permit=None):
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
            if _app(v):
                ready = virtax_target.ready(v, lambda: bool(choose_app(v).environment().get("ready")))
            elif _form(v):
                ready = bool(_runtime_form(v).environment().get("ready"))
            elif _orders(v):
                ready = bool(order_runtime.environment().get("ready"))
            else:
                ready = bool(ready)
            if not ready:
                raise controller.Conflict(
                    "The local runtime required by this stream is not ready. Complete the environment setup and retry the operation."
                )

            self._pool_check(db, actor, v)
            if _live(v):
                if actor.tenant != "atlas" or actor.role != "owner":
                    raise controller.Conflict("live tasks require an atlas owner")
                if _live(v) and not agents.matches(_gate(self, v), v):
                    raise controller.Conflict("agent pin mismatch")
                if is_flow(v) or brief_versions.is_task(v):
                    from .fleet import require_capacity
                    require_capacity(db, actor)
                    self.app_gate.arm(actor, v, stream_id, shop_permit)
                if is_shop_auto(v):
                    from .fleet import require_capacity
                    require_capacity(db, actor)
                    arm_shop(self, actor, v, stream_id, shop_permit)
                if _gate(self, v) is None or not _gate(self, v).armed(stream_id, v["digest"]):
                    raise controller.Conflict("Terminal approval is required for this plan")
            run_id = "wr_" + uuid.uuid4().hex
            v["engine"] = "fleet"
            v["stage"] = "queued"
            v["run_id"] = run_id
            v["budget"] = 2 + int(bool(v["repair"]))
            v["spent"] = 0
            v["reservations"] = []
            line_ledger.admit(db, actor, key, stream_id, v, _revision(v))
            self.workflow.admit(db, actor.tenant, stream_id, v, _live(v))
            v["events"].append({"kind": "queued", "at": _now(db), "run_id": run_id})
            self._save(db, actor, stream_id, data)
            self._record(db, actor, key, action, path, payload, stream_id)
            return _public(db, actor, data)

    def _close(self, db, rid, stage, reason):
        # Completion releases local capacity. A held intent stays in manual review,
        # with any unknown evaluation's reservation still held, never refunded.
        ops = db.execute(
            """UPDATE fleet_jobs SET status=%s, stage=%s, reason=%s
               WHERE run_id=%s AND status IN ('queued','running') RETURNING operation_id,slot""",
            ("held" if stage == "held" else "completed", stage, reason, rid),
        ).fetchone()
        if not ops:
            raise controller.Conflict("Run already settled")
        if stage == "held":
            self.workflow.hold(db, rid, reason)
            db.execute(
                """UPDATE operations SET status='review',finished_at=clock_timestamp(),error=%s
                   WHERE run_id=%s AND status IN ('running','queued')""",
                (reason, rid),
            )
        else:
            controller.finish(db, ops["operation_id"], "succeeded", {"stage": stage})
        event(db, rid, stage, reason)
        # Release in the same fenced transaction as the result. A stale
        # worker's finally block must never release a successor's placement.
        if ops["slot"] is not None:
            db.execute("UPDATE fleet_jobs SET slot=NULL WHERE run_id=%s", (rid,))
            event(db, rid, "release", f"Slot {ops['slot']}")

    def claim(self, db, job):
        """Recheck authority on every turn, including after lease expiry."""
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
            first = op["attempts"] == 0 and op["status"] == v["stage"] == "queued"
            resume = (
                op["attempts"] == 1 and op["status"] == v["stage"] == "running"
                and not _live(v) and self.workflow.recoverable(db, actor.tenant, v)
            )
            if (
                job["expired"]
                or op["kind"] != "evaluate_line"
                or not (first or resume)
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
                {"kind": "held", "at": _now(db), "reason": "Grant or claim no longer current"}
            )
            self._save(db, actor, stream_id, data)
            return False
        if resume:
            # One logical evaluation and budget. Worker deliveries are tracked separately.
            event(db, rid, "resume", "Recheck the current grant and reuse completed assessments")
            return True
        if not self.workflow.exists(db, actor.tenant, rid):
            # A pre-migration queued run has no external intent yet.
            self.workflow.admit(db, actor.tenant, stream_id, v, _live(v))
        db.execute("UPDATE operations SET status='running',attempts=1 WHERE id=%s", (op["id"],))
        v["stage"] = "running"
        v["events"].append({"kind": "run_claimed", "at": _now(db), "run_id": rid})
        self._save(db, actor, stream_id, data)
        return True

    def advance(self, run_id, lease):
        with self.workflow.engine.maintain(lease) as activity:
            self._evaluate(run_id, activity)

    def _evaluate(self, run_id, activity):
        lease = activity.lease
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
            if not virtax_target.ready(version, lambda: _runtime(version).environment()["ready"]):
                raise controller.Conflict("execution environment not ready")
            with self.database.connect() as db, db.transaction():
                compute.validate_actor(db, actor, lock=True)
                self._pool_check(db, actor, version)
                line_ledger.current(db, actor, stream_id, version, _revision(version))
                self.workflow.engine.fence(db, lease)
                if lease.tenant != actor.tenant or lease.input != {
                    "stream": stream_id, "version": number, "digest": run_digest,
                } or lease.name != ("relay.external" if _live(version) else "relay.local"):
                    raise controller.Conflict("Workflow binding changed")

            # A restart must visit the exact prefix of prior reservations, once and in order.
            previous = iter(version["reservations"] if lease.attempt > 1 else ())
            def reserve(name, attempt):
                prior = next(previous, None)
                if prior is not None and prior != [name, attempt]:
                    raise controller.Conflict("Reservation prefix changed")
                self._reserve(actor, stream_id, number, run_id, run_digest, name, attempt,
                              lease, reuse=prior is not None)

            if _live(version):
                if actor.tenant != "atlas" or actor.role != "owner":
                    raise controller.Conflict("live tasks require an atlas owner")
                if _gate(self, version) is None:
                    raise controller.Conflict("Terminal approval is required for this plan")
                agents.require(_gate(self, version), version)
                call = _gate(self, version).consume(stream_id, run_digest)

                def audit(kind, detail):
                    if kind not in (
                        "guest_intent", "guest_verified",
                        "flow_phase", "flow_intent", "flow_result",
                        "shop_phase", "shop_intent", "shop_result",
                        "agent_intent",
                        "explore_intent",
                        "explore_result",
                        "agent_result",
                        "browser_result",
                        "qa_intent",
                        "qa_result",
                    ):
                        raise ValueError("invalid event kind")
                    step = detail.get("step")
                    if step not in ("QA", "A1", "B1", "B2"):
                        raise ValueError("invalid step")
                    with self.database.connect() as db, db.transaction():
                        db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
                        compute.validate_actor(db, actor, lock=True)
                        data = self._load(db, actor, stream_id)
                        v = self._find_version(data, number)
                        if v.get("stage") != "running" or v.get("run_id") != run_id:
                            raise controller.Conflict("version is not running")
                        if digest(v) != run_digest or run_digest != v.get("digest"):
                            raise controller.Conflict("digest mismatch")
                        if not v.get("approved_by") or v.get("tasks") != plan(v["repair"]):
                            raise controller.Conflict("version is not approved")
                        self._pool_check(db, actor, v)
                        self.workflow.engine.fence(db, lease)
                        line_ledger.current(db, actor, stream_id, v, _revision(v))
                        reservations = v.get("reservations") or []
                        expected = {"QA": ["A", 1], "A1": ["A", 1], "B1": ["B", 1], "B2": ["B", 2]}[step]
                        if not reservations or reservations[-1] != expected:
                            raise controller.Conflict("latest reservation does not match step")
                        events = v.setdefault("events", [])

                        def has(k, s):
                            return any(e.get("kind") == k and e.get("step") == s for e in events)

                        if kind in ("guest_intent", "guest_verified"):
                            virtax_target.record(v, kind, detail)
                            events.append({"at": _now(db), "kind": kind, **detail})
                            self._save(db, actor, stream_id, data)
                            version["events"] = events
                            return
                        if accept_shop_event(v, kind, detail):
                            events.append({"at": _now(db), "kind": kind, **detail})
                            self._save(db, actor, stream_id, data)
                            version["events"] = events
                            return
                        if any(e.get("kind") == kind and e.get("step") == step for e in events):
                            raise controller.Conflict("event already recorded for kind and step")
                        check_explore(v, kind, step, has)
                        if kind == "agent_result" and not has("agent_intent", step):
                            raise controller.Conflict("agent intent required before agent result")
                        if kind == "browser_result":
                            agent_step = "QA" if step == "A1" else step
                            if not has("agent_result", agent_step):
                                raise controller.Conflict("agent result required before browser result")
                        if kind == "qa_intent":
                            if step not in ("A1", "B1", "B2") or not has("browser_result", step):
                                raise controller.Conflict(
                                    "qa_intent on step %r without browser_result" % step
                                )
                        if kind == "qa_result" and not has("qa_intent", step):
                            raise controller.Conflict("qa_result on step %r without qa_intent" % step)
                        if kind == "agent_intent":
                            if step == "B1" and not has("qa_result", "A1"):
                                raise controller.Conflict("agent_intent B1 requires qa_result on A1")
                            if step == "B2" and not has("qa_result", "B1"):
                                raise controller.Conflict("agent_intent B2 requires qa_result on B1")
                        v["events"].append({"at": _now(db), "kind": kind, **detail})
                        self._save(db, actor, stream_id, data)

                if brief_versions.is_task(version):
                    report = _runtime(version).execute(version, reserve, call, audit, lane=getattr(self, "task_lane", None))
                else:
                    report = _runtime(version).execute(version, reserve, call, audit)
            else:
                reserve.activity = activity.checkpoint
                report = _runtime(version).execute(version, reserve)
            _runtime(version).validate_report(version, report)
        except Exception as exc:
            # Lost PostgreSQL connectivity leaves the attempt for expiry and
            # takeover. A live operation can already have taken effect.
            if lease.name == "relay.local" and isinstance(exc, TRANSIENT_ERRORS):
                raise
            error = type(exc).__name__
            if is_shop_auto(version) or is_flow(version) or brief_versions.is_task(version):
                # Locate a held stage without logging prompts, credentials or exception bodies.
                import traceback
                frames = traceback.extract_tb(exc.__traceback__)
                sites = [f"{f.name}:{f.lineno}" for f in frames if "/server/" in f.filename]
                print("App run held", run_id, error, " > ".join(sites[-5:]), flush=True)
        self._finalize(actor, stream_id, number, run_id, run_digest, report, error, lease)

    def _reserve(self, actor, stream_id, number, run_id, run_digest, name, attempt, lease, *, reuse):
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
            self.workflow.engine.fence(db, lease)
            line_ledger.current(db, actor, stream_id, v, _revision(v))
            expected = [[k[0], int(k[1])] for k in plan(v["repair"]) if k[0] in "AB"]
            if reuse:
                if v["reservations"] != expected[:v["spent"]]:
                    raise controller.Conflict("Invalid prior reservations")
                line_ledger.verify_reservation(db, run_id, name, attempt, run_digest)
                return
            if v["spent"] >= v["budget"] or v["spent"] >= len(expected):
                raise controller.Conflict("reservation budget exhausted")
            if expected[v["spent"]] != [name, attempt]:
                raise controller.Conflict("reservations must be claimed in order")
            line_ledger.reserve(db, run_id, name, attempt, run_digest)
            v["reservations"].append([name, attempt])
            v["spent"] += 1
            v["events"].append({"kind": "reserved", "at": _now(db), "branch": name, "attempt": attempt})
            self._save(db, actor, stream_id, data)

    def _finalize(self, actor, stream_id, number, run_id, run_digest, report, error, lease):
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
                line_ledger.current(db, actor, stream_id, v, _revision(v))
                if is_flow(v) or brief_versions.is_task(v):
                    choose_app(v).reconcile(v, report)
                if is_shop_auto(v):
                    shop_auto.shop_seal.reconcile(v, report, shop_auto.shop_event)
                line_ledger.resolve(db, run_id, report, run_digest)
                line_records.record(db, run_id, report)
                v["report"] = report
                v["stage"] = "tested" if passed else "blocked"
                self.workflow.engine.complete(lease, {
                    "stage": v["stage"], "digest": run_digest,
                    "candidates": {
                        b["name"]: b["attempts"][-1]["sha256"]
                        for b in report["branches"] if b.get("attempts") and b["attempts"][-1]["passed"]
                    },
                }, db=db)
                self._close(db, run_id, v["stage"], "Independent checks complete")
                v["events"].append({"kind": v["stage"], "at": _now(db)})
                self._save(db, actor, stream_id, data)
        except Exception as exc:
            # The commit may have succeeded without sending a reply. A peer
            # consults the ledger and only resumes an expired running attempt.
            if lease.name == "relay.local" and isinstance(exc, TRANSIENT_ERRORS):
                raise
            self._mark_held(actor, stream_id, number, run_id, type(exc).__name__, lease)

    def _mark_held(self, actor, stream_id, number, run_id, reason, lease):
        try:
            with self.database.connect() as db, db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK,))
                # A revoked initiator must still leave a fenced record for the owner.
                data = self._load(db, actor, stream_id)
                v = self._find_version(data, number)
                if v is None or v["stage"] != "running" or v.get("run_id") != run_id:
                    return
                self.workflow.engine.fence(db, lease)
                v["stage"] = "held"
                self._close(db, run_id, "held", reason)
                v["report"] = None
                v["events"].append({"kind": "held", "at": _now(db), "reason": reason})
                self._save(db, actor, stream_id, data)
        except Exception:
            # A stale worker cannot hold a successor. Lease expiry drives reconciliation.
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
            if _app(v) and body.branch != "B":
                raise controller.Conflict("github_app versions selectable only on branch B")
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
            _runtime(reviewed).validate_report(reviewed, reviewed["report"])
            review_plan.evidence(reviewed, attempts[-1])
            source = (
                attempts[-1]["source"]
                if _live(reviewed)
                else _runtime(reviewed)._load_sources()[body.branch + str(len(attempts))]
            )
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
                self.workflow.selected(db, actor.tenant, v, self._actor_name(actor))
            v["stage"] = "selected"
            v["events"].append({"kind": "selected", "at": _now(db), "branch": body.branch})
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
        return {
            **(
                {"agent_profiles": _agent_profiles}
                if (_agent_profiles := agents.profiles(self, actor))
                else {}
            ),
            "items": items,
            "environment": line_runtime.environment(),
            "order_environment": order_runtime.environment(),
            **brief_gate.offer(self,actor),
            **flow_gate.offer(self, actor),
            **shop_gate.offer(self, actor),
            "app_agent": agents.available(self.app_gate, actor) and not isinstance(self.app_gate, (shop_gate.OneShot, flow_gate.Gate, brief_gate.Gate)),
            **({"pages_agent": agents.available(self.app_gate, actor)} if getattr(self.app_gate,"pages",False) else {}),
            **(
                {"journey_agent": agents.available(self.form_gate, actor)}
                if getattr(self.form_gate, "journey", False)
                else {}
            ),
            "form_agent": agents.available(self.form_gate, actor),
            "order_agent": agents.available(self.order_gate, actor),
        }

    def get(self, actor, stream_id):
        response = self._read(actor, stream_id)
        if _live(response["versions"][-1]) and actor.tenant == "atlas" and actor.role == "owner":
            latest = response["versions"][-1]
            response["armed"] = bool(
                latest["stage"] == "approved"
                and _gate(self, latest) is not None
                and (not _live(latest) or agents.matches(_gate(self, latest), latest))
                and _gate(self, latest).armed(stream_id, latest["digest"])
            )
        return response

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
            prior = None
            if digest(v) != v["digest"] and _live(v) and "agents" not in v:
                import json
                from pathlib import Path

                candidate = json.loads(Path(__file__).with_name("legacy_agent_pins.json").read_text())[
                    v["blueprint"]
                ]
                if digest(v, prior_pins=candidate) == v["digest"]:
                    prior = candidate
            if (
                (prior is None and digest(v) != v["digest"])
                or v["report"]["mode"] != "local-fork"
                or not v["approved_by"]
            ):
                raise ValueError("invalid specification")
            if prior is not None:
                content = _runtime(v).bundle(stream_id, v, prior_pins=prior)
            else:
                content = _runtime(v).bundle(stream_id, v)
        except (KeyError, RuntimeError, ValueError, TypeError) as exc:
            raise controller.Conflict("The selected draft cannot be reproduced") from exc
        return fastapi.Response(content=content, media_type="application/zip")


def install(app, database, Actor, Key, wake):
    service = Service(database)
    factory_routes.install(app, service, Actor, Key)
    app_routes.install(app, database, Actor, Key, service)
    form_routes.install(app, database, Actor, Key, service)
    brief_gate.install(app,service,Actor,Key)

    @app.get("/api/workstreams")
    def list_workstreams(actor: Actor):
        return service.list(actor)

    @app.post("/api/workstreams")
    def create_workstream(
        body: CreateBody,
        actor: Actor,
        key: Key,
        profile: str = fastapi.Header(..., alias="X-Relay-Profile"),
        plan_permit: str | None = fastapi.Header(None,alias="X-Relay-Next-Permit"),
        reviewed: str | None = fastapi.Header(None,alias="X-Relay-Reviewed"),
    ):
        return service.create(actor, key, profile, body,plan_permit=plan_permit,reviewed=bool(body.source_ref and body.source_ref==reviewed))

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
        shop_permit: str | None = fastapi.Header(None, alias="X-Relay-Shop-Permit"),
    ):
        result = service.run(actor, key, profile, stream_id, body, shop_permit=shop_permit)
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

    @app.get("/api/workstreams/{stream_id}/orders")
    def orders_preview(
        stream_id: str,
        actor: Actor,
        version: int,
        branch: Literal["A", "B"],
        persona: Literal["admin", "viewer"],
        status: Literal["shipped", "pending", "cancelled", "all"],
        page: int,
        action: Literal["list", "export"],
    ):
        stream = service.get(actor, stream_id)
        v = next((item for item in stream.get("versions", []) if item.get("number") == version), None)
        if v is None or not _orders(v):
            raise fastapi.HTTPException(status_code=404, detail="not found")
        if v.get("stage") not in ("tested", "selected", "blocked") or not v.get("report"):
            raise fastapi.HTTPException(status_code=409, detail="invalid evidence")
        if v.get("digest") != digest(v):
            raise fastapi.HTTPException(status_code=409, detail="invalid evidence")
        if not 1 <= page <= 4:
            raise fastapi.HTTPException(status_code=409, detail="invalid evidence")
        try:
            result = _runtime(v).preview(v, branch, persona, status, page, action)
        except (ValueError, TypeError, IndexError, KeyError):
            raise fastapi.HTTPException(status_code=409, detail="invalid evidence")
        return fastapi.responses.JSONResponse(
            result, status_code=result["code"], headers={"cache-control": "no-store"}
        )

    @app.get("/api/workstreams/{stream_id}/draft")
    def get_workstream_draft(stream_id: str, version: int, actor: Actor):
        return service.draft(actor, stream_id, version)

    return service
