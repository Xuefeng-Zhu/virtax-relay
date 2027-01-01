"""Offline consistency and negative controls for the browser-exported PR draft."""

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from scripts import verify_workstream as verification

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "examples/workstream/draft.zip"


def run_cli(path):
    return subprocess.run(
        [sys.executable, "-BS", "-m", "scripts.verify_workstream", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=40,
        check=False,
    )


def test_download_verifies_without_site_packages_or_service():
    files, row = verification.read_record(ARCHIVE)
    run = run_cli(ARCHIVE)
    assert run.returncode == 0 and run.stderr == "", run.stderr
    assert run.stdout.startswith("PASS " + row["id"])
    assert "local-fork" in run.stdout and "3 Git replays" in run.stdout
    assert "20 additional probes" in run.stdout and "Unsigned local replay" in run.stdout
    assert verification.sha(files["index.js"]) in run.stdout


@pytest.mark.parametrize(
    "change",
    [
        "examples",
        "grant",
        "dependency",
        "reviewer",
        "event_order",
        "run",
        "refund",
        "reservation",
        "reordered",
        "extra_repair",
        "feedback",
        "unearned_pass",
        "failed_choice",
        "cold_marker",
        "reused_nonce",
        "sequence",
        "same_process",
        "changed_witness",
        "extra_claim",
        "misleading_reason",
        "native_label",
        "missing_failures",
        "unlisted_file",
        "wrong_patch",
        "wrong_license",
        "wrong_source",
    ],
)
def test_inconsistent_download_rejected(tmp_path, change):
    files, row = verification.read_record(ARCHIVE)
    v = row["version"]
    a, b = [branch["attempts"] for branch in v["report"]["branches"]]
    proof = v["report"]["proof"]
    if change == "examples":
        v["examples"][0]["expected"] += 1
    elif change == "grant":
        v["pool_generation"] += 1
    elif change == "dependency":
        v["tasks"]["B2"] = ["prepare"]
    elif change == "reviewer":
        v["approved_by"] = "atlas-operator"
    elif change == "event_order":
        v["events"][1], v["events"][2] = v["events"][2], v["events"][1]
    elif change == "run":
        v["run_id"] = "wr_" + "a" * 32
    elif change == "refund":
        v["spent"] -= 1
    elif change == "reservation":
        v["reservations"][-1] = ["B", 1]
    elif change == "reordered":
        v["report"]["branches"].reverse()
    elif change == "extra_repair":
        b.append(b[1])
    elif change == "feedback":
        next(c for c in b[0]["checks"] if c["input"] == "2ftn")["after"] = 2419200000
    elif change == "unearned_pass":
        a[0]["passed"] = True
    elif change == "failed_choice":
        v["selection"]["sha256"] = b[0]["sha256"]
    elif change == "cold_marker":
        proof["cold_marker"] = proof["marker"]
    elif change == "reused_nonce":
        proof["branches"][0]["nonce"] = proof["observations"][0]["nonce"]
    elif change == "sequence":
        proof["observations"].reverse()
    elif change == "same_process":
        proof["branches"][0]["pid"] = proof["branches"][1]["pid"]
    elif change == "changed_witness":
        proof["observations"][0]["opening"] = "0" * 64
    elif change == "extra_claim":
        proof["native"] = True
    elif change == "misleading_reason":
        v["report"]["reason"] = "A passed"
    elif change == "native_label":
        v["report"]["mode"] = "virtax"
    elif change == "missing_failures":
        row["failures"].pop()
    elif change == "unlisted_file":
        files["leftover.txt"] = b"not requested"
    elif change == "wrong_patch":
        files["change.patch"] = a[0]["diff"].encode()
    elif change == "wrong_license":
        files["license.md"] = b"modified"
    elif change == "wrong_source":
        files["index.js"] += b"\n"
    else:
        raise AssertionError(change)
    files["evidence.json"] = verification.canon(row)
    path = tmp_path / "draft.zip"
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    with pytest.raises(ValueError):
        verification.verify(path)


def test_single_read_handoff_detects_changed_memory():
    files, row = verification.read_record(ARCHIVE)
    row["version"]["examples"].pop()
    with pytest.raises(ValueError, match="differs from the supplied download"):
        verification.verify_record(files, row)


def test_cli_rejects_duplicate_json_fields(tmp_path):
    files, row = verification.read_record(ARCHIVE)
    files["evidence.json"] = (
        b'{"id":' + json.dumps(row["id"]).encode() + b"," + files["evidence.json"][1:]
    )
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    run = run_cli(archive)
    assert run.returncode == 1 and run.stdout == ""
    assert "FAIL Duplicate JSON field" in run.stderr
