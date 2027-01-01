import difflib
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from functools import partial

from . import agents, line_driver
from . import form_patch as gen
from .order_loop import _meta_ok


def environment():
    reasons = []
    if not hasattr(os, "fork"):
        reasons.append("os.fork is not available on this platform")
    if shutil.which("node") is None:
        reasons.append("node executable was not found on PATH")
    base = os.path.dirname(os.path.abspath(__file__))
    script = os.path.normpath(os.path.join(base, "..", "scripts", "form-browser.cjs"))
    if not os.path.isfile(script):
        reasons.append("missing browser script ../scripts/form-browser.cjs relative to this module")
    playwright = os.path.normpath(os.path.join(base, "..", "web", "node_modules", "playwright"))
    if not os.path.isdir(playwright):
        reasons.append(
            "missing playwright directory ../web/node_modules/playwright relative to this module"
        )
    if reasons:
        return {"ready": False, "reason": "; ".join(reasons)}
    return {"ready": True, "reason": "form runtime environment is ready"}


validate_spec = gen.validate_spec

_OBSERVED_REASONS = ("valid", "missing", "pattern", "type", "other")
_ENV_KEYS = ("HOME", "PATH", "LANG")


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def pins():
    here = os.path.dirname(os.path.abspath(__file__))
    paths = [
        os.path.abspath(__file__),
        os.path.join(here, "form_broker.py"),
        os.path.join(here, "form_source.py"),
        os.path.join(here, "form_patch.py"),
        os.path.normpath(os.path.join(here, "..", "scripts", "form-browser.cjs")),
    ]
    result = {}
    for path in paths:
        with open(path, "rb") as fh:
            result[os.path.basename(path)] = hashlib.sha256(fh.read()).hexdigest()
    return result


def check_meta(meta, prompt, text=None, *, v=None, role="qa"):
    if not isinstance(meta, dict):
        raise ValueError("invalid meta")
    if not _meta_ok(meta, v=v, role=role):
        raise ValueError("invalid meta")
    if meta.get("prompt_sha256") != sha(prompt):
        raise ValueError("prompt digest mismatch")
    response = meta.get("response_sha256")
    if not isinstance(response, str):
        raise ValueError("invalid meta")
    if text is not None and response != sha(text.strip()):
        raise ValueError("response digest mismatch")


def browser(v, source, first):
    here = os.path.dirname(os.path.abspath(__file__))
    script = os.path.normpath(os.path.join(here, "..", "scripts", "form-browser.cjs"))
    payload = {
        "html": source,
        "id": v["field_id"],
        "values": [ex["input"] for ex in v["examples"]],
        "first": first,
    }
    env = {k: os.environ[k] for k in _ENV_KEYS if k in os.environ}
    with tempfile.TemporaryDirectory() as cwd:
        try:
            proc = subprocess.run(
                ["node", script],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                cwd=cwd,
                env=env,
                timeout=35,
            )
        except Exception:
            raise ValueError("browser execution failed") from None
    if proc.returncode != 0:
        raise ValueError("browser execution failed")
    try:
        observed = json.loads(proc.stdout)
    except Exception:
        raise ValueError("browser output invalid") from None
    return observed


def _clean_observed(v, observed):
    n = len(v["examples"])
    if not isinstance(observed, list) or len(observed) != n:
        raise ValueError("observed count mismatch")
    cleaned = []
    for pos, item in enumerate(observed):
        if not isinstance(item, dict) or set(item.keys()) != {"index", "valid", "reason"}:
            raise ValueError("observed shape")
        idx = item["index"]
        valid = item["valid"]
        reason = item["reason"]
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise ValueError("observed index type")
        if idx != pos:
            raise ValueError("observed not sorted or incomplete")
        if not isinstance(valid, bool):
            raise ValueError("observed valid type")
        if not isinstance(reason, str) or reason not in _OBSERVED_REASONS:
            raise ValueError("observed reason")
        if valid != (reason == "valid"):
            raise ValueError("observed validity mismatch")
        cleaned.append({"index": idx, "valid": valid, "reason": reason})
    return cleaned


def _unified_diff(path, old, new):
    if old == new:
        return ""
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile="a/" + path,
            tofile="b/" + path,
        )
    )


def make(v, proposal, meta, observed):
    base = v["snapshot"]["text"]
    path = v["snapshot"]["path"]
    source = base if proposal is None else gen.patch(v, proposal)
    cleaned = _clean_observed(v, observed)
    checks = []
    for i, ex in enumerate(v["examples"]):
        expected_bool = bool(ex["expected"])
        after = cleaned[i]["valid"]
        checks.append(
            {
                "group": "Browser",
                "input": ex["input"],
                "expected": expected_bool,
                "after": after,
                "passed": after == expected_bool,
            }
        )
    return {
        "source": source,
        "sha256": sha(source),
        "diff": _unified_diff(path, base, source),
        "proposal": proposal,
        "meta": meta,
        "observed": cleaned,
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }


def expected(attempt):
    failed_indices = [i for i, c in enumerate(attempt["checks"]) if not c["passed"]]
    return {
        "decision": "pass" if attempt["passed"] else "repair",
        "failed": failed_indices,
    }


def failed(attempt):
    return [c for c in attempt["checks"] if not c["passed"]]


def review(v, step, attempt, call, audit):
    audit("browser_result", {"step": step, "attempt": attempt})
    audit("qa_intent", {"step": step})
    prompt = gen.qa_prompt(v, attempt["observed"])
    text, meta = agents.invoke(call, v, "qa", prompt)
    check_meta(meta, prompt, text, v=v, role="qa")
    answer = gen.parse_json(text)
    if not isinstance(answer, dict) or set(answer.keys()) != {"decision", "failed"}:
        raise ValueError("qa answer shape")
    decision = answer["decision"]
    failed_indices = answer["failed"]
    if decision not in ("pass", "repair"):
        raise ValueError("qa decision")
    if not isinstance(failed_indices, list):
        raise ValueError("qa failed list")
    n = len(v["examples"])
    for x in failed_indices:
        if isinstance(x, bool) or not isinstance(x, int) or x < 0 or x >= n:
            raise ValueError("qa failed index")
    if failed_indices != sorted(failed_indices) or len(set(failed_indices)) != len(failed_indices):
        raise ValueError("qa failed order")
    verdict = {"decision": decision, "failed": failed_indices}
    rev = {"step": step, "meta": meta, "verdict": verdict}
    audit("qa_result", rev)
    if verdict != expected(attempt):
        raise ValueError("qa disagreement")
    return rev


def execute(v, reserve, call, audit):
    validate_spec(v)
    reserve("A", 1)
    audit("agent_intent", {"step": "QA"})
    plan_prompt = gen.qa_plan(v)
    plan_text, qa_meta = agents.invoke(call, v, "qa", plan_prompt)
    check_meta(qa_meta, plan_prompt, plan_text, v=v, role="qa")
    first = gen.parse_plan(plan_text, len(v["examples"]))
    if isinstance(first, bool) or not isinstance(first, int) or first < 0 or first >= len(v["examples"]):
        raise ValueError("plan index")
    audit("agent_result", {"step": "QA", "first": first, "meta": qa_meta})

    base = v["snapshot"]["text"]
    observed = browser(v, base, first)
    attempt_a = make(v, None, None, observed)
    reviews = [review(v, "A1", attempt_a, call, audit)]
    if attempt_a["passed"]:
        raise ValueError("baseline already passing")

    b_attempts = []
    full = {}
    prev = None
    for i in (1, 2):
        reserve("B", i)
        step = "B" + str(i)
        if prev is None:
            feedback = []
            previous = None
        else:
            feedback = failed(prev)
            previous = prev["proposal"]
        audit("agent_intent", {"step": step, "feedback": feedback})
        prompt = gen.coding_prompt(v, previous, feedback)
        text, meta = agents.invoke(call, v, "coding", prompt)
        check_meta(meta, prompt, text, v=v, role="coding")
        proposal = gen.parse_json(text)
        if not isinstance(proposal, dict):
            raise ValueError("proposal shape")
        source = gen.patch(v, proposal)
        audit("agent_result", {"step": step, "meta": meta, "proposal": proposal})
        observed = browser(v, source, first)
        attempt = make(v, proposal, meta, observed)
        reviews.append(review(v, step, attempt, call, audit))
        b_attempts.append(attempt)
        full[step] = source
        if attempt["passed"]:
            break
        prev = attempt

    guest = {"A1": base, "B1": full["B1"]}
    if "B2" in full:
        guest["B2"] = full["B2"]
    drv = line_driver.LocalDriver()
    try:
        drv.prepare(line_driver.guest_text(base, guest))
        drv.apply({"A": (1, base), "B": (1, full["B1"])})
        if "B2" in full:
            drv.apply({"B": (2, full["B2"])})
        proof = drv.finish()
    finally:
        drv.close()

    return {
        "mode": "local-fork",
        "proof": proof,
        "branches": [
            {"name": "A", "attempts": [attempt_a]},
            {"name": "B", "attempts": b_attempts},
        ],
        "first": first,
        "qa_meta": qa_meta,
        "reviews": reviews,
        "reason": "Post-QA source isolation",
    }


def _canon(obj):
    try:
        return json.dumps(obj, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ValueError("non-canonical JSON value: %r" % (exc,))


def _strict(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("rejected: %r" % (exc,))


def _plain(text):
    out = []
    for ch in str(text):
        if ch in "&<>\"'`*_[]#|~:\\":
            out.append("&#%d;" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def validate_report(v, report):
    """PURE fail-closed validation of a local-fork QA report; raises ValueError."""
    _strict(gen.validate_spec, v)
    if type(report) is not dict:
        raise ValueError("report must be an object")
    if set(report) != {"mode", "proof", "branches", "first", "qa_meta", "reviews", "reason"}:
        raise ValueError(
            "report keys must be exactly mode, proof, branches, first, qa_meta, reviews, reason"
        )
    if report["mode"] != "local-fork":
        raise ValueError("report.mode must be 'local-fork'")
    if report["reason"] != "Post-QA source isolation":
        raise ValueError("report.reason must be 'Post-QA source isolation'")
    examples = v["examples"]
    n = len(examples)
    first = report["first"]
    if type(first) is not int or not 0 <= first < n:
        raise ValueError("report.first must be a zero-based example index in range")
    _strict(partial(check_meta, v=v, role="qa"), report["qa_meta"], _strict(gen.qa_plan, v))

    branches = report["branches"]
    if type(branches) is not list or len(branches) != 2:
        raise ValueError("report.branches must list exactly branches A and B")
    for br, name in zip(branches, ("A", "B")):
        if type(br) is not dict or set(br) != {"name", "attempts"}:
            raise ValueError("branch objects must have exactly keys name and attempts")
        if br["name"] != name:
            raise ValueError("branches must be ordered A then B")
        if type(br["attempts"]) is not list:
            raise ValueError("branch attempts must be a list")
    a_attempts = branches[0]["attempts"]
    b_attempts = branches[1]["attempts"]
    if len(a_attempts) != 1:
        raise ValueError("branch A must have exactly one attempt")
    if len(b_attempts) not in (1, 2):
        raise ValueError("branch B must have one or two attempts")
    attempts = [a_attempts[0], b_attempts[0]]
    steps = ["A1", "B1"]
    if len(b_attempts) == 2:
        attempts.append(b_attempts[1])
        steps.append("B2")

    attempt_keys = {"source", "sha256", "diff", "proposal", "meta", "observed", "checks", "passed"}
    reasons = ("valid", "missing", "pattern", "type", "other")
    for att in attempts:
        if type(att) is not dict or set(att) != attempt_keys:
            raise ValueError(
                "attempt keys must be exactly source, sha256, diff, proposal, meta, observed, checks, passed"
            )
        if not all(type(att[k]) is str for k in ("source", "sha256", "diff")):
            raise ValueError("attempt source, sha256 and diff must be strings")
        if type(att["passed"]) is not bool:
            raise ValueError("attempt.passed must be a boolean")
        if type(att["observed"]) is not list or type(att["checks"]) is not list:
            raise ValueError("attempt.observed and attempt.checks must be lists")
        idxs = []
        for ob in att["observed"]:
            if type(ob) is not dict or set(ob) != {"index", "valid", "reason"}:
                raise ValueError("observed entries must have exactly keys index, valid, reason")
            if type(ob["index"]) is not int or not 0 <= ob["index"] < n:
                raise ValueError("observed index out of range")
            if type(ob["valid"]) is not bool:
                raise ValueError("observed valid must be a boolean")
            if ob["reason"] not in reasons:
                raise ValueError("observed reason must be one of valid, missing, pattern, type, other")
            idxs.append(ob["index"])
        if idxs != sorted(idxs):
            raise ValueError("observed must be sorted by index")
        if len(att["checks"]) != n:
            raise ValueError("checks must cover every example")
        for ck, ex in zip(att["checks"], examples):
            if type(ck) is not dict or set(ck) != {"group", "input", "expected", "after", "passed"}:
                raise ValueError(
                    "check entries must have exactly keys group, input, expected, after, passed"
                )
            if ck["group"] != "Browser":
                raise ValueError("check group must be 'Browser'")
            if type(ck["input"]) is not str or ck["input"] != ex["input"]:
                raise ValueError("checks must be in example order")
            if type(ck["expected"]) is not bool or ck["expected"] != bool(ex["expected"]):
                raise ValueError("check expected must mirror the example expectation")
            if type(ck["after"]) is not bool or type(ck["passed"]) is not bool:
                raise ValueError("check after and passed must be booleans")
        rebuilt = _strict(make, v, att["proposal"], att["meta"], att["observed"])
        if _canon(rebuilt) != _canon(att):
            raise ValueError("attempt does not match its deterministic rebuild")

    base = attempts[0]
    if base["proposal"] is not None or base["meta"] is not None:
        raise ValueError("A1 must be the baseline with proposal and meta None")
    if base["source"] != v["snapshot"]["text"] or base["sha256"] != sha(v["snapshot"]["text"]):
        raise ValueError("A1 must use the original snapshot HTML")
    if base["passed"] is not False:
        raise ValueError("A1 baseline must have failed")

    b1 = attempts[1]
    if len(b_attempts) == 2 and b1["passed"]:
        raise ValueError("a second B attempt is only allowed when B1 failed")
    if len(b_attempts) == 1 and not b1["passed"]:
        raise ValueError("a failed B1 requires a second B attempt")
    if type(b1["proposal"]) is not dict or type(b1["meta"]) is not dict:
        raise ValueError("B1 must carry a proposal object and meta")
    _strict(partial(check_meta, v=v, role="coding"), b1["meta"], _strict(gen.coding_prompt, v, None, []))
    if len(b_attempts) == 2:
        b2 = attempts[2]
        if type(b2["proposal"]) is not dict or type(b2["meta"]) is not dict:
            raise ValueError("B2 must carry a proposal object and meta")
        _strict(
            partial(check_meta, v=v, role="coding"),
            b2["meta"],
            _strict(gen.coding_prompt, v, b1["proposal"], _strict(failed, b1)),
        )

    reviews = report["reviews"]
    if type(reviews) is not list or len(reviews) != len(attempts):
        raise ValueError("reviews must contain exactly one review per attempt, in order")
    for step, att, rev in zip(steps, attempts, reviews):
        if type(rev) is not dict or set(rev) != {"step", "meta", "verdict"}:
            raise ValueError("review keys must be exactly step, meta, verdict")
        if rev["step"] != step:
            raise ValueError("review steps must follow attempt order")
        if _canon(rev["verdict"]) != _canon(expected(att)):
            raise ValueError("verdict mismatch")
        check_meta(rev["meta"], gen.qa_prompt(v, att["observed"]), v=v, role="qa")
    line_driver.validate_proof(
        report["proof"], report["branches"], "local-fork", expected_base=sha(v["snapshot"]["text"])
    )


def bundle(stream_id, v, *, prior_pins=None):
    import json

    if v["stage"] != "selected" or not v["approved_by"]:
        raise ValueError("bundle requires stage 'selected' and approved_by")
    validate_report(v, v["report"])
    final = v["report"]["branches"][1]["attempts"][-1]
    if not final["passed"] or v["selection"] != dict(branch="B", sha256=final["sha256"]):
        raise ValueError("selection mismatch with final passing attempt")
    from .line_runtime import _zip

    def _b(x):
        return x if isinstance(x, bytes) else str(x).encode("utf-8")

    snap = v["snapshot"]
    md = [
        "# PR",
        "",
        "- repo: {}".format(snap["repo"]),
        "- branch: {}".format(snap["branch"]),
        "- revision: {}".format(snap["revision"]),
        "- path: {}".format(snap["path"]),
        "",
        "## Request",
        "",
        _plain(str(v["brief"])),
        "",
        "## Field",
        "",
        str(v["field_id"]),
        "",
        "## Cases",
        "",
    ]
    for ex in v["examples"]:
        expected = int(ex["expected"])
        md.append(
            "- input: `{}` -> expected {} ({})".format(
                _plain(str(ex["input"])), expected, "allowed" if expected == 1 else "blocked"
            )
        )
    md += [
        "",
        "## Final",
        "",
        "- sha256: {}".format(final["sha256"]),
        "- state: Chrome native field checks only, no scripts or external submits, no GitHub writes",
        "",
    ]
    # no raw HTML files; patch/json/license/markdown only
    entries = [
        ("change.patch", _b(final["diff"])),
        (
            "evidence.json",
            json.dumps(
                {
                    "stream_id": stream_id,
                    "spec": v,
                    "pins": prior_pins
                    if prior_pins is not None
                    else ({**pins(), "agents.py": agents.runtime_pin()} if "agents" in v else pins()),
                }
            ).encode("utf-8"),
        ),
        ("LICENSE", _b(snap["license"])),
        ("PR.md", "\n".join(md).encode("utf-8")),
    ]
    return _zip(entries)
