"""Replay a vercel/ms repair draft offline with Python 3.10+, Git and Node.js 24.

Run from the repository root with python3 -BS -m scripts.verify_code_repair path-to-draft.zip.
The tests establish artifact consistency and behavior. The records are unsigned.
"""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

from scripts.verify_repository import FIXTURE, LIMITS, PINS, REVISION, require, unique
from server import repo_patch

# Three complete attempts may exceed the single-shot evidence limit.
SIZES = {**LIMITS, "evidence.json": 192 * 1024, "PR.md": 32 * 1024}
MAX_ZIP = sum(SIZES.values()) + 4096
ALIASES = ("ftn", "fnt", "fnite")
EXAMPLE = re.compile(r"-?[0-9]{1,3}(?:\.[0-9]{1,2})? ?(fortnights?|fn|ftn|fnt|fnite)", re.ASCII | re.I)


def members(raw):
    require(raw.startswith(b"PK\x03\x04") and raw[-22:-18] == b"PK\x05\x06", "Invalid ZIP envelope")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        require(len(entries) == len(SIZES) and set(archive.namelist()) == set(SIZES), "Unexpected files")
        for entry in entries:
            require(
                entry.orig_filename == entry.filename
                and not entry.flag_bits & 1
                and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and 0 < entry.file_size <= SIZES[entry.filename],
                "Invalid ZIP member",
            )
        return {entry.filename: archive.read(entry) for entry in entries}


def check_record(row):
    require(
        set(row) == {"id", "status", "body", "result"}
        and re.fullmatch(r"ra_[0-9a-f]{32}", row["id"])
        and row["status"] == "verified",
        "Expected a verified run",
    )
    body = row["body"]
    require(
        body.get("kind") == "code"
        and body["repo"] == "vercel/ms"
        and body["revision"] == REVISION
        and re.fullmatch(r"[A-Za-z0-9 ,.\-]{20,200}", body["request"])
        and "fortnight" in body["request"].lower()
        and re.search(r"\bfn\b", body["request"].lower())
        and all(len(word) <= 18 for word in body["request"].split())
        and body["consent"] is True
        and body["pool_id"] in ("linux", "cluster")
        and type(body["pool_generation"]) is int
        and 0 < body["pool_generation"] < 2**31
        and type(body["max_attempts"]) is int
        and 1 <= body["max_attempts"] <= 3,
        "Invalid code repair scope",
    )
    examples = body["examples"]
    require(
        type(examples) is list
        and 2 <= len(examples) <= 5
        and len({e["input"].lower() for e in examples}) == len(examples),
        "Expected 2 to 5 distinct examples",
    )
    aliases = set()
    for example in examples:
        match = EXAMPLE.fullmatch(example["input"])
        require(
            match and type(example["expected"]) is int and abs(example["expected"]) <= 2_000_000_000_000,
            "Invalid requested example",
        )
        if match[1].lower() in ALIASES:
            aliases.add(match[1].lower())
    require(len(aliases) <= 1, "Conflicting aliases")
    result = row["result"]
    attempts = result["attempts"]
    require(
        result["passed"] is True
        and type(attempts) is list
        and 1 <= len(attempts) <= body["max_attempts"],
        "Invalid attempt count or verdict",
    )
    seen = set()
    for number, item in enumerate(attempts, 1):
        require(
            type(item["number"]) is int
            and item["number"] == number
            and item["passed"] is (number == len(attempts))
            and item["base_sha256"] == PINS["index.js"]
            and hashlib.sha256(item["source"].encode()).hexdigest() == item["sha256"]
            and item["sha256"] not in seen,
            "Invalid attempt order, verdict or source",
        )
        seen.add(item["sha256"])
    return attempts, aliases


def extra_probes(original, final, aliases):
    # Three fractional digits are outside the user example grammar.
    units = ("fn", "fortnight", "fortnights", *ALIASES)
    cases = []
    for unit in units:
        enabled = unit not in ALIASES or unit in aliases
        cases.append(("-0.375" + unit.upper(), None, -453600000 if enabled else None))
        cases.append(("2.625 " + unit, None, 3175200000 if enabled else None))
        cases.append(("4" + unit + ".", None, None))
    cases.extend([("1.25 hrs", 4500000, 4500000), ("-0.25w", -151200000, -151200000)])
    tests = [{"kind": "parse", "input": value, "long": False} for value, _, _ in cases]
    for number, source in enumerate((original, final), 1):
        values = repo_patch._execute(source, tests)
        require(values == [case[number] for case in cases], "Independent unit probe failed")
    return len(cases)


def replay(original, attempts):
    git = shutil.which("git")
    require(git, "Git is required")
    with tempfile.TemporaryDirectory(prefix="relay-repair-") as tmp:
        work = Path(tmp).resolve()
        index = work / "index.js"
        for item in attempts:
            # Each diff must apply directly to the same upstream revision.
            index.write_bytes(original)
            patch = repo_patch._unified_diff(original.decode(), item["source"])
            require(patch and patch == item["diff"], "Invalid patch")
            subprocess.run(
                [git, "apply", "--whitespace=error", "-"],
                input=patch.encode(),
                cwd=work,
                env={
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CEILING_DIRECTORIES": str(work.parent),
                },
                check=True,
                timeout=8,
                capture_output=True,
            )
            require(index.read_bytes() == item["source"].encode(), "Patch replay changed the source")
        return index.read_bytes()


def verify(path):
    from server import code_repair

    require(path.is_file() and not path.is_symlink(), "Expected a regular file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_ZIP + 1)
    require(len(raw) <= MAX_ZIP, "ZIP too large")
    files = members(raw)
    fixture = {}
    for name, sha in PINS.items():
        target = FIXTURE / name
        require(target.is_file() and not target.is_symlink(), "Missing fixture")
        fixture[name] = target.read_bytes()
        require(hashlib.sha256(fixture[name]).hexdigest() == sha, "Upstream digest mismatch")
    require(files["license.md"] == fixture["license.md"], "License mismatch")
    row = json.loads(files["evidence.json"].decode(), object_pairs_hook=unique)
    attempts, aliases = check_record(row)
    # The service validates the two permitted syntax edits before running Node.
    # Never pass unchecked archive text to Git or to the extra test harness.
    require(members(code_repair.bundle(row)) == files, "Export differs from recomputed evidence")
    original = fixture["index.js"]
    final = replay(original, attempts)
    require(final == files["index.js"], "Final source mismatch")
    require(files["change.patch"] == attempts[-1]["diff"].encode(), "Final patch mismatch")
    count = extra_probes(original.decode(), final.decode(), aliases)
    verdicts = " -> ".join("pass" if item["passed"] else "fail" for item in attempts)
    summary = [row["id"], verdicts]
    for item in attempts:
        checks = item["checks"]
        passed = sum(check["passed"] is True for check in checks)
        require(bool(checks) and (passed == len(checks)) == item["passed"], "Inconsistent verdict")
        summary.append(f"attempt {item['number']} {passed}/{len(checks)} checks {item['sha256']}")
    summary.append(f"{count} additional probes on original and final")
    return " | ".join(summary)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path, metavar="draft.zip")
    try:
        summary = verify(cli.parse_args().archive)
    except (
        OSError,
        ValueError,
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
    print("Offline checks do not attest to model identity, usage, billing or publication.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
