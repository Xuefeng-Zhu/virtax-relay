"""Recheck a live Software Factory draft offline with Python 3.12+, Git and Node 24.

Run python3 -BS -m scripts.verify_live draft.zip from the project directory.
No guest, network, SDK, model or database is needed.
"""

import argparse
import json
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

from scripts.verify_code_repair import MAX_ZIP, extra_probes, members, replay
from scripts.verify_repository import require, unique
from server import live_proof, repo_patch


def verify(path):
    require(path.is_file() and not path.is_symlink(), "Expected a regular PR draft")
    with path.open("rb") as f:
        raw = f.read(MAX_ZIP + 1)
    require(len(raw) <= MAX_ZIP, "Oversized draft")
    files = members(raw)
    evidence = json.loads(files["evidence.json"].decode(), object_pairs_hook=unique)
    job, report, selection = evidence["job"], evidence["report"], evidence["selection"]
    branch = selection["branch"]

    # Strict edit validation and assessment precede any Git replay or extra Node probes.
    # The original ZIP is never extracted, and all probes use validated bytes.
    rebuilt = live_proof.bundle(job, report, branch)
    require(members(rebuilt) == files, "Recomputed draft differs from the download")
    original = repo_patch.base()
    candidates = job["candidates"]
    order = sorted(candidates, key=lambda name: name == branch)
    winner = replay(original.encode(), [candidates[k] for k in order])
    require(winner == files["index.js"], "Patch replay changed the selected file")
    count = extra_probes(original, winner.decode(), {"ftn"})
    summary = [job["run_id"], report["trial"], report["point"]]
    for name, item in sorted(candidates.items()):
        checks = item["checks"]
        summary.append(f"{name} {sum(c['passed'] for c in checks)}/{len(checks)}")
    summary += [
        "2 Git replays",
        f"{count} additional probes",
        "local-pool lifecycle and cleanup consistent",
        f"selected {branch} {selection['sha256']}",
    ]
    return " | ".join(summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, metavar="draft.zip")
    try:
        summary = verify(parser.parse_args().archive)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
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
    print("Unsigned records. Live execution, owner identity, billing and publication are unverified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
