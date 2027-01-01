"""Recheck a downloaded Relay PR draft offline. Requires Python 3.10+, Git and Node.js 24.

Run from the repository root with python3 -m scripts.verify_repository path-to-PR.zip.
This verifies the patch and reported behavior, not who produced it or its billing.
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

from server import repo_patch

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/ms"
REVISION = "1c6264b795492e8fdecbc82cb8802fcfbfc08d26"
PINS = {
    "index.js": "e5f0b6a946a9b2b356a28557728410717df54ea2f599edb619f9839df6b7b0e9",
    "license.md": "1662fae9b5314d11cf51284e2dcd1f006a354f7343f08712a730fcff9a359801",
    "package.json": "1a6b4d9739790c0b94ab96c8cc0507e281c164c311ff4fbf5e57fb8d26290b40",
}
LIMITS = {
    "PR.md": 16384,
    "evidence.json": 65536,
    "change.patch": 16384,
    "index.js": 8192,
    "license.md": 2048,
}
MAX_ZIP = 128 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "Duplicate JSON field")
    return data


def members(raw):
    require(raw.startswith(b"PK\x03\x04") and raw[-22:-18] == b"PK\x05\x06", "Unexpected ZIP envelope")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files = archive.infolist()
        require(
            len(files) == len(LIMITS) and set(archive.namelist()) == set(LIMITS), "Unexpected ZIP paths"
        )
        for f in files:
            require(
                f.orig_filename == f.filename
                and not f.flag_bits & 1
                and stat.S_IFMT(f.external_attr >> 16) in (0, stat.S_IFREG)
                and f.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and 0 < f.file_size <= LIMITS[f.filename],
                "Invalid ZIP member type or size",
            )
        # Never extract names from the archive onto disk.
        return {f.filename: archive.read(f) for f in files}


def check_record(row):
    require(row["status"] == "verified" and re.fullmatch(r"ra_[0-9a-f]{32}", row["id"]), "Invalid run")
    body, agent = row["body"], row["result"]["agent"]
    request = body["request"]
    require(
        body["repo"] == "vercel/ms"
        and body["revision"] == REVISION
        and body["consent"] is True
        and body["pool_id"] in ("linux", "cluster")
        and type(body["pool_generation"]) is int
        and 0 < body["pool_generation"] < 2**31
        and re.fullmatch(r"[A-Za-z0-9 ,.\-]{20,200}", request)
        and "fortnight" in request.lower()
        and re.search(r"\bfn\b", request.lower())
        and all(len(word) <= 18 for word in request.split()),
        "Invalid repository brief",
    )
    examples = body["examples"]
    require(
        2 <= len(examples) <= 5 and len({x["input"].casefold() for x in examples}) == len(examples),
        "Expected two to five distinct examples",
    )
    for example in examples:
        require(
            re.fullmatch(
                r"-?[0-9]{1,3}(?:\.[0-9]{1,2})? ?(?:fortnights?|fn)", example["input"], re.I | re.ASCII
            )
            and type(example["expected"]) is int
            and abs(example["expected"]) <= 2_000_000_000_000,
            "Invalid requested example",
        )
    usage = agent["usage"]
    require(
        agent["model"] == repo_patch.MODEL
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?", agent["version"])
        and type(agent["cost_usd"]) in (int, float)
        and agent["cost_usd"] == 0
        and type(agent["steps"]) is int
        and agent["steps"] > 0
        and type(agent["elapsed_ms"]) is int
        and agent["elapsed_ms"] >= 0
        and isinstance(usage, dict)
        and usage.keys() <= {"input_tokens", "output_tokens", "cached_input_tokens", "total_tokens"}
        and all(type(v) in (int, float) and v >= 0 and int(v) == v for v in usage.values()),
        "Invalid recorded agent metadata",
    )


# Extra fixed probes, independent of the examples and the service's test vectors.
PROBE = """const ms = require('./index.js');
console.log(JSON.stringify([
  ms('-2.75FN'), ms('0.125 ForTnigHt'), ms('4fortnights'), ms('0fn'),
  ms('4fn.'), ms('4fortnightly'), ms('-0.25w'), ms('1.25 hrs'),
  ms(259200000), ms(-259200000, {long:true})
]));"""
UNCHANGED = [None, None, -151200000, 4500000, "3d", "-3 days"]


def probe(index, changed):
    node = shutil.which("node")
    require(node is not None, "Node.js 24 is required")
    result = subprocess.run(
        [
            node,
            "--permission",
            "--no-addons",
            "--disallow-code-generation-from-strings",
            f"--allow-fs-read={index}",
            "-e",
            PROBE,
        ],
        cwd=index.parent,
        env={},
        timeout=8,
        capture_output=True,
        check=True,
    )
    new = [-3326400000, 151200000, 4838400000, 0] if changed else [None] * 4
    require(json.loads(result.stdout) == new + UNCHANGED, "Independent behavior check failed")


def verify(path):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_ZIP,
        "Expected a regular PR ZIP up to 128 KiB",
    )
    with path.open("rb") as stream:
        raw = stream.read(MAX_ZIP + 1)
    require(len(raw) <= MAX_ZIP, "ZIP too large")
    files = members(raw)
    fixture = {}
    for name, digest in PINS.items():
        file = FIXTURE / name
        require(file.is_file() and not file.is_symlink(), "Missing pinned fixture")
        fixture[name] = file.read_bytes()
        require(hashlib.sha256(fixture[name]).hexdigest() == digest, "Fixture digest mismatch")
    require(files["license.md"] == fixture["license.md"], "License mismatch")
    row = json.loads(files["evidence.json"].decode("utf-8"), object_pairs_hook=unique)
    check_record(row)
    result = row["result"]
    source = files["index.js"]
    require(
        result["source"].encode() == source
        and result["sha256"] == hashlib.sha256(source).hexdigest()
        and result["base_sha256"] == PINS["index.js"],
        "Source or SHA-256 mismatch",
    )

    # The trusted service rejects edits outside its two insertion sites before launching Node.
    # Only its recomputed diff may reach Git. Never execute PR text or a command from the ZIP.
    actual = repo_patch.assess(row["body"], source.decode("utf-8"))
    require(actual["passed"] is True and len(actual["checks"]) >= 15, "Candidate failed verification")
    rebuilt = repo_patch.bundle({**row, "result": {**actual, "agent": result["agent"]}})
    require(members(rebuilt) == files, "PR, patch or evidence differs from recomputation")

    git = shutil.which("git")
    require(git is not None, "Git is required")
    with tempfile.TemporaryDirectory(prefix="relay-draft-") as tmp:
        work = Path(tmp).resolve()
        index = work / "index.js"
        index.write_bytes(fixture["index.js"])
        probe(index, False)
        subprocess.run(
            [git, "apply", "--whitespace=error", "-"],
            input=actual["diff"].encode(),
            env={
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CEILING_DIRECTORIES": str(work.parent),
            },
            cwd=work,
            timeout=8,
            check=True,
            capture_output=True,
        )
        require(index.read_bytes() == source, "Applied patch differs from downloaded source")
        probe(index, True)
    return f"{row['id']} | {len(actual['checks'])} recorded checks | 10 additional probes | {actual['sha256']}"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path, metavar="PR.zip")
    args = cli.parse_args()
    try:
        summary = verify(args.archive)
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
    print("Offline patch and behavior only. Model identity, cost and publication are not attested.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
