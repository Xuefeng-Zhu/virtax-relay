import html
import json

from . import brief_choice as ev
from . import brief_limits, brief_plan, flow_policy
from .form_loop import check_meta
from .form_patch import parse_json

_PLAN_KEYS = ("goal", "checks", "out_of_scope", "question")


def _strict_bit(x):
    return isinstance(x, int) and not isinstance(x, bool) and x in (0, 1)


def validate_spec(v):
    if v.get("field_id") != "nextTask" or v.get("repair") is not True:
        raise ValueError("spec requires field_id 'nextTask' and repair True")
    if not flow_policy.validate_spec(dict(v, field_id="publicNext", repair=False)):
        raise ValueError("flow_policy rejected spec")
    brief = v.get("brief")  # immutable user input
    if not isinstance(brief, str) or not brief or len(brief) > 500:
        raise ValueError("brief must be a non-empty string")
    design = v.get("design")
    if design is None:
        return  # pending: nothing beyond source and brief validation
    if not isinstance(design, dict) or not ev.valid_design(design):
        raise ValueError("design must be {raw, meta, plan}")
    raw, meta, plan = design["raw"], design["meta"], design["plan"]
    if not isinstance(raw, str) or not isinstance(meta, dict) or not isinstance(plan, dict):
        raise ValueError("bad design field types")
    prompt = brief_plan.make_prompt(v["snapshot"], v["brief"], scoped=ev.modern(v))  # recomputed independently
    check_meta(meta, prompt, raw, v=v, role="qa")  # raises on mismatch
    if brief_plan.parse_plan(parse_json(raw)) != plan or set(plan) != set(_PLAN_KEYS):
        raise ValueError("plan does not match parsed raw")
    decision = v.get("decision")
    if plan["question"] is None:
        if decision is not None:
            raise ValueError("decision present but plan has no question")
    elif decision is not None and not _strict_bit(decision):
        raise ValueError("decision must be None (unanswered pre-approval) or strict int 0/1")
    amendment = v.get("amendment", "")
    if not isinstance(amendment, str) or not 0 <= len(amendment) <= 200:
        raise ValueError("amendment must be a string of length 0..200")


def scope(v):
    design = v.get("design")
    plan = design.get("plan") if isinstance(design, dict) else None
    if not plan:
        raise ValueError("missing plan")
    if plan.get("question") is not None and v.get("decision") is None:
        raise ValueError("unanswered question")
    if ev.modern(v):
        return ev.resolve(plan, v.get("decision"), v.get("excluded", []), v.get("amendment", ""), brief_limits.selected)
    return brief_limits.selected(plan, v.get("excluded", []), v.get("decision"), v.get("amendment", ""))


def objective(v):
    return json.dumps(
        {
            "request": v["brief"],
            "binding_scope": scope(v),
            "decision_text": v["design"]["plan"]["question"]["options"][v["decision"]]["answer"]
            if v.get("decision") is not None
            else None,
            "priority": "decision and checks take priority over ambiguities; do not test non-goals",
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _esc(s):
    return html.escape(str(s), quote=False)


def _indent(text, pad="    "):
    return "\n".join(pad + line for line in str(text).splitlines())


def draft(v, report):
    # Deterministic local PR preview only. Never publish; permissions are
    # enforced by the calling controller.
    verdict = report.get("verdict") or {}
    rows = verdict.get("assessment") or []
    if not rows or any(not isinstance(r, dict) or not r.get("status") for r in rows):
        return None  # not all assessed
    final = report["branches"][1]["attempts"][-1]
    if not final["passed"] or not verdict["pass"] or any(r["status"] != "pass" for r in rows):
        return None  # failed: only a passed last B yields a draft
    plan = v["design"]["plan"]
    issue = report.get("issue") or {}
    decision = v.get("decision")
    if plan.get("question") is None:
        decision_text = "No question was posed; default scope applies."
    elif decision is None:
        decision_text = "Question unanswered (pre-approval)."
    else:
        decision_text = ("" if ev.modern(v) else plan["question"]["ask"] + " ") + plan["question"]["options"][decision]["answer"]
    amendment = v.get("amendment", "")
    if amendment:
        decision_text += " Amendment: " + amendment

    lines = [
        "Base " + v["snapshot"]["repo"] + " @ " + v["snapshot"]["revision"],
        "",
        "File " + report["path"],
        "",
        "## User decision",
        _indent(_esc(decision_text)),
        "",
        "## What changed",
        "Original",
        _indent(_esc(issue.get("finding", ""))),
        "After repair",
        _indent(_esc(verdict.get("finding", ""))),
        "",
        "## Evidence",
        "| id | status | actual | frame |",
        "| --- | --- | --- | --- |",
    ]
    for r in rows:
        lines.append(
            "| " + " | ".join(_esc(r.get(k, "")) for k in ("id", "status", "actual", "frame")) + " |"
        )
    for check in scope(v)["checks"]:
        lines.append("| " + " | ".join((_esc(check), "scope", "", "scope")) + " |")
    from . import brief_observations
    if brief_observations.current(report):
        cut = next((i for i, line in enumerate(lines) if line.startswith("## What changed")), len(lines))
        lines = lines[:cut] + ["## Recorded changes", *brief_observations.evidence(report), "", "## Approved checks", *[_indent(_esc(check)) for check in scope(v)["checks"]]]
    if ev.modern(v):
        from .brief_scoped import record_evidence
        lines += ["", "## Observed regions (original vs candidate)", *record_evidence(report)]
    lines += [
        "",
        "## Explicitly untested",
        "- out_of_scope (non-goals, not tested):",
    ]
    lines += ["  - " + _esc(x) for x in scope(v)["out_of_scope"]]
    lines.append("- Original upstream build/tests were not run.")
    body = "\n".join(lines)

    sha = final["sha256"]
    return {
        "title": scope(v)["goal"],
        "repo": v["snapshot"]["repo"],
        "base": v["snapshot"]["revision"],
        "sha256": sha,
        "path": report["path"],
        "body": body,
    }
