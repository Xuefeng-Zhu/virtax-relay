"""Brief authoring: run the QA planning call for a freshly persisted task
version and fold the outcome into the stream, fail-closed."""

from . import agents, brief_plan, brief_spec, compute
from .form_loop import check_meta, sha
from .form_patch import parse_json


class _Held(Exception):
    """Internal signal: fold the current version into the held state."""

    def __init__(self, reason="unknown"):
        super().__init__(reason)
        self.reason = reason


def _require(cond, reason="unknown"):
    if not cond:
        raise _Held(reason)


def _cost_usd(meta):
    if isinstance(meta, dict):
        return meta.get("cost_usd")
    return getattr(meta, "cost_usd", None)


def complete(service, actor, stream_id, v, call):
    from . import workstreams as ws  # local import avoids a cycle

    design = None
    meta = None
    call_reason = None
    try:
        prompt = brief_plan.make_prompt(v["snapshot"], v["brief"])
        intent_events = v.get("events") or []
        _require(bool(intent_events))
        intent = intent_events[-1]
        _require(intent.get("kind") == "plan_intent")
        _require(intent.get("sha256") == sha(prompt))
        raw, meta = agents.invoke(call, v, "qa", prompt)
        check_meta(meta, prompt, raw, v=v, role="qa")
        _require(_cost_usd(meta) == 0)
        design = {
            "protocol": "scoped-v3",
            "raw": raw,
            "meta": meta,
            "plan": brief_plan.parse_plan(parse_json(raw)),
        }
    except Exception:
        # No retries: any dispatch or validation error is just "unknown".
        call_reason = "unknown"
        design = None
        meta = None

    with service.database.connect() as db:
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(%s)", (ws.ADVISORY_LOCK,))
            data = service._load(db, actor, stream_id)
            cur = data["versions"][-1]
            events = cur.setdefault("events", [])
            mark = len(events)
            try:
                _require(
                    cur.get("number") == v.get("number")
                    and cur.get("digest") == v.get("digest")
                    and cur.get("stage") == "review"
                    and cur.get("plan_state") == "pending",
                    "stale",
                )
                compute.validate_actor(db, actor, lock=True)
                service._pool_check(db, actor, cur)
                _require(agents.matches(service.app_gate, cur), "gate")
                _require(ws.digest(cur) == cur.get("digest"), "digest")
                _require(
                    isinstance(design, dict) and design.get("plan") is not None,
                    call_reason or "design",
                )
                cur["design"] = design
                cur["plan_state"] = "ready"
                events.append({"kind": "plan_result", "at": ws._now(db), "meta": meta})
                cur["digest"] = ws.digest(cur)
                brief_spec.validate_spec(cur)
            except Exception as exc:
                # Fail closed: safe reason only, never raw output or details.
                reason = exc.reason if isinstance(exc, _Held) else "unknown"
                del events[mark:]
                cur.update(stage="held", plan_state="held", design=None)
                events.append({"kind": "plan_held", "at": ws._now(db), "reason": reason})
            service._save(db, actor, stream_id, data)
    # service.get enforces actor access; never return internal views directly.
    return service.get(actor, stream_id)
