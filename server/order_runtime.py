"""Bounded local-fork QA runtime for Northwind Orders export task."""

from __future__ import annotations

import csv
import difflib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import line_driver, line_runtime, review_plan
from .order_app import all_matches, page_only, store

REVISION = "766fd0d8b454b6eadd3323f9188a5ac1f8dfab64"
TITLE = "Export filtered orders"
PROJECT = "Northwind Orders"
_HERE = Path(__file__).parent
_APP = _HERE / "order_app"
_COMMON = ["store.py", "serve.py", "schema.sql", "index.html", "LICENSE"]
_ALT = {"A": "page_only.py", "B": "all_matches.py"}
_MOD = {"A": page_only, "B": all_matches}
_QA = _HERE.parent / "scripts" / "order-qa.cjs"
_ALL = _COMMON + ["baseline.py", "page_only.py", "all_matches.py"]
_HEADER = ["Order ID", "Customer", "City", "Status", "Total", "Items"]
_GOLDEN = [
    ["1101", "Pine Supply", "Seattle", "shipped", "15.00", "3"],
    ["1102", "青松贸易", "Shanghai", "pending", "25.00", "4"],
    ["1103", "River, Inc.", "Portland", "shipped", "35.00", "5"],
    ["1104", 'Luna "East"', "Madrid", "pending", "45.00", "6"],
    ["1105", "Cedar & Co", "Spokane", "shipped", "55.00", "7"],
    ["1106", "Kite Studio", "Tokyo", "pending", "65.00", "8"],
]
_PAGE = 2
_REASON = "Local browser QA on reviewed alternatives"


def _sha(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def _read(n: str) -> str:
    return (_APP / n).read_text(encoding="utf-8")


def _load_sources() -> dict:
    return {"A1": _read("page_only.py"), "B1": _read("all_matches.py")}


def pins() -> dict:
    r = {n: _sha(_read(n)) for n in _ALL}
    r["qa"] = _sha(_QA.read_text(encoding="utf-8"))
    return r


def validate_spec(v) -> None:
    if v.get("blueprint") != "orders":
        raise ValueError("blueprint")
    if v.get("examples") != []:
        raise ValueError("examples")
    if v.get("repair") is not False:
        raise ValueError("repair")
    if v.get("scope") not in ("matching", "page"):
        raise ValueError("scope")


def environment() -> dict:
    for n in _ALL:
        if not (_APP / n).exists():
            return {"ready": False, "reason": f"missing {n}"}
    if not _QA.exists():
        return {"ready": False, "reason": "missing order-qa.cjs"}
    if not shutil.which("node"):
        return {"ready": False, "reason": "node not found"}
    pw = _HERE.parent / "web" / "node_modules" / "playwright"
    if not pw.exists():
        return {"ready": False, "reason": "playwright missing"}
    chrome = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ]
    bundled = pw / ".local-browsers"
    if not any(Path(p).exists() for p in chrome) and not (bundled.exists() and any(bundled.iterdir())):
        return {"ready": False, "reason": "no Chrome/Chromium"}
    return {"ready": True, "reason": "ok"}


def _csv(rows: list) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(_HEADER)
    w.writerows(rows)
    return buf.getvalue()


def _ids(rows: list) -> str:
    return ", ".join(r[0] for r in rows)


def _csv_ids(text: str) -> str:
    return ", ".join(r[0] for r in list(csv.reader(io.StringIO(text)))[1:])


def _by_status(s: str) -> list:
    return [r for r in _GOLDEN if r[3] == s]


def _actual_samples(module) -> tuple:
    samples = {}
    for key, status, page in [
        ("shipped", "shipped", 1),
        ("second", "shipped", 2),
        ("pending", "pending", 1),
        ("empty", "cancelled", 1),
    ]:
        r = store.handle(module.export_csv, "admin", status, page, "export")
        samples[key] = r["csv"] if r.get("code") == 200 else ""
    v = store.handle(module.export_csv, "viewer", "shipped", 1, "export")
    return samples, v.get("code", 0)


def _list_str(module) -> str:
    r1 = store.handle(module.export_csv, "admin", "shipped", 1, "list")
    r2 = store.handle(module.export_csv, "admin", "shipped", 2, "list")
    a = ", ".join(str(r["id"]) for r in r1.get("rows", []))
    b = ", ".join(str(r["id"]) for r in r2.get("rows", []))
    return f"{a} → {b}"


def _diff(base: str, text: str) -> str:
    return "".join(
        difflib.unified_diff(
            base.splitlines(keepends=True),
            text.splitlines(keepends=True),
            fromfile="a/exporter.py",
            tofile="b/exporter.py",
        )
    )


def _ground_truth(branch: str, scope: str, base: str) -> dict:
    text = _read(_ALT[branch])
    module = _MOD[branch]
    samples, vcode = _actual_samples(module)
    shipped, pending = _by_status("shipped"), _by_status("pending")
    if scope == "matching":
        g_ship, g_second, g_pending = shipped, shipped, pending
    else:
        g_ship, g_second, g_pending = shipped[:_PAGE], shipped[_PAGE:], pending[:_PAGE]
    ef, ep, efmt = _ids(g_ship), _ids(g_second), _ids(g_pending)
    af = _csv_ids(samples["shipped"])
    ap = _csv_ids(samples["second"])
    afmt = _csv_ids(samples["pending"])
    ae = "Header only" if samples["empty"] == _csv([]) else _csv_ids(samples["empty"])
    aa = "Hidden + HTTP 403" if vcode == 403 else f"HTTP {vcode}"
    al = _list_str(module)
    el = f"{_ids(shipped[:_PAGE])} → {_ids(shipped[_PAGE:])}"
    checks = [
        {
            "group": "Browser",
            "input": "filter",
            "expected": ef,
            "after": af,
            "passed": samples["shipped"] == _csv(g_ship),
        },
        {
            "group": "Browser",
            "input": "pagination",
            "expected": ep,
            "after": ap,
            "passed": samples["second"] == _csv(g_second),
        },
        {
            "group": "Browser",
            "input": "format",
            "expected": efmt,
            "after": afmt,
            "passed": samples["pending"] == _csv(g_pending),
        },
        {
            "group": "Browser",
            "input": "empty",
            "expected": "Header only",
            "after": ae,
            "passed": ae == "Header only",
        },
        {
            "group": "Browser",
            "input": "access",
            "expected": "Hidden + HTTP 403",
            "after": aa,
            "passed": aa == "Hidden + HTTP 403",
        },
        {"group": "Browser", "input": "list", "expected": el, "after": al, "passed": el == al},
    ]
    return {
        "sha256": _sha(text),
        "diff": _diff(base, text),
        "passed": all(c["passed"] for c in checks),
        "checks": checks,
        "samples": samples,
        "viewerCode": vcode,
    }


def _run_qa(text: str, scope: str) -> dict:
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        for n in _COMMON:
            shutil.copy(_APP / n, tp / n)
        (tp / "exporter.py").write_text(text, encoding="utf-8")
        r = subprocess.run(
            [shutil.which("node") or "node", str(_QA), sys.executable, scope],
            cwd=td,
            capture_output=True,
            timeout=60,
            check=True,
            env={
                "PATH": os.environ.get("PATH", ""),
                "HOME": os.environ.get("HOME", ""),
                "LANG": "en_US.UTF-8",
            },
        )
        out = r.stdout.decode()
        if len(out) > 65536:
            raise ValueError("qa output too large")
        return json.loads(out)


def _assess_attempt(base, text, scope):
    qa = _run_qa(text, scope)
    return {
        "sha256": _sha(text),
        "diff": _diff(base, text),
        "passed": all(c["passed"] for c in qa["checks"]),
        "checks": qa["checks"],
        "samples": qa["samples"],
        "viewerCode": qa["viewerCode"],
    }


def execute(version, reserve):
    validate_spec(version)
    scope = version["scope"]
    opts = _load_sources()
    base = _read("baseline.py")
    drv = line_driver.LocalDriver()
    try:
        drv.prepare(line_driver.guest_text(base, opts))
        reserve("A", 1)
        reserve("B", 1)
        read = drv.apply({"A": (1, opts["A1"]), "B": (1, opts["B1"])})
        if read != {"A": opts["A1"], "B": opts["B1"]}:
            raise ValueError("readback mismatch")
        proof = drv.finish()
    finally:
        drv.close()
    branches = []
    inputs = {"scope": scope, "pins": pins()}
    for branch in ("A", "B"):
        text = read[branch]
        attempt = line_runtime.checkpoint_attempt(
            reserve, branch + "1", text, inputs, lambda text=text: _assess_attempt(base, text, scope)
        )
        branches.append({"name": branch, "attempts": [attempt]})
    return {"mode": "local-fork", "branches": branches, "proof": proof, "reason": _REASON}


def validate_report(version, report) -> None:
    validate_spec(version)
    scope = version["scope"]
    base = _read("baseline.py")
    line_driver.validate_proof(
        report["proof"], report["branches"], "local-fork", expected_base=_sha(base)
    )
    expected = {
        "mode": "local-fork",
        "branches": [{"name": b, "attempts": [_ground_truth(b, scope, base)]} for b in ("A", "B")],
        "proof": report["proof"],
        "reason": _REASON,
    }
    if json.dumps(report, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("report mismatch")


def preview(v, branch, persona, status, page, action):
    validate_spec(v)
    validate_report(v, v["report"])
    if branch not in _MOD:
        raise ValueError("branch must be A or B")
    return store.handle(_MOD[branch].export_csv, persona, status, page, action)


def bundle(stream_id, v):
    validate_spec(v)
    report = v["report"]
    validate_report(v, report)
    if v.get("stage") != "selected":
        raise ValueError("stage must be selected")
    finals = [(b["name"], b["attempts"][-1]) for b in report["branches"] if b["attempts"]]
    passing = [(n, a) for n, a in finals if a["passed"]]
    if not passing:
        raise ValueError("no passing attempt")
    sel = v.get("selection")
    match = [(n, a) for n, a in passing if sel == {"branch": n, "sha256": a["sha256"]}]
    if len(match) != 1:
        raise ValueError("selection mismatch")
    branch_name, attempt = match[0]
    entries = [(n, (_APP / n).read_bytes()) for n in _COMMON]
    entries.append(("exporter.py", _read(_ALT[branch_name]).encode()))
    entries.append(("baseline/exporter.py", _read("baseline.py").encode()))
    ev = {"stream_id": stream_id, "spec": v, "pins": pins()}
    entries.append(("evidence.json", json.dumps(ev, indent=2).encode()))
    entries.append(("change.patch", attempt["diff"].encode()))
    for k in sorted(attempt["samples"]):
        entries.append((f"samples/{k}.csv", attempt["samples"][k].encode()))
    pr = _pr(v, branch_name, attempt)
    entries.append(("PR.md", pr.encode()))
    if v.get("guidance") is not None:
        entries.append(("review.json", review_plan.proof(v, attempt)))
    return line_runtime._zip(entries)


def _pr(v, branch_name, attempt):
    bullets = "\n".join(f"- `{c['input']}` -> `{c['after']}`" for c in attempt["checks"])
    if v.get("guidance", {}).get("consistent"):
        shipped_sample = attempt["samples"]["shipped"]
        second_sample = attempt["samples"]["second"]
        shipped_bytes = shipped_sample.encode("utf-8")
        second_bytes = second_sample.encode("utf-8")
        bullets += (
            "\n\nDerived file comparison · based on the two downloads:\n"
            "- shipped sample: %d UTF-8 bytes, sha256=%s\n"
            "- second sample: %d UTF-8 bytes, sha256=%s\n"
            "- comparison result: %s\n"
            % (
                len(shipped_bytes),
                _sha(shipped_sample),
                len(second_bytes),
                _sha(second_sample),
                "identical" if shipped_bytes == second_bytes else "different",
            )
        )
    return f"""## Admin CSV download — branch `{branch_name}`

- Exporter SHA-256 `{attempt["sha256"]}` | run `{v["run_id"]}` | digest `{v["digest"]}`
- Scope `{v["scope"]}` · `matching` includes every filtered row across pages. `page` includes only the current page.
- Test viewers can browse, but export is hidden and the API returns HTTP 403. Synthetic roles only.

### Browser results
{bullets}

Local Python/SQLite adaptation of https://github.com/cloudflare/d1-northwind at `{REVISION}`. This draft targets the adapted app. `change.patch` applies to the local `baseline/exporter.py` when copied as `exporter.py`. Run `python3 serve.py` in the extracted folder and open the loopback URL it prints.
"""
