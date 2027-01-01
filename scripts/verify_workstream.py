"""Replay an exported local workstream with Python 3.12+, Node.js 24 and Git.

Run python3 -BS -m scripts.verify_workstream examples/workstream/draft.zip.
Checks unsigned records for consistency. Never dispatches a worker or model.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import zipfile
import zlib
from datetime import datetime, timedelta
from pathlib import Path

from scripts.verify_code_repair import MAX_ZIP, extra_probes, members, replay
from scripts.verify_repository import FIXTURE, PINS, REVISION, require, unique
from server import line_runtime
from server.task_requirement import validate_requirement

PROPOSALS = {
    "ms": "5a5cb0507b901c7613c62f040112596aa5140604b5c3963588a9b48ba5744ed6",
    "ms-repair": "a591c5282b41f38a1d51f683a0771078b2f79a126796c373b23c784b498fcc5e",
}
# Only B2 in the current pinned library supports the mandatory 2ftn example.
TASKS = {
    "review": [],
    "prepare": ["review"],
    "A1": ["prepare"],
    "B1": ["prepare"],
    "B2": ["B1"],
    "select": ["A1", "B2"],
    "draft": ["select"],
}
RESERVATIONS = [["A", 1], ["B", 1], ["B", 2]]
# Keep the replay contract independent of the API and database dependencies.
BLUEPRINTS = {
    "feature": "Feature Development",
    "bug": "Bug Fix",
    "ui": "UI Improvement",
    "maintenance": "Code Maintenance",
}
STAGES = [
    {"name": "plan", "gate": "approved_plan_before_explicit_start"},
    {"name": "implement", "gate": "implementation"},
    {"name": "validate", "gate": "required_independent_validation"},
    {"name": "repair", "gate": "bounded_repair_or_stop_on_uncertain"},
    {"name": "select", "gate": "human_selection"},
    {"name": "publish", "gate": "separate_explicit_publication_decision"},
]
FACTORY_FIELDS = {"factory", "github", "request"}


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read_record(path):
    require(path.is_file() and not path.is_symlink(), "Expected a regular draft file")
    with path.open("rb") as f:
        raw = f.read(MAX_ZIP + 1)
    return decode_record(raw)


def decode_record(raw):
    require(len(raw) <= MAX_ZIP, "Oversized draft")
    files = members(raw)
    row = json.loads(files["evidence.json"].decode(), object_pairs_hook=unique)
    require(type(row) is dict and set(row) == {"id", "version", "failures"}, "Unexpected evidence")
    require(canon(row) == files["evidence.json"], "Noncanonical evidence")
    return files, row


def review_digest(v):
    payload = {k: v[k] for k in ("number", "examples", "repair", "pool_id", "pool_generation")}
    payload.update({k: v[k] for k in FACTORY_FIELDS if k in v})
    if "requirement" in v:
        payload["requirement"] = validate_requirement(v["requirement"])
    payload.update(
        revision="vibe5-flash-recorded-public-patches@" + REVISION,
        proposals=list(PROPOSALS.values()),
        tasks=TASKS,
    )
    return sha(canon(payload))


def check_blueprint(v):
    spec = v.get("factory")
    require(isinstance(spec, dict) and "requirement" not in v, "Expected a replay blueprint")
    code = spec.get("code")
    version = spec.get("version")
    minutes = spec.get("minutes")
    require(
        isinstance(code, str) and code in BLUEPRINTS
        and type(version) is int and version > 0
        and type(minutes) is int and minutes in (5, 10, 15)
        and v["pool_id"] in ("linux", "cluster"),
        "Invalid replay blueprint",
    )
    # A selected B2 in this verifier always used exactly one repair.
    expected = {
        "code": code, "name": BLUEPRINTS[code], "version": version, "mode": "replay",
        "pool": v["pool_id"], "minutes": minutes, "repairs": 1, "budget": 3,
        "failure": "repair_once", "stages": STAGES,
    }
    expected["digest"] = sha(canon(expected))
    require(canon(spec) == canon(expected), "Replay blueprint differs from the approved plan")
    if v.get("request") is not None:
        validate_requirement(v["request"])
    if "github" not in v:
        return
    gh = v["github"]
    require(
        isinstance(gh, dict)
        and set(gh) == {
            "repo", "repo_id", "installation", "mode", "default_branch", "epoch",
            "revoked", "base", "revision", "issue",
        }
        and gh["mode"] == "simulation" and gh["revoked"] is False
        and gh["revision"] == REVISION and gh["base"] == gh["default_branch"]
        and isinstance(gh["base"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,254}", gh["base"])
        and ".." not in gh["base"] and "//" not in gh["base"] and not gh["base"].endswith(("/", ".lock"))
        and isinstance(gh["repo"], str) and gh["repo"]
        and all(type(gh[k]) is int and gh[k] > 0 for k in ("repo_id", "installation"))
        and type(gh["epoch"]) is int and gh["epoch"] >= 0,
        "Invalid simulated GitHub binding",
    )
    issue = gh["issue"]
    if issue is not None:
        require(
            isinstance(issue, dict) and set(issue) == {"number", "issue_id", "title", "body"}
            and all(type(issue[k]) is int and issue[k] > 0 for k in ("number", "issue_id"))
            and isinstance(issue["title"], str) and isinstance(issue["body"], str),
            "Invalid linked issue",
        )


def check_ledger(row):
    v = row["version"]
    scheduled = v.get("engine") == "fleet"
    require(
        set(v)
        == {
            "number",
            "examples",
            "repair",
            "tasks",
            "pool_id",
            "pool_generation",
            "digest",
            "stage",
            "approved_by",
            "run_id",
            "report",
            "selection",
            "events",
            "budget",
            "spent",
            "reservations",
        }
        | ({"engine"} if scheduled else set())
        | ({"requirement"} if "requirement" in v else set())
        | (FACTORY_FIELDS & v.keys()),
        "Unexpected version fields",
    )
    require(
        re.fullmatch(r"ws_[0-9a-f]{32}", row["id"])
        and re.fullmatch(r"wr_[0-9a-f]{32}", v["run_id"])
        and type(v["number"]) is int
        and v["number"] > 0
        and v["stage"] == "selected"
        and v["approved_by"] in ("atlas-owner", "cedar-owner")
        and v["report"]["mode"] == "local-fork",
        "Expected an owner-approved, selected local workstream",
    )
    line_runtime.validate_spec(v)
    require(v["repair"] is True and v["tasks"] == TASKS, "Unexpected task dependencies")
    if FACTORY_FIELDS & v.keys():
        check_blueprint(v)
    require(v["digest"] == review_digest(v), "Reviewed specification changed")
    require(
        canon([v["budget"], v["spent"], v["reservations"]]) == canon([3, 3, RESERVATIONS]),
        "Candidate reservations differ from the approval",
    )
    expected = [
        {"kind": "created" if v["number"] == 1 else "revised"},
        {"kind": "approved"},
        *([{"kind": "queued", "run_id": v["run_id"]}] if scheduled else []),
        {"kind": "run_claimed", "run_id": v["run_id"]},
        *[{"kind": "reserved", "branch": b, "attempt": i} for b, i in RESERVATIONS],
        {"kind": "tested"},
        {"kind": "selected", "branch": "B"},
    ]
    events = v["events"]
    require(
        canon([{k: val for k, val in e.items() if k != "at"} for e in events]) == canon(expected),
        "Event order or recorded decision differs from the plan",
    )
    times = [datetime.fromisoformat(e["at"]) for e in events]
    require(all(t.utcoffset() == timedelta(0) for t in times) and times == sorted(times), "Event times")


def pinned_proposals():
    sources = []
    for name, pin in PROPOSALS.items():
        archive = FIXTURE.parents[1] / "examples" / name / "draft.zip"
        require(archive.is_file() and not archive.is_symlink(), "Missing proposal archive")
        raw = archive.read_bytes()
        require(sha(raw) == pin, "Recorded proposal archive changed")
        row = json.loads(members(raw)["evidence.json"], object_pairs_hook=unique)
        require(row["body"]["revision"] == REVISION, "Proposal base mismatch")
        result = row["result"]
        sources.extend([result] if name == "ms" else result["attempts"])
    require(len(sources) == 3, "Expected two initial proposals and one correction")
    return sources


def failures(item):
    return sorted(
        canon([c["input"], c["expected"], c["after"]]) for c in item["checks"] if c["passed"] is False
    )


def check_readbacks(report, saved):
    require(set(report) == {"mode", "branches", "proof", "reason"}, "Unexpected report fields")
    require(
        report["reason"] == "Recorded proposals · A failed; B1 failed on exactly the archived "
        "failure set; single bounded correction B2 passed",
        "Report summary differs from the verified outcomes",
    )
    proof = report["proof"]
    require(
        set(proof)
        == {"marker", "cold_marker", "base_sha256", "elapsed_ms", "isolated", "branches", "observations"}
        and proof["base_sha256"] == PINS["index.js"]
        and proof["marker"] != proof["cold_marker"]
        and proof["isolated"] is True,
        "Fork and cold readback must differ",
    )
    final = proof["branches"]
    observations = proof["observations"]
    require(
        [[o["name"], o["seq"]] for o in observations] == RESERVATIONS
        and [o["sha256"] for o in observations] == [s["sha256"] for s in saved],
        "Observed candidates differ from the reserved drafts",
    )
    readings = observations + final
    expected_keys = {"name", "seq", "pid", "sha256", "opening", "nonce", "marker"}
    require(
        all(
            set(o) == expected_keys
            and type(o["pid"]) is int
            and o["pid"] > 0
            and type(o["seq"]) is int
            and sha(o["opening"].encode()) == o["marker"]
            for o in readings
        )
        and len({o["nonce"] for o in readings}) == len(readings),
        "Incomplete readback or reused challenge",
    )
    by_name = {o["name"]: o for o in final}
    require(
        set(by_name) == {"A", "B", "cold"}
        and len(final) == len({o["pid"] for o in final}) == 3
        and by_name["cold"]["seq"] == 0
        and by_name["cold"]["sha256"] == PINS["index.js"]
        and by_name["cold"]["marker"] == proof["cold_marker"],
        "Missing independent cold process",
    )
    for item in observations:
        require(
            item["marker"] == proof["marker"]
            and item["pid"] == by_name[item["name"]]["pid"]
            and item["opening"] == by_name[item["name"]]["opening"],
            "Process witness changed",
        )
    for item in [observations[0], observations[-1]]:
        last = by_name[item["name"]]
        require(
            last["seq"] == item["seq"] and last["sha256"] == item["sha256"],
            "Final readback differs from the last observed draft",
        )


def verify(path):
    return verify_record(*read_record(path))


def verify_record(files, row):
    """Verify the in-memory contents from read_record without reopening the download."""
    require(canon(row) == files["evidence.json"], "Record differs from the supplied download")
    check_ledger(row)
    v = row["version"]
    for name, pin in PINS.items():
        file = FIXTURE / name
        require(
            file.is_file() and not file.is_symlink() and sha(file.read_bytes()) == pin, "Base mismatch"
        )
    original = (FIXTURE / "index.js").read_bytes()
    saved = pinned_proposals()
    check_readbacks(v["report"], saved)
    branches = v["report"]["branches"]
    require([b["name"] for b in branches] == ["A", "B"], "Branch identities changed")
    require([len(b["attempts"]) for b in branches] == [1, 2], "Unexpected candidate count")
    attempts = [item for branch in branches for item in branch["attempts"]]
    require(canon([a["passed"] for a in attempts]) == canon([False, False, True]), "Invalid verdicts")
    require(failures(attempts[1]) == failures(saved[1]), "Correction used different feedback")
    require(v["selection"] == {"branch": "B", "sha256": saved[2]["sha256"]}, "Wrong winner")

    # Regenerate the checks with the pinned archive inputs, including the failed drafts.
    # Never execute source text supplied by the downloaded ZIP.
    require(members(line_runtime.bundle(row["id"], v)) == files, "Recomputed draft contents differ")
    summary = [row["id"], f"spec v{v['number']}", "local-fork"]
    for attempt, source, (branch, number) in zip(attempts, saved, RESERVATIONS, strict=True):
        require(sha(source["source"].encode()) == attempt["sha256"], "Attempt source mismatch")
        checks = attempt["checks"]
        summary.append(f"{branch}{number} {sum(c['passed'] for c in checks)}/{len(checks)}")
    # Git starts from the identical baseline on each application, including B2.
    winner = replay(
        original, [dict(a, source=s["source"]) for a, s in zip(attempts, saved, strict=True)]
    )
    require(winner == files["index.js"] and sha(winner) == v["selection"]["sha256"], "Winner mismatch")
    require(files["change.patch"] == attempts[2]["diff"].encode(), "Selected diff mismatch")
    count = extra_probes(original.decode(), winner.decode(), {"ftn"})
    return " | ".join([*summary, "3 Git replays", f"{count} additional probes", sha(winner)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, metavar="draft.zip")
    try:
        summary = verify(parser.parse_args().archive)
    except (
        OSError,
        ValueError,
        IndexError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        RuntimeError,
        EOFError,
        zipfile.BadZipFile,
        zlib.error,
        subprocess.SubprocessError,
    ) as exc:
        print("FAIL", str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        return 1
    print("PASS", summary)
    print(
        "Unsigned local replay. Identity, actual process history, billing and publication are unverified."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
