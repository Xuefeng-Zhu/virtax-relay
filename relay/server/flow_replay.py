"""Remap recorded browser actions onto the current frame by control identity."""

_OPS = frozenset(("fill", "select", "enter", "click"))


def _s(v):
    return v if isinstance(v, str) else ""


def remap(action, original_frame, current_frame):
    """Return a new action dict whose control id is resolved in current_frame.

    The source control is located by id in original_frame, then re-identified
    in current_frame by kind + exact nonempty name when unique on both pages,
    else by kind + identical nonempty context when that context is unique on
    both pages (context also serves as the key when the name is blank).
    No positional/index fallback. Raises ValueError on path mismatch, missing
    or ambiguous source/target, name collisions that context cannot resolve,
    or a target that is disabled in the frame just before the action.
    """
    if original_frame.get("path") != current_frame.get("path"):
        raise ValueError(
            "path mismatch: %r != %r" % (original_frame.get("path"), current_frame.get("path"))
        )

    op = action.get("op")
    if op == "reload":
        return {"op": "reload"}
    if op not in _OPS:
        raise ValueError("unsupported op: %r" % (op,))

    orig = original_frame.get("controls") or []
    cur = current_frame.get("controls") or []

    src = [c for c in orig if c.get("id") == action.get("id")]
    if len(src) != 1:
        raise ValueError("source id %r missing or duplicated in original frame" % (action.get("id"),))
    src = src[0]

    kind = src.get("kind")
    name = _s(src.get("name"))
    context = _s(src.get("context"))

    o_kind = [c for c in orig if c.get("kind") == kind]
    c_kind = [c for c in cur if c.get("kind") == kind]

    if name:
        o_named = [c for c in o_kind if _s(c.get("name")) == name]
        c_named = [c for c in c_kind if _s(c.get("name")) == name]
        if len(o_named) == 1 and len(c_named) == 1:
            target = c_named[0]
        else:
            if not context:
                raise ValueError("ambiguous name %r and no context" % name)
            o_ctx = [c for c in o_named if _s(c.get("context")) == context]
            c_ctx = [c for c in c_named if _s(c.get("context")) == context]
            if len(o_ctx) != 1 or len(c_ctx) != 1:
                raise ValueError("name %r not uniquely resolvable by context" % name)
            target = c_ctx[0]
    else:
        if not context:
            raise ValueError("control has neither name nor context")
        o_ctx = [c for c in o_kind if _s(c.get("context")) == context]
        c_ctx = [c for c in c_kind if _s(c.get("context")) == context]
        if len(o_ctx) != 1 or len(c_ctx) != 1:
            raise ValueError("context %r not uniquely resolvable" % context)
        target = c_ctx[0]

    if target.get("disabled"):
        raise ValueError("target control id %r is disabled" % (target.get("id"),))

    new_action = {"op": op, "id": target.get("id")}
    if "value" in action:
        new_action["value"] = action["value"]
    return new_action
