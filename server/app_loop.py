"""Public app loop: isolated build, browser probe, QA judge, repair branches."""

import json
import os
import pathlib
import re
import subprocess
import tempfile

from . import agents, app_build, app_source, line_driver
from . import app_policy as gen
from . import app_qa as qa
from .form_loop import _plain, _unified_diff, check_meta, failed, sha
from .form_patch import parse_json

_HERE = pathlib.Path(__file__).resolve().parent
_BROWSER = _HERE.parent / "scripts" / "app-browser.cjs"


def environment():
    import pathlib

    base = app_build.environment()
    if not base.get("ready"):
        return {
            "ready": False,
            "reason": "app_build.environment() not ready: " + str(base.get("reason", "")),
        }

    checks = [
        ("browser", pathlib.Path(_BROWSER)),
        ("playwright", _HERE.parent / "web/node_modules/playwright/package.json"),
        ("chrome", pathlib.Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")),
    ]
    for name, path in checks:
        if not path.exists():
            return {"ready": False, "reason": f"missing {name}: {path}"}

    return {"ready": True, "reason": "ok"}


validate_spec = gen.validate_spec


def pins():
    """SHA-256 of every pinned sibling module and script."""
    out = {}
    for name in (
        "app_build.py",
        "app_source.py",
        "app_broker.py",
        "app_loop.py",
        "app_policy.py",
        "app_qa.py",
        "app_build.sb",
        "app_pins.json",
        "form_broker.py",
        "form_loop.py",
        "order_broker.py",
        "form_patch.py",
        "app_routes.py",
    ):
        out[name] = sha((_HERE / name).read_text(encoding="utf-8"))
    out["../scripts/app-browser.cjs"] = sha(_BROWSER.read_text(encoding="utf-8"))
    return out


def browser(directory, adapter, probe):
    """Run the separate Playwright runner; it never sees expected results."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
    }
    payload = json.dumps({"dir": str(directory), "adapter": adapter, "probe": probe})
    with tempfile.TemporaryDirectory() as cwd:
        proc = subprocess.run(
            ["node", str(_BROWSER)],
            input=payload,
            capture_output=True,
            text=True,
            timeout=60,
            cwd=cwd,
            env=env,
        )
    if proc.returncode != 0:
        raise RuntimeError(f"browser exit {proc.returncode}: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def make(v, probe, proposal, meta, data, build):
    """Validate browser data and build hash, run checks, return attempt."""
    qa.validate_browser(v, probe, data)
    source = gen.patch(v, proposal) if proposal is not None else v["snapshot"]["text"]
    digest = sha(source)
    if build["source_sha256"] != digest:
        raise ValueError("build source_sha256 mismatch")
    checks = qa.checks(v, probe, data["observed"])
    passed = all(c["passed"] for c in checks)
    diff = _unified_diff(v["snapshot"]["path"], v["snapshot"]["text"], source)
    return {
        "source": source,
        "sha256": digest,
        "diff": diff,
        "proposal": proposal,
        "meta": meta,
        "browser": data,
        "build": build,
        "checks": checks,
        "passed": passed,
    }


def execute(v, reserve, call, audit):
    """Sequential synchronous orchestration of baseline and repair branches."""
    validate_spec(v)
    adapter = v["snapshot"]["adapter"]
    reviews = []
    attempts_b = []

    reserve("A", 1)
    with app_build.workspace(v) as runtime:
        install = runtime.install

        audit("agent_intent", {"step": "QA"})
        plan_prompt = qa.plan_prompt(v)
        text, meta = agents.invoke(call, v, "qa", plan_prompt)
        check_meta(meta, plan_prompt, text, v=v, role="qa")
        plan = parse_json(text)
        if type(plan) is not dict or set(plan) != {"probe"}:
            raise ValueError("invalid plan")
        probe = plan["probe"]
        if probe not in ("ship", "stock", "return"):
            raise ValueError(f"invalid probe: {probe!r}")
        qa_meta = meta
        audit("agent_result", {"step": "QA", "probe": probe, "meta": meta})

        dir_a, info_a = runtime.render(v["snapshot"]["text"])
        data_a = browser(dir_a, adapter, probe)
        attempt_a = make(v, probe, None, None, data_a, info_a)
        audit("browser_result", {"step": "A1", "attempt": attempt_a})

        audit("qa_intent", {"step": "A1"})
        jp = qa.qa_prompt(v, probe, data_a["observed"])
        jtext, jmeta = agents.invoke(call, v, "qa", jp)
        check_meta(jmeta, jp, jtext, v=v, role="qa")
        verdict = parse_json(jtext)
        review = {"step": "A1", "meta": jmeta, "verdict": verdict}
        audit("qa_result", review)
        reviews.append(review)
        if verdict != qa.expected(attempt_a):
            raise ValueError("QA judge mismatch on A1")
        if attempt_a["passed"]:
            raise ValueError("baseline must fail")

        prev_attempt = attempt_a
        prev_proposal = None
        for i in (1, 2):
            step = f"B{i}"
            reserve("B", i)
            feedback = [] if i == 1 else failed(prev_attempt)
            audit("agent_intent", {"step": step, "feedback": feedback})
            prompt = gen.coding_prompt(v, prev_proposal, feedback)
            text, meta = agents.invoke(call, v, "coding", prompt)
            check_meta(meta, prompt, text, v=v, role="coding")
            proposal = gen.parse_proposal(text)
            source = gen.patch(v, proposal)
            audit("agent_result", {"step": step, "proposal": proposal, "meta": meta})

            dir_b, info_b = runtime.render(source)
            data = browser(dir_b, adapter, probe)
            attempt = make(v, probe, proposal, meta, data, info_b)
            audit("browser_result", {"step": step, "attempt": attempt})
            attempts_b.append(attempt)

            audit("qa_intent", {"step": step})
            jp = qa.qa_prompt(v, probe, data["observed"])
            jtext, jmeta = agents.invoke(call, v, "qa", jp)
            check_meta(jmeta, jp, jtext, v=v, role="qa")
            verdict = parse_json(jtext)
            review = {"step": step, "meta": jmeta, "verdict": verdict}
            audit("qa_result", review)
            reviews.append(review)
            if verdict != qa.expected(attempt):
                raise ValueError(f"QA judge mismatch on {step}")

            prev_attempt = attempt
            prev_proposal = proposal
            if attempt["passed"]:
                break

    proof = isolate(attempt_a["source"], attempts_b)
    return {
        "mode": "local-fork",
        "proof": proof,
        "branches": [
            {"name": "A", "attempts": [attempt_a]},
            {"name": "B", "attempts": attempts_b},
        ],
        "probe": probe,
        "qa_meta": qa_meta,
        "install": install,
        "reviews": reviews,
        "reason": "Post-QA source isolation",
    }


def isolate(base, attemptsB):
    guest = {"A1": base, "B1": attemptsB[0]["source"]}
    if len(attemptsB) > 1:
        guest["B2"] = attemptsB[1]["source"]
    drv = line_driver.LocalDriver()
    try:
        drv.prepare(line_driver.guest_text(base, guest))
        drv.apply({"A": (1, base), "B": (1, guest["B1"])})
        if "B2" in guest:
            drv.apply({"B": (2, guest["B2"])})
        return drv.finish()
    finally:
        drv.close()


def validate_report(v, report):
    import json

    validate_spec(v)

    def canon(o):
        return json.dumps(o, sort_keys=True, separators=(",", ":"))

    if set(report) != {"mode", "proof", "branches", "probe", "qa_meta", "install", "reviews", "reason"}:
        raise ValueError("report keys")
    if report["mode"] != "local-fork" or report["reason"] != "Post-QA source isolation":
        raise ValueError("mode/reason")
    probe = report["probe"]
    if probe not in ("ship", "stock", "return"):
        raise ValueError("probe")
    qa.contract(v, probe)
    check_meta(report["qa_meta"], qa.plan_prompt(v), v=v, role="qa")
    branches = report["branches"]
    if (
        not isinstance(branches, list)
        or len(branches) != 2
        or any(not isinstance(b, dict) or set(b) != {"name", "attempts"} for b in branches)
        or [b["name"] for b in branches] != ["A", "B"]
    ):
        raise ValueError("branches")
    a_list, b_list = branches[0]["attempts"], branches[1]["attempts"]
    if (
        not isinstance(a_list, list)
        or not isinstance(b_list, list)
        or len(a_list) != 1
        or len(b_list) not in (1, 2)
    ):
        raise ValueError("attempt counts")
    akeys = {"source", "sha256", "diff", "proposal", "meta", "browser", "build", "checks", "passed"}

    def check_attempt(attempt):
        if not isinstance(attempt, dict) or set(attempt) != akeys:
            raise ValueError("attempt keys")
        qa.validate_browser(v, probe, attempt["browser"])
        b = attempt["build"]
        if not isinstance(b, dict) or set(b) != {"build_ms", "entry_sha256", "source_sha256"}:
            raise ValueError("build keys")
        if (
            type(b["build_ms"]) is not int
            or not isinstance(b["entry_sha256"], str)
            or len(b["entry_sha256"]) != 64
        ):
            raise ValueError("build types")
        if (
            not isinstance(b["entry_sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", b["entry_sha256"]) is None
        ):
            raise ValueError(f"entry_sha256 must be 64 lowercase hex characters: {b['entry_sha256']!r}")
        if b["build_ms"] < 0:
            raise ValueError(f"build_ms must be >= 0: {b['build_ms']!r}")

        if b["source_sha256"] != sha(attempt["source"]) or attempt["sha256"] != sha(attempt["source"]):
            raise ValueError("digests")
        if canon(
            make(v, probe, attempt["proposal"], attempt["meta"], attempt["browser"], attempt["build"])
        ) != canon(attempt):
            raise ValueError("attempt mismatch")
        return attempt

    a1 = a_list[0]
    if not isinstance(a1, dict) or a1.get("proposal") is not None or a1.get("meta") is not None:
        raise ValueError("baseline proposal/meta")
    check_attempt(a1)
    if a1["passed"] or not failed(a1):
        raise ValueError("baseline must fail")
    base = a1["source"]
    for att in b_list:
        if (
            not isinstance(att, dict)
            or not isinstance(att.get("proposal"), dict)
            or not att.get("diff")
            or not isinstance(att.get("meta"), dict)
        ):
            raise ValueError("B attempt fields")
    b1 = b_list[0]
    check_meta(b1["meta"], gen.coding_prompt(v, None, []), v=v, role="coding")
    check_attempt(b1)
    if len(b_list) == 2:
        if b1["passed"]:
            raise ValueError("B2 iff B1 failed")
        b2 = b_list[1]
        check_meta(b2["meta"], gen.coding_prompt(v, b1["proposal"], failed(b1)), v=v, role="coding")
        check_attempt(b2)
    elif not b1["passed"]:
        raise ValueError("B2 required")
    steps = [("A1", a1), ("B1", b1)] + ([("B2", b_list[1])] if len(b_list) == 2 else [])
    reviews = report["reviews"]
    if not isinstance(reviews, list) or len(reviews) != len(steps):
        raise ValueError("reviews")
    for (step, attempt), review in zip(steps, reviews):
        if (
            not isinstance(review, dict)
            or set(review) != {"step", "meta", "verdict"}
            or review["step"] != step
        ):
            raise ValueError("review")
        check_meta(
            review["meta"], qa.qa_prompt(v, probe, attempt["browser"]["observed"]), v=v, role="qa"
        )
        if canon(review["verdict"]) != canon(qa.expected(attempt)):
            raise ValueError("verdict")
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

    line_driver.validate_proof(report["proof"], branches, "local-fork", expected_base=sha(base))
    return True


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
        "## Task policy",
        "",
        str(v["field_id"]),
        "",
        "## Acceptance rules",
        "",
    ]
    for ex in v["examples"]:
        expected = int(ex["expected"])
        md.append(
            "- input: `{}` -> expected {} ({})".format(
                _plain(str(ex["input"])), expected, "enabled" if expected == 1 else "disabled"
            )
        )
    md += [
        "",
        "## Final",
        "",
        "- sha256: {}".format(final["sha256"]),
        "- state: Local production build and Chrome task workflow, no external services or GitHub writes",
        "",
    ]
    # Only the reviewed diff and supporting evidence.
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
