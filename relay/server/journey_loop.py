import base64
import difflib
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import agents, form_loop, line_driver
from . import journey_policy as policy
from . import journey_source as src

validate_spec = policy.validate_spec


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _script_path():
    return Path(__file__).resolve().parent.parent / "scripts" / "journey-browser.cjs"


def browser(v, source, cases):
    field = next((f for f in src.parse(source) if f.get("id") == v["field_id"]), None)
    if field is None:
        raise ValueError("field not found in source")
    script = _script_path()
    if not script.is_file():
        raise ValueError("browser script missing")
    with tempfile.TemporaryDirectory() as tmp:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": tmp}
        try:
            proc = subprocess.run(
                ["node", str(script)],
                input=json.dumps({"field": field, "cases": cases}) + "\n",
                capture_output=True,
                text=True,
                timeout=26,
                cwd=tmp,
                env=env,
            )
        except Exception:
            raise ValueError("browser exec failed")
        if proc.returncode != 0:
            raise ValueError("browser exited nonzero")
        try:
            out = json.loads(proc.stdout)
        except Exception:
            raise ValueError("browser invalid json")
        if (
            not isinstance(out, dict)
            or not isinstance(out.get("control"), dict)
            or not isinstance(out.get("rows"), list)
        ):
            raise ValueError("browser bad shape")
        return {"control": out["control"], "rows": out["rows"]}


def preview(v):
    out = browser(v, v["snapshot"]["text"], [{"input": "", "action": "clear"}])
    return out["control"]


_NO_NEWLINE_MARKER = "\\ No newline at end of file\n"


def _split_lf(text):
    """Split on LF only, keeping each line's own terminator.

    CR, CRLF, form feed and Unicode line separators stay inside the
    line content; only a trailing LF marks a terminated line.
    """
    parts = text.split("\n")
    if parts[-1] == "":
        parts.pop()
        return [part + "\n" for part in parts]
    return [part + "\n" for part in parts[:-1]] + parts[-1:]


def _git_diff(a_text, b_text, path):
    """Git-style unified diff of a_text vs b_text for the given path.

    Files are labeled a/path and b/path, lines are split on LF only,
    CRLF is preserved, and any line without a terminating LF (on
    addition, removal or context) is followed by the
    "\\ No newline at end of file" marker. Returns "" on no change.
    """
    if a_text == b_text:
        return ""
    diff = list(
        difflib.unified_diff(
            _split_lf(a_text),
            _split_lf(b_text),
            "a/" + path,
            "b/" + path,
            lineterm="",
        )
    )
    if not diff:
        return ""
    out = [diff[0] + "\n", diff[1] + "\n"]
    for line in diff[2:]:
        if line.startswith("@@ "):
            out.append(line + "\n")
        elif line.endswith("\n"):
            out.append(line)
        else:
            out.append(line + "\n")
            out.append(_NO_NEWLINE_MARKER)
    return "".join(out)


def _verify_rows(cases, rows, offline):
    if not isinstance(rows, list) or len(rows) != len(cases):
        raise ValueError("row count mismatch")
    verified = []
    for case, row in zip(cases, rows):
        if not isinstance(row, dict):
            raise ValueError("row not dict")
        if row.get("input") != case["input"] or row.get("action") != case["action"]:
            raise ValueError("row case mismatch")
        value, valid = row.get("value"), row.get("valid")
        submitted, issue, shot = row.get("submitted"), row.get("issue"), row.get("shot")
        if not isinstance(value, str) or not isinstance(valid, bool):
            raise ValueError("bad value/valid types")
        if submitted is not None and not isinstance(submitted, str):
            raise ValueError("bad submitted type")
        if not isinstance(issue, str) or not isinstance(shot, str):
            raise ValueError("bad issue/shot types")
        try:
            png = base64.b64decode(shot, validate=True)
        except Exception:
            raise ValueError("bad shot base64")
        import zlib

        if len(png) > 131072:
            raise ValueError("PNG exceeds 131072 bytes")
        if not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("invalid PNG signature")

        offset = 8
        seen_ihdr = False
        seen_iend = False
        while offset < len(png):
            if seen_iend:
                raise ValueError("data follows IEND")
            if len(png) - offset < 12:
                raise ValueError("truncated PNG chunk")
            length = int.from_bytes(png[offset : offset + 4], "big")
            if length > len(png) - offset - 12:
                raise ValueError("PNG chunk length out of bounds")
            end = offset + length + 12
            kind = png[offset + 4 : offset + 8]
            stored_crc = int.from_bytes(png[end - 4 : end], "big")
            actual_crc = zlib.crc32(png[offset + 4 : end - 4]) & 0xFFFFFFFF
            if actual_crc != stored_crc:
                raise ValueError("PNG chunk CRC mismatch")
            if offset == 8:
                if kind != b"IHDR" or length != 13:
                    raise ValueError("missing IHDR")
                seen_ihdr = True
            if kind == b"IEND":
                if length != 0:
                    raise ValueError("invalid IEND")
                seen_iend = True
            offset = end
        if not seen_ihdr or not seen_iend:
            raise ValueError("PNG missing IHDR or IEND")
        h = hashlib.sha256(png).hexdigest()
        if offline and row.get("hash") != h:
            raise ValueError("hash mismatch")
        if valid:
            if submitted != value or issue != "":
                raise ValueError("valid row inconsistent")
        else:
            if submitted is not None or not issue:
                raise ValueError("invalid row inconsistent")
        verified.append(
            {
                "input": case["input"],
                "action": case["action"],
                "value": value,
                "valid": valid,
                "submitted": submitted,
                "issue": issue,
                "shot": shot,
                "hash": h,
            }
        )
    return verified


def make(v, proposal, probes, rows=None):
    cases = []
    for ex in v["examples"]:
        cases.append({"input": ex["input"], "action": "clear" if ex["input"] == "" else "type"})
    for p in probes or []:
        cases.append({"input": p["input"], "action": p["action"]})
    original = v["snapshot"]["text"]
    source = original if proposal is None else policy.patch(v, proposal)
    path = v["snapshot"]["path"]
    diff = _git_diff(original, source, path)
    offline = rows is not None
    if offline:
        verified = _verify_rows(cases, rows, offline=True)
    else:
        out = browser(v, source, cases)
        verified = _verify_rows(cases, out["rows"], offline=False)
    checks = []
    for case, row in zip(cases, verified):
        expected = bool(policy.expected(v, case["input"]))
        actual = row["valid"] and row["value"] == case["input"] and row["submitted"] == case["input"]
        checks.append(
            {
                "input": case["input"],
                "action": case["action"],
                "expected": expected,
                "actual": actual,
                "passed": expected == actual,
            }
        )
    return {
        "proposal": proposal,
        "source": source,
        "sha256": sha(source),
        "diff": diff,
        "rows": verified,
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }


def pins():
    here = Path(__file__).resolve().parent
    targets = {
        "journey_source.py": here / "journey_source.py",
        "journey_policy.py": here / "journey_policy.py",
        "journey_loop.py": here / "journey_loop.py",
        "journey_broker.py": here / "journey_broker.py",
        "journey-browser.cjs": _script_path(),
    }
    return {name: sha(p.read_text(encoding="utf-8")) for name, p in targets.items()}


def environment():
    try:
        base = form_loop.environment()
    except Exception as e:
        return {"ready": False, "reason": f"form_loop: {e}"}
    if not _script_path().is_file():
        return {"ready": False, "reason": "journey-browser.cjs missing"}
    ready = bool(base.get("ready")) if isinstance(base, dict) else False
    reason = str(base.get("reason", "")) if isinstance(base, dict) else ""
    if not ready:
        return {"ready": False, "reason": reason or "form_loop not ready"}
    return {"ready": True, "reason": reason or "ok"}


def _probe(p, probes, v):
    """Validate one probe dict; return normalized {input, action} or raise ValueError."""
    if not isinstance(p, dict) or set(p) != {"input", "action"}:
        raise ValueError("probe must have exactly input and action")
    for ex in v["examples"]:
        fixed = "type" if ex.get("input") else "clear"
        if p.get("input") == ex.get("input") and p.get("action") == fixed:
            raise ValueError(f"probe duplicates fixed example action {fixed!r}")
    value, action = p["input"], p["action"]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("probe input must be nonblank text")
    if action not in ("type", "replace", "paste"):
        raise ValueError("bad probe action")
    j = v["journey"]
    if re.fullmatch(r"[A-Za-z ]{1,54}", value):
        ok = True
    elif re.fullmatch(r"\d{1,4}", value):
        n = int(value)
        ok = 0 <= n <= 1200
        if ok and j["rule"] in ("min", "max"):
            ok = abs(n - j["limit"]) <= 1 or (j["rule"] == "min" and j["limit"] == 1 and n == 0)
    else:
        ok = False
    if not ok or not isinstance(policy.expected(v, value), bool):
        raise ValueError("probe input out of bounds")
    seen = {(q.get("input"), q.get("action")) for q in (probes or []) if isinstance(q, dict)}
    if (value, action) in seen:
        raise ValueError("probe repeats an existing input+action pair")
    return {"input": value, "action": action}


def _plain(text, what):
    if not isinstance(text, str) or not text.strip() or len(text) > 240 or re.search(r"[<>]", text):
        raise ValueError(what + " must be short plain text without markup")
    return text


def _strict(raw):
    def no_dupes(pairs):
        out = {}
        for k, val in pairs:
            if k in out:
                raise ValueError("duplicate key: " + str(k))
            out[k] = val
        return out

    data = json.loads(raw, object_pairs_hook=no_dupes)
    if not isinstance(data, dict):
        raise ValueError("top-level JSON object required")
    return data


def _probe_rules(v):
    journey = v["journey"]
    rule = journey["rule"]
    limit = journey["limit"]

    if rule not in {"min", "max", "minlength", "maxlength"}:
        raise ValueError(f"Unsupported rule: {rule!r}")
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise TypeError("limit must be an int")

    if rule in {"min", "max"}:
        numbers = [str(number) for number in (limit - 1, limit, limit + 1) if number >= 0]
        input_rule = (
            "Every extra input must be a non-blank string equal to one of: "
            + ", ".join(repr(number) for number in numbers)
            + ". Use decimal notation with no leading zeros, except '0' itself."
        )
    else:
        input_rule = (
            "Every extra input must be a non-blank string matching "
            "[A-Za-z ]{1,54} and containing at least one letter."
        )

    return (
        f"Probe rule {rule!r} with limit {limit}. {input_rule} "
        "Allowed extra actions are type, replace, and paste. Never repeat a "
        "prior (input, action) pair or an example pair; each example with a "
        "non-blank fixed value uses the type action."
    )


def prompt(v, control, job, previous=None, feedback=None, attempt=None, probes=None):
    f = policy.field(v)
    req = {
        "job": job,
        "field": {k: f[k] for k in ("kind", "label", "required", "name", "attrs")},
        "brief": v["brief"],
        "journey": v["journey"],
        "examples": policy.examples(v),
        "control": control,
        "scope": "locked: one real native control, its required flag and one numeric rule only; "
        "preserve unrelated source byte-exactly; no scripts or remote actions",
    }
    if job == "plan":
        req["instruction"] = {
            "task": "Propose one additional QA probe for this control.",
            "output": {
                "probe": {"input": "string", "action": "type|replace|paste"},
                "why": "short plain reason",
            },
            "rules": _probe_rules(v),
        }
        req["probes"] = probes or []
    elif job == "code":
        req["instruction"] = {
            "task": "Return exactly one native rule change in v.journey shape.",
            "output": {"rule": "minlength|maxlength|min|max", "limit": "int", "required": "bool"},
            "rules": "Change only this control's required flag and one numeric rule. "
            "'previous' is the earlier proposal or null; 'feedback' is the written QA verdict "
            "with failure summary, or null. No markup, secrets, or paths.",
        }
        req["previous"] = previous
        req["feedback"] = feedback
    elif job == "review":
        observed = [
            {
                "input": r["input"],
                "action": r["action"],
                "value": r.get("value"),
                "valid": r.get("valid"),
                "submitted": r.get("submitted"),
                "issue": r.get("issue"),
                "expected": policy.expected(v, r["input"]),
                "hash": r.get("hash"),
            }
            for r in (attempt or {}).get("rows", [])
        ]
        req["instruction"] = {
            "task": "Review observed rows against the target business expectation.",
            "output": {
                "failed": "zero-based indices into observed",
                "summary": "short plain text",
                "next": "probe object or null",
            },
            "rules": "A typed value is accepted iff natively valid, unchanged, and submitted equals "
            "input; truncation counts as blocking. List every failing index. 'next' is one extra "
            "scenario for the next attempt: required on failure while repair is allowed, else null; "
            "it must be a new (input, action) pair and cannot delete prior cases. Summary: short "
            "plain text, no markup. " + _probe_rules(v),
        }
        req["observed"] = observed
        history = probes or []
        req["history"] = history
        req["can_follow"] = len(history) == 1 or (len(history) == 2 and bool(v.get("repair")))
        req["next_rule"] = "next is null if there is no failure or no permitted follow-up"
    else:
        raise ValueError("unknown job: " + str(job))
    return canonical(req)


def decode(raw, job, v, probes, attempt=None, need_next=False):
    data = _strict(raw)
    if job == "plan":
        if set(data) != {"probe", "why"}:
            raise ValueError("plan fields")
        return {"probe": _probe(data["probe"], probes, v), "why": _plain(data["why"], "why")}
    if job == "code":
        if set(data) != {"rule", "limit", "required"}:
            raise ValueError("code fields")
        rule, limit, required = data["rule"], data["limit"], data["required"]
        if rule not in ("minlength", "maxlength", "min", "max"):
            raise ValueError("bad rule")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 0 <= limit <= 10**6:
            raise ValueError("bad limit")
        if not isinstance(required, bool):
            raise ValueError("bad required")
        return {"rule": rule, "limit": limit, "required": required}
    if job == "review":
        if set(data) != {"failed", "summary", "next"}:
            raise ValueError("review fields")
        failed = data["failed"]
        if not isinstance(failed, list) or any(
            not isinstance(i, int) or isinstance(i, bool) for i in failed
        ):
            raise ValueError("failed must be a list of ints")
        if len(set(failed)) != len(failed) or any(i < 0 for i in failed):
            raise ValueError("bogus failed indices")
        if attempt is not None:
            checks = attempt["checks"]
            if any(i >= len(checks) for i in failed):
                raise ValueError("failed index out of range")
            actual = {i for i, c in enumerate(checks) if not c["passed"]}
            if set(failed) != actual:
                raise ValueError("failed indices mismatch attempt checks")
        summary = _plain(data["summary"], "summary")
        nxt = data["next"]
        if need_next:
            if nxt is None:
                raise ValueError("next probe required on failure before final")
            nxt = _probe(nxt, probes, v)
        elif nxt is not None:
            raise ValueError("no next allowed on pass or final")
        return {"failed": failed, "summary": summary, "next": nxt}
    raise ValueError("unknown job: " + str(job))


def invoke(call, v, role, message):
    raw, meta = agents.invoke(call, v, role, message)
    return {"raw": raw, "meta": meta}


def verify(record, v, role, message):
    raw, meta = record["raw"], record["meta"]
    if not agents.meta_ok(meta, v, role):
        raise ValueError("agent meta not ok")
    if meta.get("prompt_sha256") != sha(message):
        raise ValueError("prompt hash mismatch")
    if meta.get("response_sha256") != sha(raw.strip()):
        raise ValueError("response hash mismatch")
    return True


def execute(v, reserve, call, audit):
    validate_spec(v)
    reserve("A", 1)
    control = preview(v)
    audit("agent_intent", {"step": "QA"})
    plan = invoke(call, v, "qa", prompt(v, control, "plan"))
    probes = [decode(plan["raw"], "plan", v, [])["probe"]]
    audit("agent_result", {"step": "QA", "meta": plan["meta"]})
    sessions, b = [], []
    a = make(v, None, probes)
    if a["passed"]:
        raise ValueError
    verdict = _review(v, control, a, "A1", None, probes, sessions, call, audit)
    previous = None
    for i in (1, 2):
        probes.append(verdict["next"])
        reserve("B", i)
        step = "B" + str(i)
        coding, proposal = _code(v, control, step, previous, verdict, probes, call, audit)
        previous = proposal
        t = make(v, proposal, probes)
        b.append(t)
        verdict = _review(v, control, t, step, coding, probes, sessions, call, audit)
        if t["passed"] or not v["repair"]:
            break
    return dict(
        mode="local-fork",
        proof=_proof(a, b),
        branches=[dict(name="A", attempts=[a]), dict(name="B", attempts=b)],
        control=control,
        plan=plan,
        sessions=sessions,
    )


def _code(v, control, step, previous, verdict, probes, call, audit):
    audit("agent_intent", {"step": step, "feedback": verdict})
    coding = invoke(call, v, "coding", prompt(v, control, "code", previous=previous, feedback=verdict))
    proposal = decode(coding["raw"], "code", v, probes)
    audit("agent_result", {"step": step, "meta": coding["meta"]})
    return coding, proposal


def _review(v, control, t, step, coding, probes, sessions, call, audit):
    audit("browser_result", {"step": step, "hash": sha(canonical(t))})
    audit("qa_intent", {"step": step})
    qa = invoke(call, v, "qa", prompt(v, control, "review", attempt=t, probes=probes))
    follow = not t["passed"] and (step == "A1" or step == "B1" and v["repair"])
    verdict = decode(qa["raw"], "review", v, probes, attempt=t, need_next=follow)
    audit("qa_result", {"step": step, "verdict": verdict, "meta": qa["meta"]})
    sessions.append(dict(step=step, coding=coding, qa=qa))
    return verdict


def validate_report(v, report):
    validate_spec(v)
    if not isinstance(report, dict) or set(report) != {
        "mode",
        "proof",
        "branches",
        "control",
        "plan",
        "sessions",
    }:
        raise ValueError("report keys")
    if report["mode"] != "local-fork":
        raise ValueError("mode")
    branches = report["branches"]
    if not isinstance(branches, list) or len(branches) != 2:
        raise ValueError("branches")
    a_br, b_br = branches
    for br, name in ((a_br, "A"), (b_br, "B")):
        if not isinstance(br, dict) or set(br) != {"name", "attempts"} or br["name"] != name:
            raise ValueError("branch " + name)
    a_att, b_att = a_br["attempts"], b_br["attempts"]
    if (
        not isinstance(a_att, list)
        or len(a_att) != 1
        or not isinstance(b_att, list)
        or len(b_att) not in (1, 2)
    ):
        raise ValueError("attempt counts")
    for att in a_att + b_att:
        if not isinstance(att, dict) or set(att) != {
            "proposal",
            "source",
            "sha256",
            "diff",
            "rows",
            "checks",
            "passed",
        }:
            raise ValueError(
                f"bad attempt shape: {sorted(att) if isinstance(att, dict) else type(att).__name__}"
            )
    a, b1 = a_att[0], b_att[0]
    repair = bool(v["repair"])
    if a["passed"]:
        raise ValueError("baseline must fail")
    need_b2 = repair and not b1["passed"]
    if (len(b_att) == 2) != need_b2:
        raise ValueError("B2 rule")
    control, sessions = report["control"], report["sessions"]
    steps = ["A1", "B1"] + (["B2"] if need_b2 else [])
    if not isinstance(sessions, list) or len(sessions) != len(steps):
        raise ValueError("sessions")
    for s, step in zip(sessions, steps):
        if not isinstance(s, dict) or set(s) != {"step", "coding", "qa"} or s["step"] != step:
            raise ValueError("session " + step)
    plan = report["plan"]
    if not isinstance(plan, dict):
        raise ValueError("plan record")
    verify(plan, v, "qa", prompt(v, control, "plan"))
    out = decode(plan["raw"], "plan", v, [])
    if not isinstance(out, dict) or set(out) != {"probe", "why"}:
        raise ValueError("plan output")
    probes = [out["probe"]]
    attempts = {"A1": a, "B1": b1, **({"B2": b_att[1]} if need_b2 else {})}
    prev_proposal = prev_verdict = None
    for s in sessions:
        step, attempt = s["step"], attempts[s["step"]]
        if step == "A1":
            if s["coding"] is not None:
                raise ValueError("A1 coding must be None")
            proposal = None
        else:
            coding = s["coding"]
            if not isinstance(coding, dict):
                raise ValueError("coding record " + step)
            verify(
                coding,
                v,
                "coding",
                prompt(v, control, "code", previous=prev_proposal, feedback=prev_verdict),
            )
            proposal = decode(coding["raw"], "code", v, probes)
        if canonical(make(v, proposal, probes, rows=attempt["rows"])) != canonical(attempt):
            raise ValueError("attempt replay " + step)
        qa = s["qa"]
        if not isinstance(qa, dict):
            raise ValueError("qa record " + step)
        verify(qa, v, "qa", prompt(v, control, "review", attempt=attempt, probes=probes))
        need_next = not attempt["passed"] and (step == "A1" or (step == "B1" and repair))
        verdict = decode(qa["raw"], "review", v, probes, attempt=attempt, need_next=need_next)
        if not isinstance(verdict, dict) or set(verdict) != {"failed", "summary", "next"}:
            raise ValueError("verdict " + step)
        if need_next:
            probes.append(verdict["next"])
        prev_proposal, prev_verdict = proposal, verdict
    if v.get("stage") in ("tested", "selected", "blocked"):
        expected = {}
        for step, att in attempts.items():
            expected.setdefault(step, []).append(sha(canonical(att)))
        seen = {}
        for ev in v.get("events", []):
            if ev.get("kind") != "browser_result":
                continue
            step = ev.get("step")
            if step not in expected:
                raise ValueError(f"extra event for unknown step {step!r}")
            seen.setdefault(step, []).append(ev.get("hash"))
        for step, hashes in expected.items():
            got = seen.get(step, [])
            if not got:
                raise ValueError(f"missing event for step {step!r}")
            if len(got) != len(hashes):
                raise ValueError(f"duplicate or extra events for step {step!r}")
            if sorted(got) != sorted(hashes):
                raise ValueError(f"wrong hash for step {step!r}")
        if set(seen) != set(expected):
            raise ValueError("extra events for steps not in attempts")
    line_driver.validate_proof(
        report["proof"], report["branches"], "local-fork", expected_base=sha(v["snapshot"]["text"])
    )


def _proof(a, b_attempts):
    base = a["source"]
    guest = {"A1": base, "B1": b_attempts[0]["source"]}
    if len(b_attempts) > 1:
        guest["B2"] = b_attempts[1]["source"]
    drv = line_driver.LocalDriver()
    try:
        drv.prepare(line_driver.guest_text(base, guest))
        drv.apply({"A": (1, base), "B": (1, b_attempts[0]["source"])})
        if len(b_attempts) > 1:
            drv.apply({"B": (2, b_attempts[1]["source"])})
        return drv.finish()
    finally:
        drv.close()


def bundle(stream_id, v):
    import base64
    import json

    from .line_runtime import _zip

    if v["stage"] != "selected":
        raise ValueError("spec is not selected")
    if not v.get("approved_by"):
        raise ValueError("spec lacks approval")
    report = v["report"]
    validate_report(v, report)
    by_name = {b["name"]: b for b in report["branches"]}
    branches = [
        ("A", by_name["A"]["attempts"]),
        ("B", by_name["B"]["attempts"]),
    ]
    final = by_name["B"]["attempts"][-1]
    if v["selection"] != {"branch": "B", "sha256": final["sha256"]}:
        raise ValueError("selection does not match final B attempt")
    final_checks = final["checks"]
    passed = sum(1 for c in final_checks if c["passed"] is True)
    if passed != len(final_checks):
        raise ValueError("final attempt did not pass all checks")

    snap = v["snapshot"]
    plain = form_loop._plain
    pr_lines = [
        "# Pull request: {} {}".format(plain(snap["repo"]), plain(snap["path"])),
        "",
        "Revision: {}".format(plain(str(snap["revision"]))),
        "",
        "Brief: {}".format(plain(v["brief"])),
        "",
        "Journey answer: {}".format(plain(v["journey"])),
        "",
        "Final result: {}/{} checks passed, sha256 {}".format(
            passed, len(final_checks), final["sha256"]
        ),
        "",
        "Attempt history:",
    ]
    for name, attempts in branches:
        for i, attempt in enumerate(attempts, 1):
            a_passed = sum(1 for c in attempt["checks"] if c["passed"] is True)
            pr_lines.append(
                "- {}{}: {}/{} checks passed, sha256 {}".format(
                    name, i, a_passed, len(attempt["checks"]), attempt["sha256"]
                )
            )
    pr_lines += [
        "",
        "Limitations: one field projection in isolated Chrome, no scripts, no actual submit.",
        "",
    ]
    entries = [
        ("PR.md", "\n".join(pr_lines).encode()),
        ("change.patch", final["diff"].encode()),
        ("LICENSE", snap["license"].encode()),
    ]
    evidence_names = []
    for name, attempts in branches:
        for i, attempt in enumerate(attempts, 1):
            for j, row in enumerate(attempt["rows"], 1):
                fname = "evidence/{}{}-{}.png".format(name, i, j)
                entries.append((fname, base64.b64decode(row["shot"])))
                evidence_names.append(fname)
    evidence = {
        "stream_id": stream_id,
        "spec": v,
        "pins": pins(),
        "evidence": sorted(evidence_names),
    }
    entries.append(
        (
            "evidence.json",
            json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode(),
        )
    )
    return _zip(entries)
