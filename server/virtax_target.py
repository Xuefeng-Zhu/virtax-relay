"""Task selector logic for the existing workstream service."""
import os, re, shutil
from typing import Literal
from fastapi import HTTPException
from pathlib import Path
from typing import Any, Callable
from .flow_build import _TAILWIND_RE

_LANE_STATES = frozenset({"ready","busy","revoked","disconnected","unsupported"})
from pydantic import BaseModel, ConfigDict, ValidationError, ValidationInfo, field_validator, model_validator
HEX64 = re.compile(r"^[0-9a-f]{64}$")
SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class Choice(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    kind: Literal["local", "virtax"]
    pool: str = ""
    worker: str = ""
    generation: int = 0
    grant: str = ""
    allocation: str = ""
    image: str = ""

    @field_validator("pool", "worker", "grant", "allocation", "image")
    @classmethod
    def _format(cls, v: str, info: ValidationInfo) -> str:
        if v and info.field_name in ("allocation", "image") and not HEX64.fullmatch(v):
            raise ValueError("invalid sha256 hex")
        if v and info.field_name not in ("allocation", "image") and (len(v) > 90 or not SLUG.fullmatch(v)):
            raise ValueError("invalid slug")
        return v

    @model_validator(mode="after")
    def _kind_rules(self) -> "Choice":
        fields = (self.pool, self.worker, self.grant, self.allocation, self.image)
        if self.kind == "virtax" and (not all(fields) or self.generation <= 0):
            raise ValueError("virtax requires all fields and positive generation")
        if self.kind == "local" and (self.model_fields_set != {"kind"}):
            raise ValueError("local sets no fields beyond kind")
        return self


def _owner(actor) -> bool:
    get = actor.get if isinstance(actor, dict) else lambda k, d=None: getattr(actor, k, d)
    return get("tenant") == "atlas" and get("role") == "owner"


def _current_pin(service) -> dict:
    lane = getattr(service, "task_lane", None)
    if lane is None:
        if getattr(service, "local_development", False):
            return {"kind": "local"}
        raise HTTPException(409, "no task target configured")
    raw = lane.pin()
    lane.require(raw)
    try:
        return Choice.model_validate(raw).model_dump(exclude_defaults=True)
    except ValidationError:
        raise HTTPException(422, "invalid target pin") from None


def offer(service: Any, actor: Any) -> dict[str, Any]:
    if not _owner(actor):
        return {"state": "owner-required", "pin": None}
    lane = getattr(service, "task_lane", None)
    if lane is not None:
        try:
            status = lane.status()
        except Exception:
            return {"state":"disconnected","pin":None}
        if status not in _LANE_STATES:
            status = "unsupported"
        if status != "ready":
            return {"state": status, "pin": None}
        try:
            pin = Choice.model_validate(lane.pin()).model_dump(exclude_defaults=True)
        except Exception:
            return {"state": "disconnected", "pin": None}
        return {"state": "ready", "pin": pin}
    if bool(getattr(service, "local_development", False)):
        return {"state": "local", "pin": {"kind": "local"}}
    return {"state": "unconfigured", "pin": None}


def bind(
    service: Any,
    actor: Any,
    v: dict[str, Any],
    body: Any,
    previous: dict[str, Any] | None,
) -> None:
    target = body.target
    if v.get("field_id") != "nextTask":
        if target is not None and target.model_dump(exclude_defaults=True):
            raise HTTPException(status_code=422, detail="target not allowed for this field")
        return
    if not _owner(actor):
        raise HTTPException(403, "owner scope required")
    explicit = target.model_dump(exclude_defaults=True) if target is not None else None
    prior = (previous or {}).get("target")
    if explicit is not None:
        if prior is not None and explicit != prior:
            raise HTTPException(status_code=409, detail="target change forbidden")
        new_target = explicit
    else:
        new_target = prior
    if not new_target:
        raise HTTPException(status_code=422, detail="target required")
    v["target"] = new_target
    guard(service, actor, v)


def guard(service: Any, actor: Any, v: dict[str, Any]) -> None:
    if v.get("field_id") != "nextTask":
        return
    if not _owner(actor):
        raise HTTPException(403, "owner scope required")
    target = v.get("target")
    if _current_pin(service) != target:
        raise HTTPException(status_code=403, detail="pin mismatch")
    kind = (target or {}).get("kind")
    if kind == "local":
        if (v.get("github") or {}).get("mode") == "app":
            raise HTTPException(status_code=403, detail="local target forbids github app mode")
        return
    if (v.get("factory") or {}).get("mode") != "browser":
        raise HTTPException(status_code=422, detail="virtax target requires factory browser mode")
    files = (v.get("snapshot") or {}).get("files") or {}
    for filename, source in files.items():
        if filename.endswith(".css") and _TAILWIND_RE.search(source):
            raise HTTPException(status_code=422, detail=f"tailwind css not allowed in {filename}")


def ready(v: dict[str, Any], legacy: Callable[[], bool]) -> bool:
    if (v.get("target") or {}).get("kind") != "virtax":
        return bool(legacy())
    return (
        os.name == "posix"
        and shutil.which("node") is not None
        and (Path(__file__).resolve().parents[1] / "web" / "node_modules" / "relay-ts-ast").exists()
    )


def record(v, kind, detail) -> None:
    if kind not in ("guest_intent", "guest_verified"):
        raise ValueError("unsupported event kind")
    target = v.get("target")
    if v.get("field_id") != "nextTask" or not isinstance(target, dict) or target.get("kind") != "virtax":
        raise ValueError("event not authorized for this target")
    if not isinstance(detail, dict):
        raise ValueError("detail must be a mapping")
    step, nonce = detail.get("step"), detail.get("nonce")
    if step not in ("A1", "B1", "B2") or not isinstance(nonce, str) or not HEX64.fullmatch(nonce):
        raise ValueError("invalid step or nonce")
    if detail.get("target") != target:
        raise ValueError("detail target mismatch")
    required = {"step", "nonce", "target"} | ({"build", "screens"} if kind == "guest_verified" else set())
    if set(detail) != required:
        raise ValueError("unexpected or missing detail fields")
    if kind == "guest_verified":
        screens = detail["screens"]
        if (not isinstance(detail["build"], dict) or not isinstance(screens, list) or not screens
                or any(not isinstance(s, str) or not HEX64.fullmatch(s) for s in screens)):
            raise ValueError("invalid build or screens")
    events = v.get("events") or []
    if any(isinstance(e, dict) and e.get("kind") == kind and e.get("step") == step for e in events):
        raise ValueError("repeat event forbidden")
    if kind == "guest_verified":
        intents = [e for e in events if isinstance(e, dict) and e.get("kind") == "guest_intent"
                   and e.get("step") == step]
        if len(intents) != 1 or intents[0].get("nonce") != nonce or intents[0].get("target") != target:
            raise ValueError("requires exactly one matching prior intent")
