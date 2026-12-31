import hashlib
import io
import json
import zipfile

import pytest
import test_workstreams as w

from server import review_plan, workstreams

directory = w.directory
cloud = w.cloud
line = w.line


KW = dict(blueprint="orders", scope="matching", examples=[], repair=False)

QUESTION = "Which shipped orders should the CSV include?"
CRITERIA = {
    "export": ["filter", "pagination"],
    "format": ["format"],
    "empty": ["empty"],
    "access": ["access"],
    "list": ["list"],
}


def guidance(answer, consistent=False, note=""):
    return {"answer": answer, "consistent": consistent, "note": note}


def test_guided_happy_path(line, tmp_path):
    path, ref = w.create(line, **(KW | dict(guidance=guidance(None))))
    stream = w.post(line, path + "/approve", ref, expect=(409,))
    assert stream is None or "versions" not in stream

    stream = w.post(
        line,
        path + "/revise",
        w.SPEC | KW | ref | dict(guidance=guidance("matching")),
    )
    ref2 = w.binding(stream)
    assert ref2["version"] == 2
    ledger = w.ledger(line, path)
    assert ledger["guidance"]["question"] == QUESTION
    assert ledger["guidance"]["answer"] == "matching"
    assert ledger["guidance"]["consistent"] is False
    assert ledger["guidance"]["note"] == ""
    assert ledger["guidance"]["author"]
    assert ledger["guidance"]["criteria"] == CRITERIA
    assert "consistency" not in ledger["guidance"]["criteria"]

    stream = w.post(line, path + "/approve", ref2)
    assert w.binding(stream)["version"] == 2

    stream = w.post(
        line,
        path + "/revise",
        w.SPEC
        | KW
        | ref2
        | dict(guidance=guidance("matching", consistent=True, note="byte identical pages")),
    )
    ref3 = w.binding(stream)
    assert ref3["version"] == 3
    ledger = w.ledger(line, path)
    assert ledger["guidance"]["consistent"] is True
    assert ledger["guidance"]["note"] == "byte identical pages"
    assert ledger["guidance"]["criteria"]["consistency"] == ["filter", "pagination"]

    w.post(line, path + "/approve", ref2, expect=(409,))
    w.post(line, path + "/revise", w.SPEC | KW | ref3, expect=(409,))

    stream = w.post(line, path + "/approve", ref3)
    ref3 = w.binding(stream)

    stream = w.evaluate(line, path, ref3)
    branches = {b["name"]: b for b in stream["versions"][-1]["report"]["branches"]}
    attempt = branches["B"]["attempts"][-1]
    assert attempt["sha256"]
    w.post(line, path + "/select", ref3 | dict(branch="B", sha256=attempt["sha256"]))
    with zipfile.ZipFile(io.BytesIO(w.get(line, path + "/draft?version=3").content)) as archive:
        assert archive.testzip() is None
        review = json.loads(archive.read("review.json"))
        files = {
            k: hashlib.sha256(archive.read(f"samples/{k}.csv")).hexdigest()
            for k in ("shipped", "second", "pending", "empty")
        }
        assert review["files"] == files
        assert review["guidance"] == ledger["guidance"]
        assert review["source"] == attempt["sha256"]
        assert review["digest"] == ledger["digest"]
        assert review["number"] == 3
        assert review["file"] == "review.json"
        from scripts.check_order_draft import review as verify_order

        review = json.loads(archive.read("review.json"))
        wrong_review = json.loads(json.dumps(review))
        wrong_review["guidance"]["consistent"] = 1
        with zipfile.ZipFile(tmp_path / "wrong-type.zip", "w") as wrong_archive:
            for name in archive.namelist():
                if name == "review.json":
                    wrong_archive.writestr(name, json.dumps(wrong_review))
                else:
                    wrong_archive.writestr(name, archive.read(name))
        with pytest.raises(ValueError, match="proof mismatch"):
            verify_order(tmp_path / "wrong-type.zip", False)


def test_guided_roles_and_visibility(line):
    path, ref = w.create(line, **(KW | dict(guidance=guidance("matching"))))
    w.post(line, path + "/approve", ref, role="red", expect=(403,))
    w.get(line, path, role="other", expect=404)


@pytest.mark.parametrize(
    "bad",
    [
        guidance("page"),
        guidance("matching", note="x" * 201),
        guidance("matching", note="line\nbreak"),
        guidance("matching", note="x\x00y"),
        guidance("matching", consistent=1),
        guidance("page", consistent=True),
        dict(answer="matching", consistent=False, note="", author="spoofed"),
        dict(answer="matching", consistent=False, note="", extra="field"),
        dict(consistent=False, note=""),
    ],
)
def test_guided_invalid_create(line, bad):
    w.post(line, "", w.SPEC | KW | dict(guidance=bad), expect=(422,))


def test_digest_binds_guidance(line):
    path, ref = w.create(line, **(KW | dict(guidance=guidance("matching"))))
    v = w.ledger(line, path)
    assert workstreams.digest(v) == ref["digest"]
    mutated = dict(v)
    mutated["guidance"] = dict(v["guidance"], note="changed")
    assert workstreams.digest(mutated) != ref["digest"]


def test_evidence():
    v = {"scope": "matching", "blueprint": "orders"}
    review_plan.attach(v, review_plan.Guidance(answer="matching", consistent=True), "owner")
    attempt = {
        "checks": [
            {"input": key, "passed": True}
            for key in ("filter", "pagination", "format", "empty", "access", "list")
        ],
        "samples": {k: "data" for k in ("shipped", "second", "pending", "empty")},
    }
    assert review_plan.evidence(v, attempt) == {
        k: b"data" for k in ("shipped", "second", "pending", "empty")
    }

    def fresh_attempt():
        return {
            "checks": [
                {"input": key, "passed": True}
                for key in ("filter", "pagination", "format", "empty", "access", "list")
            ],
            "samples": {k: "data" for k in ("shipped", "second", "pending", "empty")},
        }

    bad = fresh_attempt()
    bad["checks"].pop()
    with pytest.raises(ValueError):
        review_plan.evidence(v, bad)

    bad = fresh_attempt()
    bad["checks"].append({"input": "filter", "passed": True})
    with pytest.raises(ValueError):
        review_plan.evidence(v, bad)

    bad = fresh_attempt()
    bad["checks"][0]["passed"] = False
    with pytest.raises(ValueError):
        review_plan.evidence(v, bad)

    bad = fresh_attempt()
    del bad["samples"]["pending"]
    with pytest.raises(ValueError):
        review_plan.evidence(v, bad)

    bad = fresh_attempt()
    bad["samples"]["shipped"] = ""
    with pytest.raises(ValueError):
        review_plan.evidence(v, bad)

    bad = fresh_attempt()
    bad["samples"]["second"] = "mismatch"
    with pytest.raises(ValueError):
        review_plan.evidence(v, bad)


def test_guided_create_replay_approve_revise(line):
    key = w.token(line)
    stream = w.post(line, "", w.SPEC | KW | dict(guidance=guidance("matching")), key=key)
    path = "/" + stream["id"]
    assert (
        w.post(line, "", w.SPEC | KW | dict(guidance=guidance("matching")), key=key)["id"]
        == stream["id"]
    )
    w.post(line, "", w.SPEC | KW | dict(guidance=guidance("page")), key=key, expect=(409,))
    ref = w.binding(stream)
    w.post(line, path + "/approve", ref)
    revised = w.post(
        line, path + "/revise", w.SPEC | KW | ref | dict(guidance=guidance("matching", True, "新版本"))
    )
    w.post(line, path + "/run", ref, expect=(409,))
    w.post(line, path + "/run", w.binding(revised), expect=(409,))
    assert w.ledger(line, path)["run_id"] is None


def test_guidance_rejected_on_scope_mismatch_and_non_order_blueprint(line):
    w.post(line, "", w.SPEC | KW | dict(scope="page", guidance=guidance("page", True)), expect=(422,))
    w.post(line, "", w.SPEC | dict(guidance=guidance("matching")), expect=(422,))


def test_revise_rejects_unchanged_guidance(line):
    path, ref = w.create(line, **(KW | dict(guidance=guidance(None))))
    body = w.SPEC | KW | ref | dict(guidance=guidance(None))
    w.post(line, path + "/revise", body, expect=(409,))


def test_revise_rejects_note_whitespace_only_change(line):
    path, ref = w.create(line, **(KW | dict(guidance=guidance("matching", note="same"))))
    body = w.SPEC | KW | ref | dict(guidance=guidance("matching", note="  same  "))
    w.post(line, path + "/revise", body, expect=(409,))


def test_revise_duplicate_nonce_is_idempotent(line):
    path, ref = w.create(line, **(KW | dict(guidance=guidance("matching"))))
    key = w.token(line)
    body = w.SPEC | KW | ref | dict(guidance=guidance("page"), scope="page")
    first = w.post(line, path + "/revise", body, key=key)
    second = w.post(line, path + "/revise", body, key=key)
    assert second["version"] == first["version"]
    assert w.binding(second) == w.binding(first)


def test_reject_unchanged_ignores_author_and_lifecycle():
    latest = dict(KW, guidance=guidance("matching"), author="amy", status="approved", number=3)
    proposed = dict(KW, guidance=guidance("matching"), author="bo", status="draft", number=4)
    with pytest.raises(review_plan.Conflict) as exc:
        review_plan.reject_unchanged(latest, proposed)
    assert "compute grant" in str(exc.value)


def test_reject_unchanged_allows_legacy_and_grant_changes():
    review_plan.reject_unchanged(dict(KW), dict(KW, guidance=guidance("page")))
    review_plan.reject_unchanged(dict(KW, guidance=guidance("page")), dict(KW))
    review_plan.reject_unchanged(
        dict(KW, guidance=guidance("page"), pool_generation=1),
        dict(KW, guidance=guidance("page"), pool_generation=2),
    )
    review_plan.reject_unchanged(
        dict(KW, guidance=guidance("page")),
        dict(KW, guidance=guidance("page", consistent=True)),
    )
    review_plan.reject_unchanged(
        dict(KW, guidance=guidance("page", note="a")),
        dict(KW, guidance=guidance("page", note="b")),
    )
