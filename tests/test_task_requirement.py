"""Local example requirements describe the task without changing its replay."""

import json
from zipfile import ZipFile

import pytest
import test_workstreams as w

from scripts import check_order_draft, verify_workstream
from server.workstreams import digest

directory = w.directory
cloud = w.cloud
line = w.line

ORDERS = dict(
    blueprint="orders",
    scope="matching",
    examples=[],
    repair=False,
    guidance=dict(answer="matching", consistent=False, note=""),
)
TEXT = "检查导出结果\nKeep the original input.\n保留换行和缩进。"


@pytest.mark.parametrize("options", [{}, ORDERS], ids=["ms", "orders"])
def test_requirement_survives_review_and_revision(line, options):
    spec = w.SPEC | options
    path, ref = w.create(line, **options, requirement=f"  {TEXT}\n")
    stream = w.get(line, path).json()
    assert stream["title"] == TEXT.splitlines()[0]
    version = stream["versions"][0]
    assert version["requirement"] == TEXT
    assert version["stage"] == "review" and version["approved_by"] is None
    assert "request" not in version and "factory" not in version
    assert digest(version | {"requirement": TEXT + "!"}) != ref["digest"]
    w.post(line, path + "/approve", ref, role="red", expect=(403,))
    changes = {"guidance": ORDERS["guidance"] | {"consistent": True}} if options else {"repair": False}
    revised = w.post(line, path + "/revise", spec | ref | changes)
    assert [v["requirement"] for v in revised["versions"]] == [TEXT, TEXT]
    assert revised["title"] == stream["title"]
    updated = w.post(line, path + "/revise", spec | changes | w.binding(revised) | {"requirement": "好" * 500})
    assert updated["title"] == "好" * 90
    assert updated["versions"][-1]["requirement"] == "好" * 500


def test_requirement_validation_and_legacy_requests(line):
    for invalid in ("", " \n\t", "a\x00b", "好" * 501, 12):
        w.post(line, "", w.SPEC | {"requirement": invalid}, expect=(422,))
    w.post(line, "", w.SPEC | {"requirement": TEXT, "request": TEXT}, expect=(422,))
    w.post(line, "", w.SPEC | {"requirement": TEXT, "blueprint": "github_form"}, expect=(422,))
    legacy = w.post(line, "", w.SPEC)
    assert "requirement" not in legacy["versions"][0]
    assert legacy["versions"][0]["digest"] == verify_workstream.review_digest(legacy["versions"][0])


@pytest.mark.parametrize("options", [{}, ORDERS], ids=["ms", "orders"])
def test_requirement_bound_to_verified_draft(line, tmp_path, options):
    path, ref = w.approved(line, **options, requirement=TEXT)
    version = w.evaluate(line, path, ref)["versions"][-1]
    branch = next(b for b in version["report"]["branches"] if b["name"] == "B")
    w.post(line, path + "/select", ref | {"branch": "B", "sha256": branch["attempts"][-1]["sha256"]})
    raw = w.get(line, path + "/draft?version=1").content
    if not options:
        files, row = verify_workstream.decode_record(raw)
        assert row["version"]["requirement"] == TEXT
        verify_workstream.verify_record(files, row)
        row["version"]["requirement"] += "!"
        with pytest.raises(ValueError, match="Reviewed specification changed"):
            verify_workstream.check_ledger(row)
        return
    draft = tmp_path / "draft.zip"
    draft.write_bytes(raw)
    check_order_draft.review(draft, False)
    with ZipFile(draft) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    record = json.loads(files["evidence.json"])
    assert record["spec"]["requirement"] == TEXT
    record["spec"]["requirement"] += "!"
    files["evidence.json"] = json.dumps(record).encode()
    with ZipFile(draft, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    with pytest.raises(ValueError, match="Plan mismatch"):
        check_order_draft.review(draft, False)
