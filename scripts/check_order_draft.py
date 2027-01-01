"""Replay a local order task draft against this checkout's reviewed app and browser tests."""

import argparse
import csv
import difflib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server.line_driver import validate_proof  # noqa: E402
from server.task_requirement import validate_requirement  # noqa: E402

APP = ROOT / "server/order_app"
QA = ROOT / "scripts/order-qa.cjs"
BASE = "northwind-local@766fd0d8b454b6eadd3323f9188a5ac1f8dfab64"
COMMON = {"store.py", "serve.py", "schema.sql", "index.html", "LICENSE"}
CANDIDATES = {"A": "page_only.py", "B": "all_matches.py"}
SAMPLES = {"shipped", "second", "pending", "empty"}
DAG = {
    "review": [],
    "prepare": ["review"],
    "A1": ["prepare"],
    "B1": ["prepare"],
    "select": ["A1", "B1"],
    "draft": ["select"],
}


def require(condition, label):
    if not condition:
        raise ValueError(label)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def replay(folder, scope):
    result = subprocess.run(
        ["node", str(QA), sys.executable, scope],
        cwd=folder,
        capture_output=True,
        check=True,
        timeout=55,
        env={k: os.environ[k] for k in ("HOME", "PATH", "LANG") if k in os.environ},
    )
    return json.loads(result.stdout)


def unique(items):
    data = dict(items)
    require(len(data) == len(items), "Duplicate evidence field")
    return data


def review(path, invert):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < 512_000, "Invalid draft")
    names = (
        COMMON
        | {
            "baseline/exporter.py",
            "exporter.py",
            "PR.md",
            "change.patch",
            "evidence.json",
        }
        | {f"samples/{key}.csv" for key in SAMPLES}
    )
    with zipfile.ZipFile(path) as z:
        if "review.json" in z.namelist():
            names.add("review.json")
        require(len(z.infolist()) == len(names) and set(z.namelist()) == names, "Unexpected files")
        require(all(f.file_size < 128_000 for f in z.infolist()), "Oversized file")
        archived = {name: z.read(name) for name in names}
    # Never extract archive paths or run unreviewed code. Only trusted, byte-matched
    # files from the checkout are used in the disposable browser application.
    common = {name: (APP / name).read_bytes() for name in COMMON}
    require(all(archived[name] == data for name, data in common.items()), "App file mismatch")
    baseline = (APP / "baseline.py").read_bytes()
    require(archived["baseline/exporter.py"] == baseline, "Wrong starting file")
    record = json.loads(archived["evidence.json"], object_pairs_hook=unique)
    spec = record["spec"]
    scope = spec["scope"]
    require(scope in ("matching", "page") and spec["blueprint"] == "orders", "Wrong task")
    pins = {n: sha((APP / n).read_bytes()) for n in COMMON | {"baseline.py", *CANDIDATES.values()}}
    pins["qa"] = sha(QA.read_bytes())
    require(record["pins"] == pins, "Different checkout or browser tests")
    plan = {
        k: spec[k]
        for k in (
            "number",
            "examples",
            "repair",
            "pool_id",
            "pool_generation",
            "tasks",
            "blueprint",
            "scope",
        )
    }
    require(plan["tasks"] == DAG and not plan["repair"] and plan["examples"] == [], "Unexpected plan")
    if "requirement" in spec:
        plan["requirement"] = validate_requirement(spec["requirement"])
    if "guidance" in spec:
        require(
            "review.json" in archived,
            "review.json must be archived when guidance key is present in spec",
        )
        require("guidance" not in plan or plan["guidance"] is not None, "plan guidance corrupted")
        g = spec["guidance"]
        require(isinstance(g, dict), "guidance must be a dict")
        require(
            set(g.keys()) == {"question", "answer", "consistent", "note", "author", "criteria"},
            "guidance must have exactly the allowed fields, no extras",
        )
        require(
            g["question"] == "Which shipped orders should the CSV include?", "guidance question mismatch"
        )
        require(g["answer"] is not None, "guidance answer must not be null here")
        require(g["answer"] == scope, "guidance answer must exactly equal scope")
        require(type(g["consistent"]) is bool, "guidance consistent must be a strict bool")
        consistent = g["consistent"]
        require(
            not consistent or scope == "matching", "consistent may only be true when scope is matching"
        )
        note = g["note"]
        require(isinstance(note, str), "guidance note must be a string")
        require(note == note.strip(), "guidance note must be trimmed")
        require(len(note) <= 200, "guidance note must be at most 200 characters")
        require(note.isprintable(), "guidance note must be single-line printable (Unicode allowed)")
        author = g["author"]
        require(isinstance(author, str), "guidance author must be a string")
        require(
            author != "" and author == author.strip(), "guidance author must be nonempty and stripped"
        )
        expected_criteria = {
            "export": ["filter", "pagination"],
            "format": ["format"],
            "empty": ["empty"],
            "access": ["access"],
            "list": ["list"],
        }
        if consistent:
            expected_criteria["consistency"] = ["filter", "pagination"]
        require(g["criteria"] == expected_criteria, "guidance criteria mismatch")
        plan["guidance"] = g
    else:
        require(
            "review.json" not in archived,
            "review.json must not be archived when guidance key is absent from spec",
        )
        require("guidance" not in plan, "plan must not carry guidance for unmodified legacy forms")
    plan.update(revision=BASE, proposals=pins)
    digest = sha(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode())
    require(
        spec["digest"] == digest and spec["approved_by"] and spec["stage"] == "selected", "Plan mismatch"
    )
    require(
        spec["spent"] == spec["budget"] == 2 and spec["reservations"] == [["A", 1], ["B", 1]],
        "Unexpected evaluation budget",
    )
    selected = spec["selection"]["branch"]
    require(
        re.fullmatch("ws_[a-f0-9]{32}", record["stream_id"])
        and re.fullmatch("wr_[a-f0-9]{32}", spec["run_id"]),
        "Task or run missing",
    )
    events = spec["events"]
    require(
        [e["kind"] for e in events]
        == [
            "created" if spec["number"] == 1 else "revised",
            "approved",
            "queued",
            "run_claimed",
            "reserved",
            "reserved",
            "tested",
            "selected",
        ]
        and events[-1]["branch"] == selected,
        "Incomplete decision history",
    )
    require(
        all(e["run_id"] == spec["run_id"] for e in events[2:4])
        and [[e["branch"], e["attempt"]] for e in events[4:6]] == spec["reservations"],
        "Run binding mismatch",
    )
    require(selected == ("B" if scope == "matching" else "A"), "Wrong implementation for scope")
    source = (APP / CANDIDATES[selected]).read_bytes()
    require(
        archived["exporter.py"] == source and sha(source) == spec["selection"]["sha256"],
        "Selected file mismatch",
    )
    require(
        all(x.encode() in archived["PR.md"] for x in [sha(source), spec["run_id"], digest]),
        "Draft does not identify this run",
    )
    if "guidance" in plan:
        proof = json.loads(archived["review.json"], object_pairs_hook=unique)

        expected = {
            "file": "review.json",
            "guidance": spec["guidance"],
            "number": spec["number"],
            "digest": digest,
            "source": sha(archived["exporter.py"]),
            "files": {k: sha(archived[f"samples/{k}.csv"]) for k in SAMPLES},
        }
        require(
            json.dumps(proof, sort_keys=True) == json.dumps(expected, sort_keys=True),
            "review.json proof mismatch",
        )
        if spec["guidance"]["consistent"]:
            require(
                archived["samples/shipped.csv"] == archived["samples/second.csv"],
                "consistent sample bytes differ",
            )
    patch = "".join(
        difflib.unified_diff(
            baseline.decode().splitlines(True),
            source.decode().splitlines(True),
            fromfile="a/exporter.py",
            tofile="b/exporter.py",
        )
    ).encode()
    require(patch == archived["change.patch"], "Patch mismatch")
    report = spec["report"]
    require(
        report["mode"] == "local-fork" and [b["name"] for b in report["branches"]] == ["A", "B"],
        "Unexpected execution record",
    )
    validate_proof(report["proof"], report["branches"], report["mode"], expected_base=sha(baseline))
    failed = None
    with tempfile.TemporaryDirectory(prefix="order-review-") as tmp:
        folder = Path(tmp)
        for name, data in common.items():
            (folder / name).write_bytes(data)
        for branch in report["branches"]:
            name = branch["name"]
            (attempt,) = branch["attempts"]
            winner = name == selected
            code = (APP / CANDIDATES[name]).read_bytes()
            expected_diff = "".join(
                difflib.unified_diff(
                    baseline.decode().splitlines(True),
                    code.decode().splitlines(True),
                    fromfile="a/exporter.py",
                    tofile="b/exporter.py",
                )
            )
            require(
                sha(code) == attempt["sha256"] and attempt["diff"] == expected_diff, "Candidate mismatch"
            )
            exporter = folder / "exporter.py"
            if winner:
                exporter.write_bytes(baseline)
                subprocess.run(["git", "apply", "-"], input=patch, cwd=folder, check=True)
                require(exporter.read_bytes() == source, "Patch did not reproduce selection")
            else:
                exporter.write_bytes(code)
            observed = replay(folder, scope)
            require(
                observed["viewerCode"] == 403 and set(observed["samples"]) == SAMPLES,
                "Incomplete browser replay",
            )
            require(
                all(observed[k] == attempt[k] for k in ("samples", "checks", "viewerCode")),
                "Browser evidence differs",
            )
            require(
                len(observed["checks"]) == 6
                and all(r["passed"] for r in observed["checks"]) is winner
                and attempt["passed"] is winner,
                "Unexpected eligibility",
            )
            if not winner:
                continue
            for key, text in observed["samples"].items():
                require(archived[f"samples/{key}.csv"] == text.encode(), f"{key} download differs")
            rows = list(csv.reader(io.StringIO(observed["samples"]["shipped"])))
            require(
                [r[0] for r in rows[1:]]
                == (["1101", "1103", "1105"] if scope == "matching" else ["1101", "1103"]),
                "Wrong order IDs",
            )
            if invert:
                other = replay(folder, "page" if scope == "matching" else "matching")
                failed = [r["input"] for r in other["checks"] if not r["passed"]]
                require(
                    failed == ["filter", "pagination", "format"],
                    "Negative control did not fail as expected",
                )
    return {
        "task": record["stream_id"],
        "run": spec["run_id"],
        "scope": scope,
        "selected": selected,
        "exporter_sha256": sha(source),
        "zip_sha256": sha(path.read_bytes()),
        "branches_replayed": 2,
        "selected_checks_passed": 6,
        "downloads_matched": 4,
        "inverted_failures": failed,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument(
        "--invert", action="store_true", help="Also require the selected app to fail the opposite scope"
    )
    args = parser.parse_args()
    try:
        print(json.dumps(review(args.path, args.invert), indent=2))
    except ValueError as exc:
        raise SystemExit(f"Order draft check failed. {exc}") from None
    except (OSError, LookupError, TypeError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Order draft check failed ({type(exc).__name__}).") from None
