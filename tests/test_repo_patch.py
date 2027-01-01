"""Independent offline checks on the real exported patch. No cloud provider calls."""

import hashlib
import json
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.verify_repository import verify
from server import repo_agent, repo_patch

ARCHIVE = Path(__file__).resolve().parents[1] / "examples/ms/draft.zip"


@pytest.fixture
def record():
    with zipfile.ZipFile(ARCHIVE) as draft:
        return json.loads(draft.read("evidence.json"))


def test_original_download_reproduces_in_an_empty_directory(record):
    assert hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() == (
        "5a5cb0507b901c7613c62f040112596aa5140604b5c3963588a9b48ba5744ed6"
    )
    assert record["id"] in verify(ARCHIVE)
    assert (
        record["result"]["sha256"] == "76634e8f1c7cd80270cb034e297bc012f1afea9da39874be7181f3b209edc0b7"
    )
    assert [c["before"] for c in record["result"]["checks"][:2]] == [None, None]
    assert [c["after"] for c in record["result"]["checks"][:2]] == [2419200000, -604800000]


def test_same_patch_fails_a_different_requirement(record):
    record["body"]["examples"][1]["expected"] = 1
    result = repo_patch.assess(record["body"], record["result"]["source"])
    assert not result["passed"]
    assert [c["input"] for c in result["checks"] if not c["passed"]] == ["-0.5fn"]
    with pytest.raises(ValueError):
        repo_patch.bundle(record)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("return n * 14 * d;", "return n + d;"),
        ("case 'fn':", "case 'fx':"),
        ("fortnights?|fn|", "fortnights?|fn|f|"),
        ("var w = d * 7;", "var w = d * 8;"),
        ("function fmtLong(ms)", "function fmtLong(n)"),
        ("var y =", " " * 8193),
    ],
)
def test_out_of_scope_edits_never_reach_node(record, monkeypatch, old, new):
    sentinel = Mock(side_effect=AssertionError("Must fail before executing any JS"))
    monkeypatch.setattr(repo_patch, "_execute", sentinel)
    source = record["result"]["source"]
    assert old in source
    with pytest.raises(ValueError):
        repo_patch.assess(record["body"], source.replace(old, new))
    sentinel.assert_not_called()


@pytest.mark.parametrize("member", ["index.js", "change.patch", "evidence.json", "PR.md", "license.md"])
def test_modified_download_is_rejected(tmp_path, member):
    target = tmp_path / "changed.zip"
    with zipfile.ZipFile(ARCHIVE) as orig, zipfile.ZipFile(target, "w") as out:
        for name in orig.namelist():
            data = orig.read(name)
            if name == member:
                data = (
                    data.replace(b"2419200000", b"2419200001", 1)
                    if name == "evidence.json"
                    else data + b"x"
                )
                assert data != orig.read(name)
            out.writestr(name, data)
    with pytest.raises(ValueError):
        verify(target)


def test_only_public_prompt_and_allowlisted_tools(record, monkeypatch):
    for key in ("VIRTAX_API_KEY", "RELAY_DATABASE_URL", "RELAY_OPERATORS_FILE"):
        monkeypatch.setenv(key, "private-test-sentinel")
    body = dict(record["body"], extra="private-test-sentinel")
    monkeypatch.setattr(repo_agent.shutil, "which", lambda *a, **k: "/fake/vibe")

    def inspect(argv, **options):
        assert set(options["env"]) <= {"HOME", "PATH", "TMPDIR", "LANG"}
        assert not options.get("shell")
        assert argv.count("--enabled-tools") == 1
        assert argv[argv.index("--enabled-tools") + 1] == "write_file"
        assert argv[argv.index("--model") + 1] == "mistral-5-0-flash"
        assert argv[argv.index("--max-price") + 1] == "0"
        work = options["cwd"]
        assert {f.name for f in work.iterdir()} == {"index.js", "license.md"}
        prompt = Path(argv[argv.index("--prompt-file") + 1]).read_text()
        assert repo_patch.base() in prompt and body["request"] in prompt
        assert all(ex["input"] in prompt for ex in body["examples"])
        assert "private-test-sentinel" not in prompt and "pool_generation" not in prompt
        assert record["id"] not in prompt and "return n * 14 * d;" not in prompt
        raise TimeoutError("no real inference")

    stub = Mock(side_effect=inspect)
    monkeypatch.setattr(repo_agent.subprocess, "run", stub)
    with pytest.raises(TimeoutError):
        repo_agent.generate(body)
    assert stub.call_count == 1
    assert not stub.call_args.kwargs["cwd"].exists()


@pytest.mark.parametrize(
    "field,value",
    [("cost_usd", 0.1), ("outcome", "turn_limit"), ("config", {"active_model": "another-model"})],
)
def test_model_metadata_is_fail_closed(record, field, value):
    a = record["result"]["agent"]
    meta = dict(a, outcome="finished", config={"active_model": a["model"]}, vibe_version=a["version"])
    meta[field] = value
    with pytest.raises(ValueError):
        repo_agent._agent_metadata(meta, 1)
