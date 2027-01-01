from . import virtax_runner
from . import brief_events, brief_qa, brief_spec, flow_patch, flow_plan, line_driver
from .flow_verify import compare, validate_frames
from .brief_diagnose import qualify
from .brief_qa import review
from .form_loop import check_meta, sha
from .form_patch import parse_json


def validate_report(v, r):
    try:
        _validate(v, r)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(str(exc)) from exc
    return True


def _validate(v, r):
    virtax_runner.verify(v, r)
    brief_spec.validate_spec(v)
    brief_events.reconcile(v, r)
    s = v["snapshot"]
    brief = brief_spec.objective(v)
    before = r["before"]
    turns = r["turns"]

    def turn(tag, role, prompt):
        t = turns.get(tag)
        if not isinstance(t, dict) or set(t) != {"role", "prompt", "raw", "meta"}:
            raise ValueError("bad turn " + tag)
        if t["role"] != role or t["prompt"] != prompt:
            raise ValueError("turn mismatch " + tag)
        raw, meta = t["raw"], t["meta"]
        check_meta(meta, prompt, raw, v=v, role=role)
        answer = parse_json(raw)
        if not isinstance(answer, dict):
            raise ValueError("turn not an object " + tag)
        return answer

    from . import brief_explore
    brief_explore.validate(brief, before, turn, turns)

    from . import brief_observations, brief_scoped
    compare_fn = brief_observations.compare if brief_observations.current(r) else compare
    if brief_scoped.modern(v):
        if not brief_observations.current(r):
            raise ValueError("missing scoped browser protocol")
        compare_fn = brief_scoped.compare
    issue, criteria = qualify(v, before, turn, turns, brief_observations.current(r))
    if issue != r["issue"]:
        raise ValueError("issue mismatch")

    prior = r.get("prior") or None
    import re

    if len(r["builds"]) != 2 or any(
        not re.fullmatch(r"[0-9a-f]{64}", b.get("index_sha256", ""))
        for b in r["builds"] + ([prior["build"]] if prior else [])
    ):
        raise ValueError("invalid build evidence")
    if prior and any(row["status"] == "untested" for row in prior["verdict"]["assessment"]):
        raise ValueError("untested attempt cannot be replayed")
    candidates = ([prior] if prior else []) + [r]
    previous = None
    prev_text = None
    branches = path = None
    for index, candidate in enumerate(candidates):
        suffix = "" if index == 0 else "2"
        is_prior = candidate is prior
        answer = turn("code" + suffix, "coding", flow_patch.prompt(s, brief, issue, previous))
        try:
            path, text = flow_patch.apply(s, answer)
        except flow_patch.RejectedEdit as exc:
            answer = turn(
                "correct" + suffix,
                "coding",
                flow_patch.prompt(s, brief, issue, {"proposal": answer, "reason": str(exc)[:180]}),
            )
            path, text = flow_patch.apply(s, answer)
        else:
            if "correct" + suffix in turns:
                raise ValueError("unexpected correction " + suffix)
        if path != candidate["path"] or path != r["path"]:
            raise ValueError("path mismatch")
        after = candidate["after"]
        validate_frames(before, after)
        verdict = brief_qa.verdict(
            v,
            turn("judge" + suffix, "qa", brief_scoped.prompt(v, after, issue["criteria"]) if brief_observations.current(r) else review(v, after, issue["criteria"])),
            after,
            issue["criteria"],
        )
        if verdict != candidate["verdict"]:
            raise ValueError("verdict mismatch")
        branches = compare_fn(s, path, text, before, after, criteria, verdict)
        digest = sha(text)
        if is_prior:
            if not brief_scoped.routing(v, criteria, branches[1]["attempts"][0]["checks"], verdict):
                raise ValueError("repair not backed by a corroborated browser failure")
            if prior["attempt"] not in branches[1]["attempts"]:
                raise ValueError("prior attempt mismatch")
            if candidate["build"]["source_sha256"] != digest:
                raise ValueError("prior build digest mismatch")
            previous = brief_qa.feedback(answer, prior)
        else:
            if prev_text is not None and text == prev_text:
                raise ValueError("text unchanged")
            if prior is not None:
                attempts = branches[1]["attempts"]
                if attempts[:1] != [prior["attempt"]]:
                    attempts.insert(0, prior["attempt"])
            if r["builds"][1]["source_sha256"] != digest:
                raise ValueError("build digest mismatch")
        prev_text = text

    if r["builds"][0]["source_sha256"] != sha(s["text"]):
        raise ValueError("base build digest mismatch")
    if r["mode"] != "local-fork":
        raise ValueError("mode mismatch")
    if branches != r["branches"]:
        raise ValueError("branches mismatch")
    if (
        line_driver.validate_proof(
            r["proof"], branches, "local-fork", expected_base=sha(s["files"][path])
        )
        is False
    ):
        raise ValueError("bad proof")
    if r["draft"] != brief_spec.draft(v, r):
        raise ValueError("draft mismatch")
