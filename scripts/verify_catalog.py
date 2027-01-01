"""Offline review of a catalog draft. Run python3 -m scripts.verify_catalog examples/catalog/draft.zip.

Requires Python and Git only. The archive and its patch are data, never executable inputs.
"""

import argparse
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

from server import catalog_checks

LIMITS = {
    "evidence.json": 768 * 1024,  # Original and up to two candidates with JSON-escaped diffs.
    "updated.json": 34 * 1024,
    "change.patch": 70 * 1024,
    "PR.md": 32 * 1024,
    "LICENSE.txt": 4096,
}
MAX_ZIP = sum(LIMITS.values()) + 4096


def require(ok, message):
    if not ok:
        raise ValueError(message)


def members(raw):
    require(raw.startswith(b"PK\x03\x04") and raw[-22:-18] == b"PK\x05\x06", "Invalid ZIP envelope")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        require(
            len(entries) == len(LIMITS) and set(archive.namelist()) == set(LIMITS), "Unexpected paths"
        )
        for item in entries:
            require(
                item.orig_filename == item.filename
                and not item.flag_bits & 1
                and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
                and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and 0 < item.file_size <= LIMITS[item.filename],
                "Invalid ZIP member",
            )
        return {item.filename: archive.read(item) for item in entries}


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Duplicate JSON key")
    return obj


def replay(body, attempts):
    git = shutil.which("git")
    require(git is not None, "Git required")
    original = body["source"]["text"].encode()
    before = json.loads(original, object_pairs_hook=unique)
    field, rules = body["field"], body["rules"]
    path = Path(body["path"])
    require(not path.is_absolute() and all(not p.startswith(".") for p in path.parts), "Invalid target")
    require(hashlib.sha256(original).hexdigest() == body["sha256"], "Original digest mismatch")
    with tempfile.TemporaryDirectory(prefix="relay-catalog-") as tmp:
        root = Path(tmp).resolve()
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        for number, attempt in enumerate(attempts, 1):
            # Each attempt applies to the same original. An unchanged rejected proposal has no diff.
            target.write_bytes(original)
            if attempt["diff"]:
                subprocess.run(
                    [git, "apply", "--whitespace=nowarn", "-"],
                    cwd=root,
                    env={
                        "GIT_CONFIG_GLOBAL": os.devnull,
                        "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_CEILING_DIRECTORIES": str(root.parent),
                    },
                    input=attempt["diff"].encode(),
                    capture_output=True,
                    timeout=8,
                    check=True,
                )
            data = target.read_bytes()
            require(data == attempt["source"].encode(), "Applied bytes differ from recorded source")
            require(hashlib.sha256(data).hexdigest() == attempt["sha256"], "Candidate digest mismatch")
            after = json.loads(data, object_pairs_hook=unique)
            value = after[field]
            require(after == before | {field: attempt["proposal"]}, "Unexpected field changes")
            checks = {
                "changed": value != before[field],
                "required": rules["required"].strip().casefold() in value.casefold(),
                "forbidden": rules["forbidden"].strip().casefold() not in value.casefold(),
                "limit": len(value) <= rules["limit"],
            }
            passed = all(checks.values())
            require(passed == (number == len(attempts)), "Unexpected retry outcome")
            require(attempt["passed"] is passed, "Incorrect attempt outcome")
            require(
                {c["name"]: c["passed"] for c in attempt["checks"]} == checks, "Incorrect rule results"
            )


def verify(path):
    require(path.is_file() and not path.is_symlink(), "Expected a regular file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_ZIP + 1)
    require(len(raw) <= MAX_ZIP, "ZIP too large")
    files = members(raw)
    row = json.loads(files["evidence.json"].decode(), object_pairs_hook=unique)
    fingerprint = row.pop("fingerprint")
    require(set(row) == {"id", "status", "body", "result"}, "Unexpected evidence fields")
    canonical = json.dumps(
        row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    require(
        hashlib.sha256(canonical.encode()).hexdigest() == fingerprint, "Incorrect evidence fingerprint"
    )
    # Rebuild the entire export from the embedded snapshot and proposed strings before invoking Git.
    catalog_checks.verify(row)
    require(members(catalog_checks.bundle(row)) == files, "Export differs from recomputation")
    body, attempts = row["body"], row["result"]["attempts"]
    require(1 <= len(attempts) <= body["max_attempts"] <= 2, "Invalid attempt count")
    require(files["LICENSE.txt"] == body["source"]["license"].encode(), "License mismatch")
    require(files["updated.json"] == attempts[-1]["source"].encode(), "Final file mismatch")
    require(files["change.patch"] == attempts[-1]["diff"].encode(), "Final patch mismatch")
    replay(body, attempts)
    outcomes = " -> ".join("pass" if a["passed"] else "fail" for a in attempts)
    return f"{row['id']} | attempts: {len(attempts)} ({outcomes}) | {attempts[-1]['sha256']}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, metavar="draft.zip")
    try:
        summary = verify(parser.parse_args().archive)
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
    print(
        "Offline consistency only. No proof of upstream origin, model identity, billing or publication."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
