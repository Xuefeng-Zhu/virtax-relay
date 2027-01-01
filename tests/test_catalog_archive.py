"""Exercise the actual browser download, including false evidence with a fresh digest."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts import verify_catalog
from server import catalog_checks
from server.catalog_source import digest

DRAFT = Path(__file__).resolve().parents[1] / "examples/catalog/draft.zip"
BASE = "11b76f959d97aa065ee1e5ffce334798a44f211d6f6974c322f5b201265578ef"
FINAL = "4a25d0cdea5e31c79e6ef08d4d9302dbe47aa4667ea830e2ea4e9f482e9798a8"


def test_downloaded_repair_applies_cleanly_to_original():
    report = verify_catalog.verify(DRAFT)
    assert "fail -> pass" in report and FINAL in report
    with ZipFile(DRAFT) as z:
        row = json.loads(z.read("evidence.json"))
        before = row["body"]["source"]["text"].encode()
        after = z.read("updated.json")
        assert hashlib.sha256(before).hexdigest() == BASE
        assert hashlib.sha256(after).hexdigest() == FINAL
        first, last = row["result"]["attempts"]
        assert [c["name"] for c in first["checks"] if not c["passed"]] == ["required", "limit"]
        assert [len(a["proposal"]) for a in (first, last)] == [176, 83]
        assert json.loads(after) == json.loads(before) | {"description": last["proposal"]}
        assert z.read("change.patch").decode() == last["diff"]


@pytest.mark.parametrize(
    "member", ["updated.json", "PR.md", "change.patch", "LICENSE.txt", "evidence.json"]
)
def test_rejects_changed_export_member(tmp_path, member):
    files = verify_catalog.members(DRAFT.read_bytes())
    files[member] += b"modified"
    archive = tmp_path / "changed.zip"
    with ZipFile(archive, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    with pytest.raises(ValueError):
        verify_catalog.verify(archive)


@pytest.mark.parametrize(
    "change",
    ["rules", "grant", "repeat", "result", "skipped", "path", "cost", "pin", "source", "diff", "mode"],
)
def test_recomputes_attempts_even_after_refingerprinting(change, tmp_path):
    files = verify_catalog.members(DRAFT.read_bytes())
    row = json.loads(files["evidence.json"])
    row.pop("fingerprint")
    body = row["body"]
    first, last = row["result"]["attempts"]
    if change == "rules":
        body["rules"]["limit"] = 82
    elif change == "grant":
        body["pool_generation"] = 0
    elif change == "repeat":
        first.update(last, number=1)
    elif change == "result":
        first["checks"][1]["passed"] = True
    elif change == "skipped":
        last["number"] = 3
    elif change == "path":
        body["path"] = "../package.nls.json"
    elif change == "cost":
        first["agent"]["cost_usd"] = 0.5
    elif change == "pin":
        body["revision"] = "0" * 40
    elif change == "source":
        last["source"] += " "
    elif change == "diff":
        last["diff"] = first["diff"]
    else:
        body["max_attempts"] = 1
    row["fingerprint"] = digest(row)
    files["evidence.json"] = json.dumps(row).encode()
    archive = tmp_path / "modified.zip"
    with ZipFile(archive, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    with pytest.raises(ValueError):
        verify_catalog.verify(archive)


def test_change_is_byte_local_with_escaped_keys_and_crlf():
    with ZipFile(DRAFT) as z:
        body = json.loads(z.read("evidence.json"))["body"]
    text = '{\r\n "description" : "Help", "other":"Café", "en":"Help"\r\n}\r\n'.replace(
        "description", r"desc\u0072iption"
    )
    body["sha256"] = hashlib.sha256(text.encode()).hexdigest()
    body["source"].update(text=text, sha256=body["sha256"])
    proposal = "Edit settings.json with suggestions."
    result = catalog_checks.assess(body, proposal)
    assert result["source"] == text.replace("Help", proposal, 1)
    assert result["passed"]
    verify_catalog.replay(body, [result])
