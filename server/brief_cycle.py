"""Local-fork brief cycle: baseline, explore, diagnose, repair loop, verify."""

import tempfile
from pathlib import Path

from . import (
    agents,
    app_loop,
    brief_qa,
    brief_scoped,
    brief_spec,
    flow_browser,
    flow_build,
    flow_checks,
    flow_patch,
    flow_plan,
    shop_seal,
)
from .brief_observations import compare
from .brief_diagnose import qualify
from .flow_replay import remap
from .form_loop import check_meta, sha
from .form_patch import parse_json


def execute(v, reserve, call, audit):
    brief_spec.validate_spec(v)
    s = v["snapshot"]
    brief = brief_spec.objective(v)
    turns = {}

    reserve("A", 1)
    step = "A1"

    def phase(tag):
        audit("flow_phase", {"step": step, "tag": tag})

    def ask(tag, role, prompt):
        if tag in turns:
            raise ValueError(f'duplicate tag: {tag}')
        if len(turns) >= 9:
            raise ValueError('maximum of 9 turns reached')
        if tag == 'correct2' and ('judge2' in turns or len(turns) >= 8):
            raise ValueError('final slot reserved for judge2')
        audit("flow_intent", {"step": step, "tag": tag, "role": role, "sha256": sha(prompt)})
        raw, meta = agents.invoke(call, v, role, prompt)
        check_meta(meta, prompt, raw, v=v, role=role)
        if meta.get("cost_usd"):
            raise ValueError(f"{tag}: nonzero cost_usd {meta['cost_usd']!r}")
        audit("flow_result", {"step": step, "tag": tag, "role": role, "meta": meta, "answer": raw})
        turns[tag] = {"role": role, "prompt": prompt, "raw": raw, "meta": meta}
        answer = parse_json(raw)
        if not isinstance(answer, dict):
            raise ValueError(f"{tag}: expected a JSON object answer")
        return answer

    # each build runs in a fresh temporary directory
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "app"
        shots = Path(td) / "shots"
        phase("baseline")
        build0 = flow_build.build(s, root)
        phase("explore")
        with flow_browser.Browser(root / "out", shots) as b:
            from . import brief_explore
            brief_explore.run(brief, b.frames, ask, b.step)
            before = b.frames
        phase("diagnose")
        issue, criteria = qualify(v, before, ask, turns, True)

    previous = None
    prior = None
    first_path = first_text = None
    path = text = build = after = verdict = branches = None

    for n in (1, 2):
        reserve("B", n)
        step = "B" + str(n)
        suffix = "" if n == 1 else "2"

        phase("repair" + suffix)
        answer = ask("code" + suffix, "coding", flow_patch.prompt(s, brief, issue, previous))

        phase("guard" + suffix)
        try:
            path, text = flow_patch.apply(s, answer)
        except flow_patch.RejectedEdit as exc:
            # only a rejected edit is corrected; unknown outcomes propagate
            answer = ask(
                "correct" + suffix,
                "coding",
                flow_patch.prompt(s, brief, issue, {"proposal": answer, "reason": str(exc)[:180]}),
            )
            phase("recheck" + suffix)
            path, text = flow_patch.apply(s, answer)

        if n == 1:
            first_path, first_text = path, text
        elif path != first_path or text == first_text:
            raise ValueError("B2 must reuse the same path with different text")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "app"
            shots = Path(td) / "shots"
            phase("rebuild" + suffix)
            build = flow_build.build(s, root, path, text)
            phase("retest" + suffix)
            with flow_browser.Browser(root / "out", shots) as b:
                for i, frame in enumerate(before[1:]):
                    b.step(remap(frame["action"], before[i], b.frames[-1]))
                after = b.frames

        verdict = brief_qa.verdict(
            v,
            ask("judge" + suffix, "qa", brief_scoped.prompt(v, after, issue["criteria"])),
            after,
            issue["criteria"],
        )
        compare_fn = brief_scoped.compare if brief_scoped.modern(v) else compare
        branches = compare_fn(s, path, text, before, after, criteria, verdict)

        if (
            n == 1
            and not branches[1]["attempts"][0]["passed"]
            and brief_scoped.routing(v, criteria, branches[1]["attempts"][0]["checks"], verdict)
        ):
            prior = {
                "path": path,
                "after": after,
                "verdict": verdict,
                "build": build,
                "attempt": branches[1]["attempts"][0],
            }
            audit(
                "flow_phase",
                {"step": step, "tag": "retry", "prior": prior, "prior_sha256": shop_seal.seal(prior)},
            )
            previous = brief_qa.feedback(answer, prior)
            continue  # retry once; never retry unknown outcomes
        break

    if prior is not None:
        branches[1]["attempts"].insert(0, prior["attempt"])

    proof = app_loop.isolate(s["files"][path], branches[1]["attempts"])
    report = {
        "mode": "local-fork",
        "proof": proof,
        "branches": branches,
        "before": before,
        "after": after,
        "turns": turns,
        "issue": issue,
        "verdict": verdict,
        "path": path,
        "builds": [build0, build],
        "prior": prior or None,
    }
    report["draft"] = brief_spec.draft(v, report)
    audit("flow_phase", {"tag": "verify", "step": step, "report_sha256": shop_seal.seal(report)})
    return report
