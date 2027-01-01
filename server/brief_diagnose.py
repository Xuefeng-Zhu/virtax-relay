import json
from . import brief_qa, brief_observations, brief_scoped

_FEEDBACK = ("criteria must assert desired postconditions; contains for required new result; "
             "absent only when removal explicitly required; never invent failed check when no defect; "
             "keep positive regression control; restate approved scope and observed states only; "
             "no manual inversion")


def audit(turns, sent):
    if "rediagnose" in turns and "rediagnose" not in sent:
        raise ValueError("rediagnose not locally requested")
    if "rediagnose" in turns and ("replan1" in turns or "replan2" in turns):
        raise ValueError("rediagnose cannot be combined with replan1 or replan2")


def qualify(v, frames, ask, turns, modern=True):
    sent = set()

    def dispatch(tag, payload):
        if tag in sent:
            raise ValueError("repeat dispatch")
        sent.add(tag)
        return ask(tag, "qa", payload)

    def assess(resp):
        if brief_scoped.modern(v):
            return brief_scoped.assess(v, resp, frames)
        issue = resp
        try:
            criteria = brief_qa.rules(v, issue, frames)
        except ValueError:
            return issue, None, [], False
        rows = brief_observations.checks(criteria, frames)
        ok = (any(not r["passed"] for r in rows)
              and any(r["passed"] and c["op"] in ("contains", "before")
                      for c, r in zip(criteria, rows)))
        return issue, criteria, rows, ok

    prompt = brief_scoped.prompt(v, frames) if modern else brief_qa.diagnosis(v, frames)
    resp = dispatch("diagnose", prompt)
    if not modern:
        issue = resp
        criteria = brief_qa.rules(v, issue, frames)
        audit(turns, sent)
        return issue, criteria
    issue, criteria, rows, ok = assess(resp)
    if not ok:
        if any(t in ("replan1", "replan2") for t in turns):
            raise ValueError("invalid after replan")
        body = json.loads(prompt)
        body["rejected_issue_untrusted"] = issue
        body["observed_passed"] = [c["op"] + ":" + ("1" if r["passed"] else "0")
                                   for c, r in zip(criteria or [], rows)]
        body["prompt"] += "\n" + _FEEDBACK
        issue, criteria, rows, ok = assess(dispatch("rediagnose", json.dumps(body)))
        if not ok:
            raise ValueError("second invalid")
    audit(turns, sent)
    return issue, criteria
