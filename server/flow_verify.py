import base64
import difflib
import hashlib

from . import flow_checks, flow_patch, flow_plan, flow_policy, line_driver, shop_seal
from .flow_replay import remap
from .form_loop import check_meta, sha
from .form_patch import parse_json


def validate_report(v, report):
    flow_policy.validate_spec(v)
    flow_policy.reconcile(v, report)
    required = {
        "mode",
        "branches",
        "proof",
        "before",
        "after",
        "turns",
        "issue",
        "verdict",
        "path",
        "builds",
    }
    if not isinstance(report, dict) or set(report) != required or report["mode"] != "local-fork":
        raise ValueError("bad report keys/mode")
    brief = v["brief"]
    s = v["snapshot"]
    before = report["before"]
    after = report["after"]
    validate_frames(before, after)
    turns = report["turns"]
    base = {"explore1", "explore2", "diagnose", "code", "judge"}
    if not isinstance(turns, dict) or (set(turns) != base and set(turns) != (base | {"correct"})):
        raise ValueError("bad turns")

    def turn(name, role, prompt):
        t = turns[name]
        if (
            not isinstance(t, dict)
            or set(t) != {"role", "prompt", "raw", "meta"}
            or t["role"] != role
            or t["prompt"] != prompt
        ):
            raise ValueError(f"bad turn {name}")
        if check_meta(t["meta"], prompt, t["raw"], v=v, role=role) is not None:
            raise ValueError(f"bad meta {name}")
        ans = parse_json(t["raw"])
        if not isinstance(ans, dict):
            raise ValueError(f"bad answer {name}")
        return ans

    offset = 1
    for name, round_no in (("explore1", 1), ("explore2", 2)):
        ans = turn(name, "qa", flow_plan.prompt(brief, before[:offset], round_no=round_no))
        acts = flow_plan.actions(ans)
        if not isinstance(acts, list) or acts != [
            frame["action"] for frame in before[offset : offset + len(acts)]
        ]:
            raise ValueError(f"bad actions {name}")
        offset += len(acts)
    if offset != len(before):
        raise ValueError("frames not consumed")

    issue = turn("diagnose", "qa", flow_plan.diagnosis(brief, before))
    criteria = flow_checks.rules(issue, before)
    code_answer = turn("code", "coding", flow_patch.prompt(s, brief, issue))
    try:
        path, text = flow_patch.apply(s, code_answer)
    except flow_patch.RejectedEdit as exc:
        if "correct" not in turns:
            raise ValueError("missing correct") from exc
        previous = {"proposal": code_answer, "reason": str(exc)[:180]}
        correct_answer = turn("correct", "coding", flow_patch.prompt(s, brief, issue, previous))
        try:
            path, text = flow_patch.apply(s, correct_answer)
        except flow_patch.RejectedEdit as exc2:
            raise ValueError("correct rejected") from exc2
    else:
        if "correct" in turns:
            raise ValueError("unexpected correct")

    judge_answer = turn("judge", "qa", flow_plan.review(brief, after, criteria))
    verdict = flow_checks.verdict(judge_answer, after)
    branches = compare(s, path, text, before, after, criteria, verdict)
    if (
        report["issue"] != issue
        or report["path"] != path
        or report["verdict"] != verdict
        or report["branches"] != branches
    ):
        raise ValueError("report mismatch")

    builds = report["builds"]
    if not isinstance(builds, (list, tuple)) or len(builds) != 2:
        raise ValueError("bad builds")
    for b, expected in zip(builds, (sha(s["text"]), sha(text))):
        if not isinstance(b, dict) or "index_sha256" not in b or "source_sha256" not in b:
            raise ValueError("bad build")
        idx = b["index_sha256"]
        if (
            not isinstance(idx, str)
            or len(idx) != 64
            or any(c not in "0123456789abcdefABCDEF" for c in idx)
        ):
            raise ValueError("bad index_sha256")
        if b["source_sha256"] != expected:
            raise ValueError("bad source_sha256")

    if (
        line_driver.validate_proof(
            report["proof"], branches, "local-fork", expected_base=sha(s["files"][path])
        )
        is False
    ):
        raise ValueError("bad proof")
    return True


def compare(s, path, b, before, after, choices, result, *, checker=flow_checks.checks):
    a = s["files"][path]
    checks_a = checker(choices, before)
    checks_b = checker(choices, after)
    if not any(
        c["op"] in {"before", "contains"} and row["passed"]
        for c, row in zip(choices, checks_a, strict=True)
    ) or all(r["passed"] for r in checks_a):
        raise ValueError("branch A requires a failing before check")
    passed_b = all(r["passed"] for r in checks_b) and result["pass"] is True
    diff_b = "".join(
        difflib.unified_diff(
            a.splitlines(keepends=True),
            b.splitlines(keepends=True),
            fromfile="a/" + path,
            tofile="b/" + path,
        )
    )
    return [
        {
            "name": "A",
            "attempts": [
                {"source": a, "sha256": sha(a), "checks": checks_a, "passed": False, "diff": ""}
            ],
        },
        {
            "name": "B",
            "attempts": [
                {"source": b, "sha256": sha(b), "checks": checks_b, "passed": passed_b, "diff": diff_b}
            ],
        },
    ]


def validate_frames(before, after):
    if (
        not 3 <= len(before) <= 13
        or len(before) != len(after)
        or after[0]["action"] != before[0]["action"]
        or before[0]["action"] != {"op": "start"}
    ):
        raise ValueError("actions differ")
    for i, frame in enumerate(before[1:]):
        if remap(frame["action"], before[i], after[i]) != after[i + 1]["action"]:
            raise ValueError("Replay target mismatch")
    for frames in (before, after):
        for n, f in enumerate(frames):
            if (
                f["seq"] != n
                or f["errors"] != []
                or not f["path"].startswith("/")
                or f["path"].startswith("//")
                or not f["text"].strip()
            ):
                raise ValueError("invalid observation")
            data = base64.b64decode(f["png"], validate=True)
            if hashlib.sha256(data).hexdigest() != f["sha256"]:
                raise ValueError("image mismatch")
            shop_seal.check_png(data)
