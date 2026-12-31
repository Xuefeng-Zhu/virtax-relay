import tempfile
from pathlib import Path

from . import agents, app_loop, flow_browser, flow_build, flow_checks, flow_patch, flow_plan, shop_seal
from .flow_policy import validate_spec
from .flow_replay import remap
from .flow_verify import compare
from .form_loop import check_meta, sha
from .form_patch import parse_json


def execute(v, reserve, call, audit):
    validate_spec(v)
    s, brief = v["snapshot"], v["brief"]
    turns = {}
    reserve("A", 1)
    step = "A1"

    def phase(tag):
        audit("flow_phase", {"step": step, "tag": tag})

    def ask(tag, role, prompt):
        audit("flow_intent", {"step": step, "tag": tag, "role": role, "sha256": sha(prompt)})
        raw, meta = agents.invoke(call, v, role, prompt)
        check_meta(meta, prompt, raw, v=v, role=role)
        if meta["cost_usd"] != 0:
            raise ValueError("cost_usd must be 0")
        audit("flow_result", {"step": step, "tag": tag, "role": role, "meta": meta, "answer": raw})
        turns[tag] = {"role": role, "prompt": prompt, "raw": raw, "meta": meta}
        answer = parse_json(raw)
        if not isinstance(answer, dict):
            raise ValueError("ambiguous model outcome: expected a dict")
        return answer

    with tempfile.TemporaryDirectory() as td:
        temp = Path(td)
        root = temp / "root"
        phase("baseline")
        build0 = flow_build.build(s, root)
        phase("explore")
        with flow_browser.Browser(root / "out", temp / "shots-a") as b:
            for round_no, tag in ((1, "explore1"), (2, "explore2")):
                answer = ask(tag, "qa", flow_plan.prompt(brief, b.frames, round_no))
                for action in flow_plan.actions(answer):
                    b.step(action)
            before = b.frames
        phase("diagnose")
        issue = ask("diagnose", "qa", flow_plan.diagnosis(brief, before))
        criteria = flow_checks.rules(issue, before)
        orig = flow_checks.checks(criteria, before)
        if not any(
            r.get("passed") and c["op"] in ("contains", "before")
            for r, c in zip(orig, criteria, strict=True)
        ):
            raise ValueError("checks require at least one passed positive op")
        if not any(not r.get("passed") for r in orig):
            raise ValueError("checks require at least one failed row")
        reserve("B", 1)
        step = "B1"
        phase("repair")
        answer = ask("code", "coding", flow_patch.prompt(s, brief, issue))
        phase("guard")
        try:
            path, text = flow_patch.apply(s, answer)
        except flow_patch.RejectedEdit as exc:
            previous = {"proposal": answer, "reason": str(exc)[:180]}
            answer = ask("correct", "coding", flow_patch.prompt(s, brief, issue, previous))
            phase("recheck")
            path, text = flow_patch.apply(s, answer)
        phase("rebuild")
        with tempfile.TemporaryDirectory() as td2:
            root2 = Path(td2) / "root"
            build1 = flow_build.build(s, root2, path, text)
            phase("retest")
            with flow_browser.Browser(root2 / "out", Path(td2) / "shots-b") as b2:
                for n, frame in enumerate(before[1:]):
                    b2.step(remap(frame["action"], before[n], b2.frames[-1]))
                after = b2.frames
        verdict = flow_checks.verdict(
            ask("judge", "qa", flow_plan.review(brief, after, criteria)), after
        )
        branches = compare(s, path, text, before, after, criteria, verdict)
        proof = app_loop.isolate(s["files"][path], branches[1]["attempts"])
        report = dict(
            mode="local-fork",
            branches=branches,
            proof=proof,
            before=before,
            after=after,
            turns=turns,
            issue=issue,
            verdict=verdict,
            path=path,
            builds=[build0, build1],
        )
        audit("flow_phase", {"tag": "verify", "step": step, "report_sha256": shop_seal.seal(report)})
        return report
