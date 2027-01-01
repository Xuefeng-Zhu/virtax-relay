import json


def scoped_prompt(payload):
    data = json.loads(payload)
    data["prompt"] = data["prompt"] + (
        " Tie the diagnosis and assessment strictly to the observed inputs, "
        "actions, and states; do not broadly infer or extrapolate. Prefer "
        "literal labels, render each numeric check on one line, and give an "
        "isolated number only as a whole non-control line, with no controls "
        "or extraneous text."
    )
    return json.dumps(data, sort_keys=True, ensure_ascii=False)

from . import brief_spec, flow_checks, flow_plan

OPS = ("contains", "absent", "before")
STATUSES = ("pass", "fail", "untested")
MIN_CHECKS = 2
MAX_CHECKS = 8
MAX_REPLY_BYTES = 3500
MAX_STRING = 400


def _approved(v):
    scope = brief_spec.scope(v)
    checks = scope.get("checks") if isinstance(scope, dict) else None
    return checks if isinstance(checks, list) else []


def _numbered(checks):
    rows = []
    for i, check in enumerate(checks, 1):
        try:
            text = json.dumps(check, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(check)
        rows.append("%d. %s" % (i, text))
    return "\n".join(rows)


def _base_prompt(payload):
    data = json.loads(payload)
    if not isinstance(data, dict) or type(data.get("prompt")) is not str:
        raise ValueError("expected a JSON object with a string 'prompt' field")
    return payload


def diagnosis(v, frames):
    objective = brief_spec.objective(v)
    checks = _approved(v)
    prompt = _base_prompt(flow_plan.diagnosis(objective, frames))
    n = len(checks)
    extra = (
        "\n\nMANDATORY SCHEMA ADDITION:\n"
        '- Every criterion MUST include a "covers" field: an array of the 1-based numbers '
        "of the approved checks listed below that this assertion directly tests. Use [] only "
        "for regression anchors that preserve already-passing behavior.\n"
        "- Every approved check number from 1 to %d MUST appear in at least one criterion's "
        '"covers". If you cannot honestly map a check, omit the coverage rather than lie.\n'
        "- Give %d to %d compact, realistic, non-duplicate criteria that demonstrate both "
        "genuine pass preservation and genuine failure.\n"
        "- Keep the entire JSON reply under %d bytes.\n"
        "\nApproved checks (1-based):\n%s"
        % (n, MIN_CHECKS, MAX_CHECKS, MAX_REPLY_BYTES, _numbered(checks))
    )
    payload = json.loads(prompt)
    payload["prompt"] += extra
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def rules(v, issue, frames):
    checks = _approved(v)
    n = len(checks)
    if not isinstance(issue, dict):
        raise ValueError("issue must be a JSON object")
    if type(issue.get("finding")) is not str:
        raise ValueError("issue.finding must be a string")
    if type(issue.get("impact")) is not str:
        raise ValueError("issue.impact must be a string")
    criteria = issue.get("criteria")
    if not isinstance(criteria, list):
        raise ValueError("issue.criteria must be an array")
    covered = set()
    stripped = []
    for idx, criterion in enumerate(criteria):
        where = "criteria[%d]" % idx
        if not isinstance(criterion, dict):
            raise ValueError(where + " must be an object")
        frame = criterion.get("frame")
        label = criterion.get("label")
        op = criterion.get("op")
        value = criterion.get("value")
        covers = criterion.get("covers")
        if type(frame) is not int:
            raise ValueError(where + ".frame must be an int")
        if type(label) is not str:
            raise ValueError(where + ".label must be a string")
        if type(op) is not str or op not in OPS:
            raise ValueError(where + ".op must be one of " + repr(OPS))
        if type(value) is not str:
            raise ValueError(where + ".value must be a string")
        if criterion.get("other") is not None and type(criterion["other"]) is not str:
            raise ValueError(where + ".other must be a string when present")
        if not isinstance(covers, list):
            raise ValueError(where + ".covers must be an array of 1-based check numbers")
        for num in covers:
            if type(num) is not int or not 1 <= num <= n:
                raise ValueError(where + ".covers entries must be ints in 1..%d" % n)
            covered.add(num)
        stripped.append({k: val for k, val in criterion.items() if k != "covers"})
    missing = [i for i in range(1, n + 1) if i not in covered]
    if missing:
        raise ValueError("approved checks not mapped by any criterion: " + repr(missing))
    copy = {k: val for k, val in issue.items() if k != "criteria"}
    copy["criteria"] = stripped
    return flow_checks.rules(copy, frames)


def review(v, frames, criteria):
    objective = brief_spec.objective(v)
    checks = _approved(v)
    prompt = _base_prompt(flow_plan.review(objective, frames, criteria))
    n = len(checks)
    extra = (
        "\n\nMANDATORY SCHEMA ADDITION:\n"
        '- The reply MUST include an "assessment" array with exactly one entry per approved '
        "check (%d entries total), each entry exactly: "
        '{"id": <1-based int>, "status": "pass"|"fail"|"untested", '
        '"frame": <int>, "actual": "<what was actually observed>"}.\n'
        "- Ground every assessment in the behavior actually observed in the frames; never "
        "assume or invent results. Use EXACTLY these four keys: pass, finding, frames, assessment. "
        "For each pass, cite a seq from a criterion that explicitly covers the corresponding id. "
        "A failed text check remains failed even if the change looks close.\n"
        "\nApproved checks (1-based):\n%s" % (n, _numbered(checks))
    )
    payload = json.loads(prompt)
    payload["prompt"] += extra
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def verdict(v, obj, frames, criteria):
    if not isinstance(obj, dict):
        raise ValueError("verdict payload must be an object")
    checks = _approved(v)
    n = len(checks)
    if not isinstance(frames, list):
        raise ValueError("frames must be an array")
    base = {k: val for k, val in obj.items() if k != "assessment"}
    flow_checks.verdict(base, frames)
    if type(obj.get("pass")) is not bool:
        raise ValueError("verdict.pass must be a boolean")
    assessment = obj.get("assessment")
    if not isinstance(assessment, list):
        raise ValueError("verdict.assessment must be an array")
    if len(assessment) != n:
        raise ValueError("verdict.assessment must hold exactly one entry per approved check (%d)" % n)
    seqs = set()
    for i, frame in enumerate(frames):
        if not isinstance(frame, dict) or type(frame.get("seq")) is not int:
            raise ValueError("frames[%d] must be an object with an integer 'seq'" % i)
        seqs.add(frame["seq"])
    seen = set()
    for i, entry in enumerate(assessment):
        where = "assessment[%d]" % i
        if not isinstance(entry, dict) or set(entry.keys()) != {"id", "status", "frame", "actual"}:
            raise ValueError(where + " must be exactly {id, status, frame, actual}")
        if type(entry["id"]) is not int or not 1 <= entry["id"] <= n:
            raise ValueError(where + ".id must be an int in 1..%d" % n)
        if type(entry["status"]) is not str or entry["status"] not in STATUSES:
            raise ValueError(where + ".status must be one of " + repr(STATUSES))
        if type(entry["frame"]) is not int or entry["frame"] not in seqs:
            raise ValueError(where + ".frame is out of bounds (0-based frame seq)")
        if type(entry["actual"]) is not str or not entry["actual"].strip():
            raise ValueError(where + ".actual must be a string")
        if entry["id"] in seen:
            raise ValueError(where + ".id duplicates an earlier assessment")
        if entry["status"] == "pass" and not any(
            entry["id"] in c["covers"] and c["frame"] == entry["frame"] for c in criteria
        ):
            raise ValueError("assessment not backed by a mapped observation")
        seen.add(entry["id"])
    if seen != set(range(1, n + 1)):
        raise ValueError("assessment must cover every approved check exactly once")
    result = dict(obj)
    independent = all(entry["status"] == "pass" for entry in assessment)
    result["pass"] = bool(obj["pass"]) and independent
    return result


def _safe(value, depth=0):
    if value is None or type(value) in (bool, int, float):
        return value
    if type(value) is str:
        if value.startswith("data:image") or value.startswith("iVBOR"):
            return "[image omitted]"
        return value if len(value) <= MAX_STRING else value[:MAX_STRING] + "..."
    if depth >= 4:
        return None
    if isinstance(value, list):
        return [_safe(item, depth + 1) for item in value[:25]]
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            key = key if type(key) is str else str(key)
            low = key.lower()
            if "png" in low or "image" in low:
                continue
            out[key] = _safe(item, depth + 1)
        return out
    return str(value)[:MAX_STRING]


def _failed_row(row):
    if not isinstance(row, dict):
        return False
    status = row.get("status")
    if type(status) is str and status.strip().lower() not in ("", "pass", "passed", "ok"):
        return True
    return (
        row.get("passed") is False
        or row.get("pass") is False
        or row.get("ok") is False
        or row.get("failed") is True
    )


def feedback(answer, prior):
    answer = answer if isinstance(answer, dict) else {}
    prior = prior if isinstance(prior, dict) else {}
    attempt = prior.get("attempt")
    attempt = attempt if isinstance(attempt, dict) else {}
    rows = attempt.get("checks")
    rows = rows if isinstance(rows, list) else []
    report = prior.get("verdict")
    report = report if isinstance(report, dict) else {}
    assessments = report.get("assessment")
    if not isinstance(assessments, list):
        assessments = report.get("assessments")
    if not isinstance(assessments, list):
        assessments = []
    path = answer.get("path") or prior.get("path")
    where = path if type(path) is str and path else "the same file"
    out = {
        "proposal": {
            "path": _safe(answer.get("path")),
            "edits": _safe(answer.get("edits")),
        },
        "failed": [_safe(row) for row in rows if _failed_row(row)],
        "finding": _safe(report.get("finding")),
        "assessments": [_safe(entry) for entry in assessments],
        "reason": (
            "Rewrite " + where + " against the original code (discard your previous edit) "
            "using this concrete feedback: fix every failed check row and every "
            "fail/untested assessment listed; keep the same file path, do not rename or "
            "move the file."
        ),
    }
    return json.loads(json.dumps(out, ensure_ascii=False, default=str))
