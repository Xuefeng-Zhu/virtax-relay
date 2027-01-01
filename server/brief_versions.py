from . import agents, brief_plan, brief_spec, controller
from .form_loop import sha


def _field(body, name, default=None):
    if isinstance(body, dict):
        return body.get(name, default)
    return getattr(body, name, default)


def _guarded(fn, *args):
    try:
        return fn(*args)
    except controller.Conflict:
        raise
    except Exception as exc:
        raise controller.Conflict(str(exc))


def is_task(v):
    return v.get("blueprint") == "github_app" and v.get("field_id") == "nextTask"


def prepare(service, actor, v, stream_id, supplied, now):
    prompt = _guarded(brief_plan.make_prompt, v["snapshot"], v["brief"])
    pair = service.app_gate.begin(actor, v, stream_id, supplied)
    if not isinstance(pair, agents.Pair):
        raise controller.Conflict("malformed app_gate.begin result")
    if not isinstance(v, dict) or "snapshot" not in v or "brief" not in v:
        raise controller.Conflict("malformed version")
    if not isinstance(v.get("events"), list):
        raise controller.Conflict("malformed version events")
    v.update(design=None, plan_state="pending", decision=None, amendment="")
    v["events"].append(
        {
            "kind": "plan_intent",
            "at": now,
            "sha256": sha(prompt),
        }
    )
    return pair


def revise(latest, v, body, now):
    if not isinstance(latest, dict) or not isinstance(v, dict):
        raise controller.Conflict("malformed version")
    if latest.get("stage") not in ("review", "approved"):
        raise controller.Conflict("latest stage must be review or approved")
    if latest.get("design") is None:
        raise controller.Conflict("latest design is required")
    if latest.get("plan_state") != "ready":
        raise controller.Conflict("plan_state must be ready")
    for key in ("brief", "agents", "snapshot", "pool_id", "pool_generation"):
        if v.get(key) != latest.get(key):
            raise controller.Conflict("immutable field mismatch: " + key)
    if not isinstance(v.get("events"), list):
        raise controller.Conflict("malformed version events")

    decision = _field(body, "decision")
    if not (decision is None or (type(decision) is int and decision in (0, 1))):
        raise controller.Conflict("decision must be strictly 0, 1, or None")
    amendment = _field(body, "amendment")
    if not isinstance(amendment, str):
        raise controller.Conflict("amendment must be a string")
    if amendment:
        amendment = _guarded(brief_plan.require_text, amendment, 200)
    excluded = _field(body, "excluded") or []
    if (
        excluded == latest.get("excluded", [])
        and decision == latest.get("decision")
        and amendment == latest.get("amendment", "")
        and v.get("factory") == latest.get("factory")
    ):
        raise controller.Conflict("no-op revision")

    v["excluded"] = excluded
    previous_digest = latest["digest"]

    v["design"] = latest["design"]
    v["plan_state"] = "ready"
    v["decision"] = decision
    v["amendment"] = amendment

    _guarded(brief_spec.validate_spec, v)
    if _guarded(brief_spec.scope, v) is None:
        raise controller.Conflict("scope does not resolve")

    v["events"].append(
        {
            "kind": "plan_revision",
            "at": now,
            "previous_digest": previous_digest,
            "excluded": excluded,
            "decision": decision,
            "amendment": amendment,
        }
    )
    return v


def approve(v):
    if not isinstance(v, dict):
        raise controller.Conflict("malformed version")
    if v.get("plan_state") != "ready":
        raise controller.Conflict("plan_state must be ready")
    if v.get("design") is None:
        raise controller.Conflict("design is required")
    _guarded(brief_spec.validate_spec, v)
    if _guarded(brief_spec.scope, v) is None:
        raise controller.Conflict("scope does not resolve")
    return v
