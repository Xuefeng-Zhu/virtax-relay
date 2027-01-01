import hashlib
import json
from pathlib import Path

import pytest

from server import app_build, app_source, catalog_source
from server import app_policy as gen
from server import app_qa as qa

GUARD = "if (state.some((item) => !item.completed && item.title.toLowerCase() === title.toLowerCase())) return state;"


@pytest.fixture
def task():
    def make(adapter="next"):
        s = json.loads(Path("examples/github-app/" + adapter + ".json").read_text())
        return {
            "blueprint": "github_app",
            "field_id": "duplicates",
            "brief": "Reject duplicate open titles with uppercase ignored",
            "repair": True,
            "snapshot": s,
            "source_ref": catalog_source.digest(s),
            "examples": [
                {"input": x, "expected": 1} for x in ("foldCase", "foldSpaces", "allowAfterDone")
            ],
        }

    return make


def test_validate_spec_accepts_both_adapters(task):
    for adapter in ("react", "next"):
        gen.validate_spec(task(adapter))


def test_validate_spec_rejects_bool_expected_and_altered_snapshot(task):
    v = task()
    v["examples"][0]["expected"] = True
    with pytest.raises(ValueError):
        gen.validate_spec(v)

    v = task()
    s = json.loads(json.dumps(v["snapshot"]))
    s["text"] = s.get("text", "") + "\n// tampered\n"
    s["sha256"] = hashlib.sha256(s["text"].encode("utf-8")).hexdigest()
    v["snapshot"] = s
    v["source_ref"] = catalog_source.digest(s)
    with pytest.raises(ValueError):
        gen.validate_spec(v)


def test_patch_inserts_guard_once_before_add(task):
    for adapter in ("react", "next"):
        v = task(adapter)
        original = v["snapshot"]["text"]
        guard = GUARD if adapter == "next" else GUARD.replace("=== title.", "=== action.payload.title.")
        anchor = gen.ANCHORS[adapter]
        target = anchor.lstrip()
        lines = original.splitlines(keepends=True)
        matches = [i for i, line in enumerate(lines) if line.rstrip("\r\n").lstrip() == target]
        assert len(matches) == 1
        i = matches[0]
        indent = anchor[: len(anchor) - len(target)]
        newline = "\r\n" if "\r\n" in original else "\n"
        expected = "".join(lines[:i] + [indent + guard + newline] + lines[i:])
        assert gen.patch(v, {"guard": guard}) == expected


def test_patch_rejects_non_guard(task):
    with pytest.raises(ValueError):
        gen.patch(task(), {"guard": "return state;"})


def test_fetch_rejects_moved_branch(task, monkeypatch):
    v = task()
    s = v["snapshot"]
    monkeypatch.setattr(
        app_source,
        "discover",
        lambda *a, **k: {"revision": "0" * 40, "paths": [s["path"]]},
    )
    monkeypatch.setattr(
        app_source,
        "download",
        lambda *a, **k: pytest.fail("app_source.download must not be called"),
    )
    with pytest.raises(ValueError):
        app_source.fetch("octo/repo", "main", "1" * 40, s["path"])


def _lock(entry):
    return json.dumps({"lockfileVersion": 3, "packages": {"node_modules/x": entry}}).encode("utf-8")


def test_validate_lock_rejects_bad_packages(task):
    integrity = "sha512-" + "A" * 86 + "=="
    app_build._validate_lock(
        _lock(
            {
                "version": "1.0.0",
                "resolved": "https://registry.npmjs.org/x/-/x-1.0.0.tgz",
                "integrity": integrity,
            }
        )
    )
    bad_entries = [
        {"link": True, "resolved": "https://registry.npmjs.org/x/-/x-1.0.0.tgz", "integrity": integrity},
        {"version": "1.0.0", "resolved": "https://evil.example/x.tgz", "integrity": integrity},
        {"version": "1.0.0", "resolved": "https://registry.npmjs.org/x/-/x-1.0.0.tgz"},
    ]
    for entry in bad_entries:
        with pytest.raises(app_build.BuildError):
            app_build._validate_lock(_lock(entry))


def test_qa_contract_stock(task):
    for adapter in ("react", "next"):
        v = task(adapter)
        v["examples"][2]["expected"] = 0
        contract = qa.contract(v, "stock")
        assert contract["case"] == ["Stock blue parcel"]
        assert contract["delete"] == []
        assert contract["reopen"] == ["Check packing slip"]
        assert ("reload" in contract) == (adapter == "next")


def test_coding_prompt_stable_under_key_reorder(task):
    v = task()
    variants = [
        (v, None, []),
        (v, {"guard": "return state;"}, [{"input": "spaces", "expected": ["A"], "after": ["A", "B"]}]),
    ]
    for spec, patch, extra in variants:
        prompt = gen.coding_prompt(spec, patch, extra)
        assert (
            gen.coding_prompt(
                json.loads(json.dumps(spec, sort_keys=True)),
                json.loads(json.dumps(patch, sort_keys=True)),
                json.loads(json.dumps(extra, sort_keys=True)),
            )
            == prompt
        )
