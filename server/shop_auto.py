"""One real QA journey, one constrained repair, and a fresh independent verdict."""

import difflib
import hashlib
import json
import tempfile
from pathlib import Path

from . import agents, app_loop, line_driver, shop_adjust, shop_build, shop_seal
from .catalog_source import digest
from .form_loop import check_meta, sha
from .form_patch import parse_json
from .shop_facts import facts
from .shop_journey import journey, judge_prompt, verdict
from .shop_patch import coding_prompt

BASE = Path(__file__).resolve().parent
ASSETS = BASE / "shop_assets"


def pins():
    files = sorted(BASE.glob("shop_*.py")) + [
        BASE.parent / "web" / "package-lock.json",
        BASE.parent / "scripts" / "shop-guard.cjs",
        BASE.parent / "scripts" / "shop-browser.cjs",
        BASE / "app_build.sb",
        ASSETS / "compile.mjs",
        ASSETS / "build.sh",
        ASSETS / "styles.sh",
        ASSETS / "jest.sh",
        ASSETS / "upstream.sha256",
        ASSETS / "font-build-only.diff",
    ]
    return {
        path.relative_to(BASE.parent).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in files
    }


def snapshot():
    upstream = ASSETS / "upstream"
    source = upstream / "src" / "components" / "AddToCartButton.tsx"
    data = source.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    if sha256 != "6f0842d9d61c25d14a038a0a54c81cc4dd1bf5b17dec21f02a1df504c875b325":
        raise ValueError("Unexpected AddToCartButton.tsx digest")
    return {
        "repo": "OzgurVatandas/shopfront-next",
        "revision": "d8312b622424407a2c204cf7cefac6ad9c964070",
        "branch": "main",
        "adapter": "next",
        "path": "src/components/AddToCartButton.tsx",
        "text": data.decode("utf-8"),
        "sha256": sha256,
        "license_path": "LICENSE",
        "license": (upstream / "LICENSE").read_text(encoding="utf-8"),
        "request": "Check repeated cart additions near the item limit. Keep valid additions, reject an entire excess request and explain the remaining capacity. Verify the cart after reload.",
    }


def environment():
    cache = BASE.parent / ".local" / "shop-cache" / "_cacache"
    ast = BASE.parent / "web/node_modules/relay-ts-ast/package.json"
    if not ast.is_file() or json.loads(ast.read_text())["version"] != "5.9.3":
        return {"ready": False, "reason": "Run npm ci in web to install the pinned TypeScript parser"}
    if not cache.is_dir():
        return {"ready": False, "reason": "Prepare locked dependency cache"}
    return app_loop.environment()


def validate_spec(v):
    if not isinstance(v, dict):
        raise ValueError("Invalid shop automation specification")
    snap = snapshot()
    if (
        v.get("blueprint") != "github_app"
        or v.get("field_id") != "shopAuto"
        or v.get("snapshot") != snap
        or v.get("brief") != snap["request"]
        or v.get("source_ref") != digest(snap)
        or v.get("examples") != []
        or v.get("repair") is not False
        or "guidance" in v
        or "journey" in v
        or v.get("pool_id") != "linux"
    ):
        raise ValueError("Invalid shop automation specification")


def execute(v, reserve, call, audit):
    validate_spec(v)
    with tempfile.TemporaryDirectory(prefix="shop-") as d:
        root = Path(d) / "app"
        root.mkdir()
        turns = {}
        step = "A1"

        def ask(tag, role, prompt):
            audit("shop_intent", {"step": step, "tag": tag, "role": role, "sha256": sha(prompt)})
            raw, meta = agents.invoke(call, v, role, prompt)
            audit("shop_result", {"step": step, "tag": tag, "role": role, "meta": meta, "answer": raw})
            if meta.get("cost_usd") != 0:
                raise ValueError("nonzero cost_usd for tag %r" % (tag,))
            turns[tag] = {"role": role, "prompt": prompt, "raw": raw, "meta": meta}
            answer = parse_json(raw)
            if not isinstance(answer, dict):
                raise ValueError("answer for tag %r is not a dict" % (tag,))
            return json.dumps(answer)

        def phase(name):
            audit("shop_phase", {"step": step, "tag": name})

        reserve("A", 1)
        step = "A1"
        phase("install")
        lock = shop_build.stage(root)
        phase("baseline")
        a = v["snapshot"]["text"]
        build_a = shop_build.build(root, a)
        phase("explore")
        choices, before = journey(root, Path(d) / "before", ask)
        issue = verdict(json.loads(ask("diagnose", "qa", judge_prompt(before, choices, True))))
        if issue["pass"] is not False:
            raise ValueError("baseline verdict must fail")
        if not any(row.get("passed") is False for row in facts(before, choices)):
            raise ValueError("expected at least one failed fact row")
        reserve("B", 1)
        step = "B1"
        phase("repair")
        change = json.loads(ask("code", "coding", coding_prompt(a, issue)))
        phase("guard")
        b = shop_adjust.implement(a, issue, change, ask, phase)
        phase("rebuild")
        root = Path(d) / "candidate"
        root.mkdir()
        if shop_build.stage(root) != lock:
            raise ValueError("dependency lock mismatch")
        build_b = shop_build.build(root, b)
        phase("retest")
        _, after = journey(root, Path(d) / "after", ask, dict(choices))
        result = verdict(json.loads(ask("judge", "qa", judge_prompt(after, choices, False))))
        branches = compare(v, before, after, choices, b, result)
        proof = app_loop.isolate(a, branches[1]["attempts"])
        report = dict(
            mode="local-fork",
            proof=proof,
            branches=branches,
            turns=turns,
            before=before,
            after=after,
            choices=choices,
            builds=[build_a, build_b],
            lock=lock,
            issue=issue,
            verdict=result,
        )
        audit("shop_phase", {"step": step, "tag": "verify", "report_sha256": shop_seal.seal(report)})
        return report


def compare(v, before, after, choices, b, result):
    a = v["snapshot"]["text"]
    path = v["snapshot"]["path"]
    checks_a = facts(before, choices)
    checks_b = facts(after, choices)
    if not checks_a or all(r["passed"] for r in checks_a):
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


def validate_report(v, report):
    validate_spec(v)
    shop_seal.reconcile(v, report, shop_event)
    if report.get("mode") != "local-fork":
        raise ValueError("mode must be local-fork")
    if report.get("lock") != "2325262fdf2d250e7e45cd58e729b9f9c114808f1ac3ec031b4354956abbe0be":
        raise ValueError("lock mismatch")
    turns = report.get("turns")
    if not isinstance(turns, dict) or set(turns.keys()) - {"correct"} != {
        "pick",
        "quantities",
        "inspect",
        "diagnose",
        "code",
        "judge",
    }:
        raise ValueError("turns keys mismatch")
    roles = {
        "pick": "qa",
        "quantities": "qa",
        "inspect": "qa",
        "diagnose": "qa",
        "code": "coding",
        "correct": "coding",
        "judge": "qa",
    }
    answers = {}
    for name, t in turns.items():
        if not isinstance(t, dict):
            raise ValueError("turn must be a dict")
        for key in ("prompt", "raw", "meta", "role"):
            if key not in t:
                raise ValueError("turn missing key: " + key)
        role = roles[name]
        if t["role"] != role:
            raise ValueError("role mismatch for turn: " + name)
        if check_meta(t["meta"], t["prompt"], t["raw"], v=v, role=role) is not None:
            raise ValueError("meta mismatch for turn: " + name)
        if not isinstance(t["meta"], dict) or t["meta"].get("cost_usd") != 0:
            raise ValueError("zero cost required for turn: " + name)
        ans = parse_json(t["raw"])
        if not isinstance(ans, dict):
            raise ValueError("answer must be a dict for turn: " + name)
        answers[name] = ans
    choices = report.get("choices")
    if not isinstance(choices, dict):
        raise ValueError("choices must be a dict")
    pick, quant, insp = answers["pick"], answers["quantities"], answers["inspect"]
    if set(pick.keys()) != {"link", "why"}:
        raise ValueError("pick answer keys mismatch")
    if set(quant.keys()) != {"first", "second", "why"}:
        raise ValueError("quantities answer keys mismatch")
    if set(insp.keys()) != {"cart", "observation"}:
        raise ValueError("inspect answer keys mismatch")
    expected = {
        "link": pick["link"],
        "first": quant["first"],
        "second": quant["second"],
        "cart": insp["cart"],
    }
    for key, val in expected.items():
        if not isinstance(val, int) or isinstance(val, bool):
            raise ValueError("choice value must be an integer: " + key)
        if choices.get(key) != val:
            raise ValueError("choice value mismatch: " + key)
    before = report.get("before")
    after = report.get("after")
    if (
        not isinstance(before, list)
        or not isinstance(after, list)
        or len(before) != 8
        or len(after) != 8
    ):
        raise ValueError("before/after must each have 8 frames")
    seq_before = [(f["url"], f["action"]) for f in before]
    seq_after = [(f["url"], f["action"]) for f in after]
    if seq_before != seq_after:
        raise ValueError("before/after URL/action sequences differ")
    if turns["diagnose"]["prompt"] != judge_prompt(before, choices, True):
        raise ValueError("diagnose prompt mismatch")
    if turns["judge"]["prompt"] != judge_prompt(after, choices, False):
        raise ValueError("judge prompt mismatch")
    issue = verdict(answers["diagnose"])
    if issue != report.get("issue"):
        raise ValueError("issue mismatch")
    if not isinstance(report["issue"], dict) or report["issue"].get("pass") is not False:
        raise ValueError("issue must have pass False")
    if verdict(answers["judge"]) != report.get("verdict"):
        raise ValueError("verdict mismatch")
    a = v["snapshot"]["text"]
    if turns["code"]["prompt"] != coding_prompt(a, report["issue"]):
        raise ValueError("coding prompt mismatch")
    b = shop_adjust.reproduce(a, report["issue"], answers, turns)
    branches = compare(v, before, after, choices, b, report["verdict"])
    if branches != report.get("branches"):
        raise ValueError("branches mismatch")
    builds = report.get("builds")
    if not isinstance(builds, list) or len(builds) != 2:
        raise ValueError("builds must contain two dicts")
    for build, src in zip(builds, (a, b)):
        if not isinstance(build, dict):
            raise ValueError("build must be a dict")
        if build.get("source_sha256") != sha(src):
            raise ValueError("build source_sha256 mismatch")
        if build.get("tests") != 35:
            raise ValueError("build tests must be 35")
        idx = build.get("index_sha256")
        if not isinstance(idx, str) or len(idx) != 64 or any(c not in "0123456789abcdef" for c in idx):
            raise ValueError("index_sha256 must be 64 hex chars")
    line_driver.validate_proof(report["proof"], branches, "local-fork", expected_base=sha(a))
    return True


def shop_event(kind, detail, v):
    if not isinstance(kind, str) or not kind.startswith("shop_"):
        raise ValueError("shop_event: proposed kind is not a shop_ event: %r" % (kind,))
    if not isinstance(detail, dict):
        raise ValueError("shop_event: detail must be a mapping")
    if not isinstance(v, dict):
        raise ValueError("shop_event: v must be a mapping")

    plan = (
        [("shop_phase", tag) for tag in ("install", "baseline", "explore")]
        + [
            pair
            for tag in ("pick", "quantities", "inspect", "diagnose")
            for pair in (("shop_intent", tag), ("shop_result", tag))
        ]
        + [
            ("shop_phase", "repair"),
            ("shop_intent", "code"),
            ("shop_result", "code"),
            ("shop_phase", "guard"),
            ("shop_phase", "rebuild"),
            ("shop_phase", "retest"),
            ("shop_intent", "judge"),
            ("shop_result", "judge"),
            ("shop_phase", "verify"),
        ]
    )
    b1_start = plan.index(("shop_phase", "repair"))

    events = v.get("events")
    if events is None:
        events = []
    if not isinstance(events, list):
        raise ValueError("shop_event: v['events'] must be a list")

    seq = [
        (event.get("kind"), event)
        for event in events
        if isinstance(event, dict) and str(event.get("kind") or "").startswith("shop_")
    ]
    seq.append((kind, detail))
    if any(e.get("tag") == "correct" for _, e in seq):
        insert_at = plan.index(("shop_phase", "rebuild"))
        plan[insert_at:insert_at] = [
            ("shop_intent", "correct"),
            ("shop_result", "correct"),
            ("shop_phase", "recheck"),
        ]

    if len(seq) > len(plan):
        raise ValueError("shop_event: too many shop_ events; ledger is bounded")

    for index, (record_kind, record) in enumerate(seq):
        want_kind, want_tag = plan[index]
        if record_kind != want_kind:
            raise ValueError("shop_event: event %d must be %r, got %r" % (index, want_kind, record_kind))
        if record.get("tag") != want_tag:
            raise ValueError(
                "shop_event: event %d must have tag %r, got %r" % (index, want_tag, record.get("tag"))
            )
        want_step = "A1" if index < b1_start else "B1"
        if record.get("step") != want_step:
            raise ValueError(
                "shop_event: event %d (%s/%s) must have step %r, got %r"
                % (index, want_kind, want_tag, want_step, record.get("step"))
            )
        if want_kind in ("shop_intent", "shop_result"):
            want_role = "coding" if want_tag in ("code", "correct") else "qa"
            if record.get("role") != want_role:
                raise ValueError(
                    "shop_event: event %d (%s/%s) must have role %r, got %r"
                    % (index, want_kind, want_tag, want_role, record.get("role"))
                )

    for index, (want_kind, want_tag) in enumerate(plan[: len(seq)]):
        if want_kind != "shop_result":
            continue
        intent_record = seq[index - 1][1]
        result_record = seq[index][1]
        meta = result_record.get("meta")
        meta_hash = meta.get("prompt_sha256") if isinstance(meta, dict) else None
        if intent_record.get("sha256") != meta_hash:
            raise ValueError(
                "shop_event: prompt hash mismatch for %r: intent sha256 %r != "
                "result meta prompt_sha256 %r" % (want_tag, intent_record.get("sha256"), meta_hash)
            )

    return None


def bundle(stream_id, v, *, prior_pins=None):
    import json

    from .line_runtime import _zip

    if prior_pins is not None:
        raise ValueError("prior_pins must be None")
    if v["stage"] != "selected":
        raise ValueError("stage must be selected")
    if not v["approved_by"]:
        raise ValueError("approved_by required")
    if validate_report(v, v["report"]) is not True:
        raise ValueError("invalid report")
    final = v["report"]["branches"][1]["attempts"][-1]
    if not final["passed"] or v["selection"] != {"branch": "B", "sha256": final["sha256"]}:
        raise ValueError("selection mismatch")
    snap = v["snapshot"]
    finding = v["report"]["issue"]["finding"]
    md = "\n".join(
        [
            "# PR draft",
            "",
            "repo: %s" % snap["repo"],
            "revision: %s" % snap["revision"],
            "request: %s" % snap["request"],
            "",
            "finding:",
            "",
            "\n".join("    > " + line for line in str(finding).splitlines()),
            "",
            "verified checks: %d" % len(final["checks"]),
            "verified tests: %s" % v["report"]["builds"][1]["tests"],
            "",
            "client only; private draft with no writes.",
        ]
    )
    return _zip(
        [
            ("change.patch", final["diff"].encode()),
            ("LICENSE", snap["license"].encode()),
            (
                "evidence.json",
                json.dumps(
                    {
                        "task": stream_id,
                        "v": {k: val for k, val in v.items() if k != "report"},
                        "report": v["report"],
                    },
                    sort_keys=True,
                ).encode(),
            ),
            ("PR.md", md.encode()),
        ]
    )
