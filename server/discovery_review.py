"""Revalidate recorded QA and source isolation. Never dispatch a new model call."""

import difflib
import hashlib
import json
import pathlib

from . import app_loop, line_driver
from .catalog_source import digest
from .form_loop import check_meta, sha
from .form_patch import parse_json


def pins():
    return {
        "module": "server/discovery_review.py",
        "sha256": hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest(),
    }


def environment():
    return app_loop.environment()


def validate_spec(v):
    snap = v["snapshot"]
    if v.get("blueprint") != "github_app":
        raise ValueError("blueprint")
    if v.get("field_id") != "shopReview":
        raise ValueError("field_id")
    if v.get("repair") is not False:
        raise ValueError("repair")
    if v.get("source_ref") != digest(snap):
        raise ValueError("source_ref")
    if v.get("brief") != snap["request"]:
        raise ValueError("brief")
    if v.get("examples") != [{"input": "baseline", "expected": 0}, {"input": "repaired", "expected": 1}]:
        raise ValueError("examples")
    verify(snap)


def attempts(snap):
    path = snap["path"]
    diff = "".join(
        difflib.unified_diff(
            snap["text"].splitlines(keepends=True),
            snap["code"].splitlines(keepends=True),
            "a/" + path,
            "b/" + path,
        )
    )

    def build(source, key, d):
        checks = [
            {
                "input": c["input"],
                "expected": c["expected"],
                "actual": c[key],
                "passed": c["expected"] == c[key],
            }
            for c in snap["checks"]
        ]
        return {
            "source": source,
            "sha256": sha(source),
            "diff": d,
            "checks": checks,
            "passed": all(c["passed"] for c in checks),
        }

    a = build(snap["text"], "before", "")
    b = build(snap["code"], "after", diff)
    if a["passed"] or not b["passed"] or not diff:
        raise ValueError("A must fail and B must pass with a nonempty diff")
    return [{"name": "A", "attempts": [a]}, {"name": "B", "attempts": [b]}]


def execute(v, reserve, call, audit):
    validate_spec(v)
    snap = v["snapshot"]
    if v["agents"] != snap["agents"]:
        raise ValueError("agents")
    reserve("A", 1)
    reserve("B", 1)
    branches = attempts(snap)
    proof = app_loop.isolate(branches[0]["attempts"][0]["source"], branches[1]["attempts"])
    return {"mode": "local-fork", "proof": proof, "branches": branches}


def validate_report(v, report):
    if report.get("mode") != "local-fork":
        raise ValueError("mode")
    validate_spec(v)
    snap = v["snapshot"]
    branches = attempts(snap)
    if report.get("branches") != branches:
        raise ValueError("branches")
    if v["agents"] != snap["agents"] or report.get("agents", snap["agents"]) != snap["agents"]:
        raise ValueError("agents")
    line_driver.validate_proof(
        report["proof"],
        report["branches"],
        "local-fork",
        expected_base=branches[0]["attempts"][0]["sha256"],
    )
    return True


def verify(snap):
    if (snap.get("repo"), snap.get("revision"), snap.get("path")) != (
        "OzgurVatandas/shopfront-next",
        "d8312b622424407a2c204cf7cefac6ad9c964070",
        "src/components/AddToCartButton.tsx",
    ):
        raise ValueError("repo/revision/path")
    if (
        sha(snap["text"]) != snap["sha256"]
        or snap["sha256"] != "6f0842d9d61c25d14a038a0a54c81cc4dd1bf5b17dec21f02a1df504c875b325"
    ):
        raise ValueError("sha256")
    turns = snap["turns"]
    if set(turns) != {"qa01", "qa02", "qa03", "qa04", "triage", "fix", "retest"}:
        raise ValueError("turns")
    for tag, t in turns.items():
        role = "coding" if tag == "fix" else "qa"
        if t.get("role") != role:
            raise ValueError("role " + tag)
        check_meta(t["meta"], t["prompt"], t["raw"], v={"agents": snap["agents"]}, role=role)
        if t["meta"].get("cost_usd") != 0:
            raise ValueError("cost " + tag)
    fix = parse_json(turns["fix"]["raw"])
    if fix["code"].rstrip() + "\n" != snap["code"]:
        raise ValueError("code")
    triage = parse_json(turns["triage"]["raw"])
    if triage != snap["finding"] or triage.get("defect") is not True:
        raise ValueError("triage")
    retest = parse_json(turns["retest"]["raw"])
    if retest != snap["verdict"] or retest.get("pass") is not True:
        raise ValueError("retest")
    if json.dumps(triage, ensure_ascii=False, separators=(",", ":")) not in turns["fix"]["prompt"]:
        raise ValueError("prompt")
    if snap["checks"] != compare(snap):
        raise ValueError("checks")


def bundle(stream_id, v, *, prior_pins=None):
    import html
    import json

    from .line_runtime import _zip

    if prior_pins:
        raise ValueError("prior pins rejected")
    validate_report(v, v["report"])
    final = v["report"]["branches"][1]["attempts"][-1]
    if not (
        v.get("stage") == "selected"
        and v.get("approved_by")
        and final.get("passed")
        and v.get("selection") == {"branch": "B", "sha256": final["sha256"]}
    ):
        raise ValueError("evidence recheck failed")
    snap = v["snapshot"]

    def esc(x):
        return "\n".join("    " + html.escape(line) for line in str(x).splitlines())

    pr = "\n".join(
        [
            "revision:",
            esc(snap["revision"]),
            "repo:",
            esc(snap["repo"]),
            "request:",
            esc(snap["request"]),
            "finding:",
            esc(json.dumps(snap["finding"], sort_keys=True)),
            "verdict:",
            esc(json.dumps(snap["verdict"], sort_keys=True)),
        ]
    )
    ev = json.dumps(
        {
            "stream_id": stream_id,
            "digest": final["sha256"],
            "selection": v["selection"],
            "snapshot": snap,
        },
        sort_keys=True,
    ).encode()

    def b(x):
        return x.encode() if isinstance(x, str) else x

    return _zip(
        [
            ("PR.md", b(pr + "\n")),
            ("change.patch", b(final["diff"])),
            ("LICENSE", b(snap["license"])),
            ("evidence.json", ev),
        ]
    )


def compare(snap):
    import base64
    import hashlib
    import json
    import re

    def parse_json(raw):
        v = json.loads(raw)
        return v["actions"] if isinstance(v, dict) else v

    def num(x):
        return int(re.search(r"\d+", str(x)).group())

    def fact(name, expect, fn):
        return {
            "input": name,
            "expected": str(expect),
            "before": str(fn(snap["before"])),
            "after": str(fn(snap["after"])),
        }

    want = [["start"]] + [
        a for tag in ("qa01", "qa02", "qa03", "qa04") for a in parse_json(snap["turns"][tag]["raw"])
    ]
    for side in ("before", "after"):
        frames = snap[side]
        if len(frames) != 7:
            raise ValueError(f"{side}: expected 7 frames")
        for i, f in enumerate(frames):
            png = base64.b64decode(f["png"])
            ok = (
                str(f["seq"]) == str(i)
                and png[:8] == b"\x89PNG\r\n\x1a\n"
                and hashlib.sha256(png).hexdigest() == f["sha256"]
                and not f.get("error")
                and not f.get("errors")
            )
            if not ok:
                raise ValueError(f"{side}[{i}]: frame verification failed")
    acts = [f["action"] for f in snap["before"]]
    if acts != want or acts != [f["action"] for f in snap["after"]]:
        raise ValueError("action sequence mismatch")
    cap, extra = (num(snap["before"][i]["action"][2]) for i in (2, 4))
    hdr = f"Cart, {cap} items"
    limit_msg = f"Limit reached: max {cap} per product, 0 remaining. Cannot add {extra}."
    cart_path = "/shopfront-next/cart/"

    def money(text):
        m = re.search(r"\$\s*([\d,]+(?:\.\d{1,2})?)", text)
        return float(m.group(1).replace(",", "")) if m else 0.0

    price = money(snap["before"][1]["text"])
    subtotal_str = f"${price * cap:.2f}"
    subtotal_block = f"Subtotal\n{subtotal_str}\nShipping"

    def ctrl(fr, idx, name, field="value"):
        return next(
            (str(c.get(field, "")) for c in fr[idx]["controls"] if c.get("name") == name),
            "missing:" + name,
        )

    def confirmed(fr):
        return "Added ✓" if "Added ✓" in fr[3]["text"] else "absent"

    def rejection(fr):
        text = fr[5]["text"]
        if limit_msg in text and "Added ✓" not in text:
            return limit_msg
        if "Added ✓" in text:
            return "Added ✓"
        return text.strip()[:120] or "(no text)"

    def on_product_page(fr):
        base = fr[1]["url"]
        if fr[3]["url"] == base and fr[5]["url"] == base:
            return base
        return f"expected {base}, got {fr[3]['url']} and {fr[5]['url']}"

    def subtotal(fr):
        text = fr[6]["text"]
        if subtotal_block in text:
            return subtotal_str
        line = next((line.strip() for line in text.splitlines() if "subtotal" in line.lower()), "")
        return line or "no subtotal found"

    return [
        fact("Quantity field after first add", cap, lambda fr: ctrl(fr, 3, "Quantity")),
        fact("Quantity field after rejected add", extra, lambda fr: ctrl(fr, 5, "Quantity")),
        fact("Cart header after first add", hdr, lambda fr: ctrl(fr, 3, hdr, "name")),
        fact("Cart header after rejected add", hdr, lambda fr: ctrl(fr, 5, hdr, "name")),
        fact("Confirmation after adding to cart", "Added ✓", confirmed),
        fact("Rejection message when limit is exceeded", limit_msg, rejection),
        fact("Product page URL during additions", snap["before"][1]["url"], on_product_page),
        fact("Cart header on cart page", hdr, lambda fr: ctrl(fr, 6, hdr, "name")),
        fact("Cart page URL", cart_path, lambda fr: fr[6]["url"]),
        fact("Cart subtotal", subtotal_str, subtotal),
    ]
