"""Independent checks on the code repair contract. No actual model call."""

import json
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from server import code_repair, repo_agent, repo_patch

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def record():
    with ZipFile(EXAMPLES / "ms/draft.zip") as z:
        baseline = json.loads(z.read("evidence.json"))
    body = baseline["body"] | dict(kind="code", max_attempts=2)
    body["examples"].append({"input": "2ftn", "expected": 2419200000})
    return body, baseline["result"]["source"]


def test_prompt_never_discloses_unneeded_values_or_carries_passing_tests(record):
    body, first = record
    before = repo_patch.base()
    target = Path("proposal")
    prompt = repo_agent._code_prompt(before, body, target)
    assert before in prompt and body["request"] in prompt
    assert "ftn" not in prompt and body["examples"][0]["input"] not in prompt
    assert body["pool_id"] not in prompt
    changed = body | {"examples": [], "max_attempts": 3, "pool_id": "private-sentinel"}
    assert repo_agent._code_prompt(before, changed, target) == prompt
    feedback = code_repair.assess(body, first)
    feedback["agent"] = {"usage": "do-not-disclose"}
    for c in feedback["checks"]:
        c["private"] = "hidden-metadata"
        if c["passed"]:
            c["input"] = "unrelated-passing-input"
    repair = repo_agent._code_prompt(before, body, target, feedback)
    assert first in repair and "2ftn" in repair and "2419200000" in repair
    assert all(
        word not in repair for word in ("do-not-disclose", "hidden-metadata", "unrelated-passing-input")
    )


@pytest.mark.parametrize("alias", ["ftn", "fnt", "fnite"])
def test_allowed_alias_is_tested_case_insensitively_and_only_if_requested(record, alias):
    body, first = record
    body["examples"][-1]["input"] = "2" + alias.upper()
    failed = code_repair.assess(body, first)
    assert not failed["passed"]
    assert any(not c["passed"] and c["group"] == "Independent" for c in failed["checks"])
    repaired = first.replace("|fn|", f"|fn|{alias}|").replace(
        "    case 'fn':", f"    case 'fn':\n    case '{alias}':"
    )
    assert code_repair.assess(body, repaired)["passed"]
    with pytest.raises(ValueError):
        code_repair.assess(body | {"examples": body["examples"][:-1]}, repaired)


def test_ineligible_candidate_never_enters_node(record, monkeypatch):
    body, first = record
    execute = Mock(side_effect=AssertionError("Invalid patch reached execution"))
    monkeypatch.setattr(repo_patch, "_execute", execute)
    for source in [
        first.replace("|fn|", "|fn|other|"),
        first.replace("case 'fn':", "case 'fnt':"),
        first + "\n",
    ]:
        with pytest.raises(ValueError):
            code_repair.assess(body, source)
    execute.assert_not_called()


def test_previous_result_must_be_failed_and_be_within_attempt_limit(record, monkeypatch):
    body, _ = record
    call = Mock(side_effect=AssertionError("Unexpected call"))
    monkeypatch.setattr(repo_agent.subprocess, "run", call)
    for row in [dict(number=1, passed=True), dict(number=2, passed=False)]:
        with pytest.raises(ValueError):
            repo_agent.generate(body, row)
    call.assert_not_called()


def test_downloaded_run_replays_and_only_exports_its_verified_final_patch():
    import hashlib

    from scripts.verify_code_repair import verify

    archive = EXAMPLES / "ms-repair/draft.zip"
    sha = "a591c5282b41f38a1d51f683a0771078b2f79a126796c373b23c784b498fcc5e"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == sha
    with ZipFile(archive) as z:
        row = json.loads(z.read("evidence.json"))
        a, b = row["result"]["attempts"]
        assert a["passed"] is False and b["passed"] is True
        assert a["diff"] != b["diff"] == z.read("change.patch").decode()
        assert z.read("index.js").decode() == b["source"]
        for attempt, expected in [(a, None), (b, 2419200000)]:
            [case] = [c for c in attempt["checks"] if c["input"] == "2ftn"]
            assert case["after"] == expected
    assert code_repair.bundle(row) == archive.read_bytes()
    report = verify(archive)
    assert all(item in report for item in ("fail -> pass", "48/56", "56/56", "20 additional probes"))


@pytest.mark.parametrize(
    "mutation", ["earlier_pass", "feedback", "wrong_draft", "extra_file", "over_budget", "alias"]
)
def test_download_rejects_unsubstantiated_repair_claims(tmp_path, mutation):
    from scripts.verify_code_repair import verify

    with ZipFile(EXAMPLES / "ms-repair/draft.zip") as z:
        files = {n: z.read(n) for n in z.namelist()}
    row = json.loads(files["evidence.json"])
    first, final = row["result"]["attempts"]
    if mutation == "earlier_pass":
        first["passed"] = True
    if mutation == "feedback":
        next(c for c in first["checks"] if c["input"] == "2ftn")["after"] = 2419200000
    if mutation == "wrong_draft":
        files["change.patch"] = first["diff"].encode()
    if mutation == "extra_file":
        files["unlisted.txt"] = b"unlisted"
    if mutation == "over_budget":
        row["body"]["max_attempts"] = 1
    if mutation == "alias":
        row["body"]["examples"][-1]["input"] = "2fnt"
    files["evidence.json"] = json.dumps(row, sort_keys=True, indent=2).encode()
    archive = tmp_path / "mutated.zip"
    with ZipFile(archive, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    with pytest.raises(ValueError):
        verify(archive)
