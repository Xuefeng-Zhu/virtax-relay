import difflib
import html
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import (
    agents,
    app_build,
    app_loop,
    app_source,
    catalog_source,
    form_patch,
    line_driver,
    pages_oracle,
)
from . import pages_code as code
from . import pages_plan as qa
from .form_loop import check_meta, sha
from .form_patch import _validate_brief, parse_json
from .line_runtime import _zip
from .pages_oracle import checks

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
_PINS = [_HERE / f"pages_{n}.py" for n in ("loop", "plan", "code", "oracle", "broker")] + [
    _ROOT / "scripts" / "pages-browser.cjs"
]


def pins():
    return {
        **app_loop.pins(),
        **{str(p.relative_to(_ROOT)): sha(p.read_text(encoding="utf-8")) for p in _PINS},
    }


def environment():
    return app_loop.environment()


def validate_spec(v):
    if (
        v.get("blueprint") != "github_app"
        or v.get("field_id") != "completedPage"
        or v.get("repair") is not True
    ):
        raise ValueError("spec must be github_app/completedPage with repair=true")
    snap = v["snapshot"]
    if snap.get("adapter") != "next":
        raise ValueError("snapshot.adapter must be next")
    app_source.validate(snap)
    if v.get("source_ref") != catalog_source.digest(snap):
        raise ValueError("source_ref does not match catalog digest")
    _validate_brief(v["brief"])
    validate_decisions(v)


def browser(outdir, titles, steps):
    payload = json.dumps({"dir": str(outdir), "titles": titles, "steps": steps})
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run(
            ["node", str(_ROOT / "scripts" / "pages-browser.cjs")],
            input=payload,
            capture_output=True,
            text=True,
            cwd=tmp,
            timeout=60,
            shell=False,
            env={"PATH": os.environ.get("PATH", ""), "HOME": tmp},
        )
    if proc.returncode != 0:
        raise RuntimeError("pages-browser failed: " + proc.stderr.strip())
    frames = json.loads(proc.stdout)
    if not isinstance(frames, list):
        raise ValueError("browser stdout must be a JSON array")
    return frames


def validate_decisions(v):
    examples = v.get("examples") if isinstance(v, dict) else None
    if not isinstance(examples, list) or len(examples) != 2:
        raise ValueError("examples must be an array of two dicts")
    for ex, name in zip(examples, ("newestFirst", "reopenAll")):
        if not isinstance(ex, dict) or set(ex) != {"input", "expected"}:
            raise ValueError("each example must have exactly keys input and expected")
        if ex["input"] != name:
            raise ValueError("inputs must be newestFirst, reopenAll in order")
        e = ex["expected"]
        if isinstance(e, bool) or not isinstance(e, int) or e not in (0, 1):
            raise ValueError("expected must be plain int 0 or 1")


def validate_judge(verdict):
    if not isinstance(verdict, dict) or set(verdict) != {"pass", "finding"}:
        raise ValueError("verdict must have exactly the keys 'pass' and 'finding'")
    if not isinstance(verdict["pass"], bool) or not isinstance(verdict["finding"], str):
        raise ValueError("'pass' must be a bool and 'finding' a str")
    finding = verdict["finding"]
    if not finding.strip() or not 3 <= len(finding) <= 1600:
        raise ValueError("finding must be a nonblank single line of 3..1600 chars")
    if re.search(r"[\x00-\x1f\x7f<>]|https?://|www\.", finding, re.I):
        raise ValueError("finding must not contain controls, angle brackets, or URLs")
    return verdict


def canonical(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"))


def diff(v, files):
    original = code.files(v, None)
    out = []
    for path in sorted(files):
        new = files[path]
        old = original.get(path)
        added = old is None
        a = [line + "\n" for line in ("" if added else old).replace("\r\n", "\n").splitlines()]
        b = [line + "\n" for line in new.replace("\r\n", "\n").splitlines()]
        body = list(difflib.unified_diff(a, b, "/dev/null" if added else "a/" + path, "b/" + path))
        if not body:
            continue
        out.append("diff --git a/{0} b/{0}\n".format(path))
        if added:
            out.append("new file mode 100644\n")
        out.extend(body)
    return "".join(out)


def summarize(t):
    return {
        "pass": t["passed"],
        "finding": t["verdict"]["finding"],
        "differences": [c for c in t["checks"] if not c["passed"]][:4],
    }


def evaluate(v, probe, steps, frames, proposal, build, verdict):
    validate_judge(verdict)
    if (
        not isinstance(verdict, dict)
        or not isinstance(verdict.get("pass"), bool)
        or not isinstance(verdict.get("finding"), str)
    ):
        raise ValueError("invalid verdict")
    if not isinstance(build, dict) or build.get("source_sha256") != sha(v["snapshot"]["text"]):
        raise ValueError("invalid build source")
    entry = build.get("entry_sha256")
    if not isinstance(entry, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", entry):
        raise ValueError("invalid entry_sha256")
    ms = build.get("build_ms")
    if not isinstance(ms, int) or isinstance(ms, bool) or ms < 0:
        raise ValueError("invalid build_ms")
    files = code.files(v, proposal)
    source = canonical(files)
    if build.get("targets_sha256") != sha(source):
        raise ValueError("source mismatch")
    results = checks(v, probe, steps, frames)
    passed = bool(all(c.get("passed") for c in results)) and verdict["pass"]
    return {
        "source": source,
        "sha256": sha(source),
        "diff": diff(v, files),
        "proposal": proposal,
        "build": build,
        "frames": frames,
        "checks": results,
        "verdict": verdict,
        "passed": passed,
    }


BASELINE_VERDICT = {"pass": False, "finding": "No completed page link on the original home page."}

_AUDIT_KINDS = {
    "plan": ("agent_intent", "agent_result"),
    "code": ("agent_intent", "agent_result"),
    "follow": ("explore_intent", "explore_result"),
    "judge": ("qa_intent", "qa_result"),
}


def _write_files(root, files):
    base = root.resolve()
    for name, text in files.items():
        dest = (root / name).resolve()
        if dest != base and base not in dest.parents:
            raise ValueError(f"refusing to write outside workspace: {name}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")


def guard_baseline(t0):
    checks, frames = t0["checks"], t0["frames"]
    if not isinstance(checks, list) or not checks or not all(isinstance(c, dict) for c in checks):
        raise ValueError("checks must be a nonempty list of dicts")
    if any(c.get("passed") is not True for c in checks[:-1]) or checks[-1].get("passed") is not False:
        raise ValueError("all but last check must pass, last must fail")
    if not isinstance(frames, list) or len(frames) != len(checks):
        raise ValueError("frames must match checks length")
    if any(f.get("issue") for f in frames[:-1]):
        raise ValueError("no issue before last frame")
    last = frames[-1]
    if last.get("op") != "open" or last.get("issue") != "missing link /completed/":
        raise ValueError('last frame must be op "open" with issue "missing link /completed/"')


def bind_sources(root, files, info):
    for path, text in files.items():
        if (root / path).read_bytes() != text.encode("utf-8"):
            raise ValueError(f"source mismatch: {path}")
    return {**info, "targets_sha256": sha(canonical(files))}


def execute(v, reserve, call, audit):
    validate_spec(v)
    sessions = []

    def cli(step, job, prompt):
        intent, result = _AUDIT_KINDS[job]
        audit(intent, {"step": step, "job": job, "prompt": prompt})
        raw, meta = agents.invoke(call, v, "coding" if job == "code" else "qa", prompt)
        audit(result, {"step": step, "job": job, "raw": raw, "meta": meta})
        sessions.append({"step": step, "job": job, "raw": raw, "meta": meta})
        return form_patch.parse_json(raw)

    reserve("A", 1)
    with app_build.workspace(v) as rt:
        root = rt._project_root
        for name, text in code.files(v, None).items():
            if (root / name).read_text(encoding="utf-8") != text:
                raise ValueError(f"base bytes differ: {name}")
        outdir, info0 = rt.render(v["snapshot"]["text"])
        info0 = bind_sources(root, code.files(v, None), info0)
        initial = browser(outdir, [], [])[0]
        probe = cli("QA", "plan", qa.plan_prompt(v, initial))
        qa.validate_plan(probe)
        titles, steps0 = probe["titles"], probe["steps"]
        frames0 = browser(outdir, titles, steps0)
        t0 = evaluate(v, probe, steps0, frames0, None, info0, BASELINE_VERDICT)
        guard_baseline(t0)
        audit("browser_result", {"step": "A1", "frames": frames0, "checks": t0["checks"]})
        audit("qa_intent", {"step": "A1", "source": "controller", "detail": "missing-link check"})
        audit("qa_result", {"step": "A1", "source": "controller", "verdict": BASELINE_VERDICT})
        explored, follow, previous, prior = None, None, None, t0
        b_attempts, steps_full = [], list(steps0)
        for i in (1, 2):
            reserve("B", i)
            step = f"B{i}"
            proposal = cli(step, "code", code.code_prompt(v, previous, summarize(prior)))
            _write_files(root, code.files(v, proposal))
            outdir, info = rt.render(v["snapshot"]["text"])
            info = bind_sources(root, code.files(v, proposal), info)
            if i == 1:
                explored = browser(outdir, titles, steps0)
                follow = cli("B1", "follow", qa.follow_prompt(v, probe, explored))
                qa.validate_follow(v, probe, follow)
                steps_full = steps0 + follow["steps"]
            frames = browser(outdir, titles, steps_full)
            audit("browser_result", {"step": step, "frames": frames})
            verdict = cli(step, "judge", qa.judge_prompt(v, probe, frames))
            attempt = evaluate(v, probe, steps_full, frames, proposal, info, verdict)
            b_attempts.append(attempt)
            if attempt["passed"]:
                break
            previous, prior = proposal, attempt
        return {
            "mode": "local-fork",
            "install": rt.install,
            "proof": app_loop.isolate(t0["source"], b_attempts),
            "branches": [{"name": "A", "attempts": [t0]}, {"name": "B", "attempts": b_attempts}],
            "initial": initial,
            "probe": probe,
            "explored": explored,
            "follow": follow,
            "sessions": sessions,
        }


def pr_body(v, final, rep) -> str:
    def blk(s):
        return "\n".join("    " + html.escape(line) for line in str(s).splitlines()) or "    "

    out = [
        "## Let users reopen completed tasks from a dedicated page",
        "",
        "For local review after separately approved export.",
        "",
        "### Request",
        blk(v["brief"]),
        "",
        "### Repo revision",
        blk(v["snapshot"]["repo"] + " @ " + v["snapshot"]["revision"]),
        "",
        "- Target files sha256 (digest of canonical target files JSON, not a commit):",
        blk(final["sha256"]),
        "",
        "### Scope",
        "- Link from `app/page.tsx` to new `app/completed/page.tsx`, backed by existing `useTodos`.",
        "- Local static Next build, checked in isolated Chrome.",
        "- Limits: no cloud or production testing.",
        "",
        "### QA",
        f"- Checks run: {len(final['checks'])}; plan and findings:",
        blk(final["verdict"]["finding"]),
        "",
        "### Report",
        blk(rep["probe"]),
        blk(rep["follow"]),
    ]
    return "\n".join(out) + "\n"


def bundle(stream_id, v, *, prior_pins=None):
    import base64

    if prior_pins is not None:
        raise ValueError("prior pins are not supported in this workflow")
    rep = v["report"]
    validate_report(v, rep)
    if v.get("stage") != "selected" or not v.get("approved_by"):
        raise ValueError("v stage must be 'selected'")
    final = next(b for b in rep["branches"] if b["name"] == "B")["attempts"][-1]
    if not final["passed"] or v.get("selection") != {"branch": "B", "sha256": final["sha256"]}:
        raise ValueError("selection must match the passing final branch B attempt")

    def png(f):
        d = (
            next((f[k] for k in ("png", "image", "screenshot", "b64", "data") if f.get(k)), b"")
            if isinstance(f, dict)
            else f
        )
        return base64.b64decode(d) if isinstance(d, str) else d or b""

    files = json.loads(final["source"])
    pr = pr_body(v, final, rep)
    items = [
        ("PR.md", pr.encode()),
        ("change.patch", final["diff"].encode()),
        ("LICENSE", str(v["snapshot"]["license"]).encode()),
        ("evidence.json", canonical({"stream_id": stream_id, "spec": v, "pins": pins()}).encode()),
    ]
    items += [("files/" + p, files[p].encode()) for p in sorted(files)]
    for b in rep["branches"]:
        for ai, t in enumerate(b["attempts"], 1):
            for fi, fr in enumerate(t["frames"]):
                d = png(fr)
                if d:
                    items.append((f"evidence/{b['name']}{ai}-{fi}.png", d))
    return _zip(items)


def validate_report(v, report):
    if not (
        set(report)
        == {"mode", "install", "proof", "branches", "initial", "probe", "explored", "follow", "sessions"}
        and report["mode"] == "local-fork"
    ):
        raise ValueError("inconsistent browser evidence")
    install = report["install"]
    if not isinstance(install, dict) or set(install) != {
        "adapter",
        "lock_sha256",
        "installer",
        "install_ms",
        "packages",
    }:
        raise ValueError("install keys")
    adapter = install["adapter"]
    if adapter not in ("next", "react") or adapter != v["snapshot"]["adapter"]:
        raise ValueError("adapter")
    pin = app_source.PINS[adapter]
    root = pin["root"]
    files = pin["files"]
    lock = root + "package-lock.json"
    if lock not in files:
        alt = [k for k in files if k.endswith("package-lock.json")]
        if len(alt) != 1:
            raise ValueError("lockfile")
        lock = alt[0]
    if install["lock_sha256"] != files[lock] or install["installer"] != "npm ci --ignore-scripts":
        raise ValueError("lock/installer")
    if (
        not isinstance(install["lock_sha256"], str)
        or type(install["install_ms"]) is not int
        or type(install["packages"]) is not int
    ):
        raise ValueError("install types")
    if install["install_ms"] < 0:
        raise ValueError(f"install_ms must be >= 0: {install['install_ms']!r}")
    if install["packages"] <= 0:
        raise ValueError(f"packages must be > 0: {install['packages']!r}")

    if not (len(report["sessions"]) == 2 + 2 * len(report["branches"][1]["attempts"])):
        raise ValueError("inconsistent browser evidence")
    validate_spec(v)
    a, b = report["branches"]
    if not (
        (a["name"], b["name"]) == ("A", "B")
        and len(a["attempts"]) == 1
        and not a["attempts"][0]["passed"]
        and len(b["attempts"]) in (1, 2)
        and (len(b["attempts"]) == 1 or not b["attempts"][0]["passed"])
    ):
        raise ValueError("inconsistent browser evidence")
    if not (
        report["explored"]
        and all(c["passed"] for c in pages_oracle.checks(v, report["probe"], [], [report["initial"]]))
    ):
        raise ValueError("inconsistent browser evidence")
    t0 = a["attempts"][0]
    guard_baseline(t0)
    verify_trials(v, report)
    line_driver.validate_proof(
        report["proof"], report["branches"], "local-fork", expected_base=sha(t0["source"])
    )

    return True


def verify_trials(v, report):
    records = iter(report["sessions"])

    def pop(step, job, prompt):
        rec = next(records, None)
        if rec is None or (rec["step"], rec["job"]) != (step, job):
            raise ValueError(f"expected session {step}/{job}")
        check_meta(rec["meta"], prompt, rec["raw"], v=v, role="coding" if job == "code" else "qa")
        return parse_json(rec["raw"])

    probe = pop("QA", "plan", qa.plan_prompt(v, report["initial"]))
    qa.validate_plan(probe)
    if canonical(probe) != canonical(report["probe"]):
        raise ValueError("probe mismatch")
    original = report["branches"][0]["attempts"][0]
    t0 = evaluate(
        v, probe, probe["steps"], original["frames"], None, original["build"], BASELINE_VERDICT
    )
    checks(v, probe, probe["steps"], report["explored"])
    if canonical([t0]) != canonical(report["branches"][0]["attempts"]):
        raise ValueError("branch A mismatch")
    attempts, previous, feedback = [], None, summarize(t0)
    for step in ("B1", "B2"):
        if step == "B2":
            if attempts[-1]["passed"]:
                break
            previous, feedback = attempts[-1]["proposal"], summarize(attempts[-1])
        proposal = pop(step, "code", code.code_prompt(v, previous, feedback))
        if step == "B1":
            follow = pop("B1", "follow", qa.follow_prompt(v, probe, report["explored"]))
            qa.validate_follow(v, probe, follow)
            if canonical(follow) != canonical(report["follow"]):
                raise ValueError("follow mismatch")
        saved = report["branches"][1]["attempts"][len(attempts)]
        build = saved["build"]
        frames = saved["frames"]
        verdict = pop(step, "judge", qa.judge_prompt(v, probe, frames))
        attempts.append(
            evaluate(v, probe, probe["steps"] + follow["steps"], frames, proposal, build, verdict)
        )
    if canonical(attempts) != canonical(report["branches"][1]["attempts"]):
        raise ValueError("branch B mismatch")
    if next(records, None) is not None:
        raise ValueError("extra sessions")
