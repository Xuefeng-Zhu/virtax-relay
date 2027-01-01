import hashlib
import json

import pytest

from server import catalog_source as cs
from server import journey_loop as loop
from server import journey_policy as policy
from server import journey_source as src


def _spec():
    text = '<form><textarea id="address" name="notes" placeholder="required text"></textarea></form>\n'
    return dict(
        schema="journey/1",
        text=text,
        repo="owner/site",
        path="index.html",
        revision="a" * 40,
        branch="main",
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        license='Copyright (c) Test Permission is hereby granted, free of charge, without restriction THE SOFTWARE IS PROVIDED "AS IS"',
        license_path="LICENSE",
        fields=src.parse(text),
    )


def _view(number=1):
    s = _spec()
    v = dict(
        number=number,
        snapshot=s,
        source_ref=cs.digest(s),
        blueprint="github_form",
        brief="Collect an address of at least 7 characters",
        field_id="address",
        journey=dict(rule="minlength", limit=7, required=True),
        repair=True,
    )
    v["examples"] = policy.examples(v)
    return v


def test_validate_spec_accepts_views():
    policy.validate_spec(_view(1))
    policy.validate_spec(_view(2))


def test_malformed_proposal_with_extra_key_refused():
    v = _view()
    bad = dict(v["journey"], unexpected="nope")
    with pytest.raises(ValueError):
        policy.patch(v, bad)


def test_forged_examples_rejected():
    v = _view()
    v["examples"] = [dict(v["examples"][0], input="forged")] if v["examples"] else ["forged"]
    with pytest.raises(ValueError):
        policy.validate_spec(v)


def test_expected_empty_value_follows_required_flag():
    v = _view()
    assert policy.expected(v, "") is False
    v["journey"]["required"] = False
    assert policy.expected(v, "") is True


def test_loop_make_rejects_empty_rows():
    with pytest.raises(ValueError):
        loop.make(_view(), None, [], rows=[])


def _both():
    v = _view()
    return v, v["snapshot"]


def test_patch_preserves_placeholder_and_adds_constraints():
    v = _view()
    patched = policy.patch(v, v["journey"])
    assert isinstance(patched, str)
    assert 'placeholder="required text"' in patched
    first = src.parse(patched)[0]
    assert first["required"] is True
    assert first["attrs"]["minlength"] == "7"


def test_reject_missing_next():
    with pytest.raises(ValueError):
        loop.decode(
            '{"failed":[0],"summary":"Fail","next":null}',
            "review",
            _view(),
            [],
            attempt={"checks": [{"passed": False}]},
            need_next=True,
        )


def test_invalid_large_limit():
    v = _view()
    v["journey"]["limit"] = 9000000
    with pytest.raises(ValueError):
        policy.examples(v)


def test_clarify_textarea_minlength():
    rule = policy.clarify(
        {"kind": "textarea", "label": "Address:", "required": False},
        "At least 8 characters",
    )
    assert rule["rule"] == "minlength"
    assert rule["limit"] == 8


@pytest.fixture
def spec(monkeypatch):
    v, s = _both()
    monkeypatch.setattr(src.gh, "branch_head", lambda r, b: (s["revision"], "c" * 40))
    monkeypatch.setattr(
        src.gh,
        "_get",
        lambda r, rev: {
            "sha": "c" * 40,
            "truncated": False,
            "tree": [
                {"path": n, "type": "blob", "size": 100, "mode": "100644"}
                for n in ("index.html", "LICENSE", "vite.config.ts")
            ],
        },
    )
    monkeypatch.setattr(
        src.cs,
        "_get",
        lambda r, rev, p, limit: (s["text"] if p == "index.html" else s["license"]).encode(),
    )
    return v, s


def test_discover_framework_vite(spec):
    v, s = spec
    assert src.discover(s["repo"], s["branch"])["framework"] == "vite"


def test_fetch_valid(spec):
    v, s = spec
    assert src.fetch(s["repo"], s["branch"], s["revision"], s["path"]) == s


def test_fetch_rejects_unsafe_path(spec):
    v, s = spec
    with pytest.raises(ValueError):
        src.fetch(s["repo"], s["branch"], s["revision"], "../secret")


def test_fetch_rejects_moved_revision(spec):
    v, s = spec
    with pytest.raises(ValueError):
        src.fetch(s["repo"], s["branch"], "b" * 40, s["path"])


def test_parse_novalidate_empty():
    assert src.parse('<form novalidate><input name="a" required></form>') == []


def test_parse_hidden_disabled_onclick_prefilled_empty():
    assert src.parse('<form><input type="hidden" name="a"></form>') == []
    assert src.parse('<form><input name="a" disabled></form>') == []
    assert src.parse('<form><input name="a" onclick="x()">') == []
    assert src.parse('<form><input name="a" value="bob"></form>') == []


def test_parse_multiline_input_accepted():
    html = '<form>\n<input name="first"\nrequired>\n</form>'
    fields = src.parse(html)
    assert len(fields) == 1
    assert fields[0]["name"] == "first"


def test_missing_final_lf_marker():
    # Unterminated context line.
    assert loop._git_diff("x\nend", "y\nend", "f.txt") == (
        "--- a/f.txt\n+++ b/f.txt\n@@ -1,2 +1,2 @@\n-x\n+y\n end\n\\ No newline at end of file\n"
    )
    # Unterminated removal and addition.
    assert loop._git_diff("x\nold", "x\nnew", "f.txt") == (
        "--- a/f.txt\n"
        "+++ b/f.txt\n"
        "@@ -1,2 +1,2 @@\n"
        " x\n"
        "-old\n"
        "\\ No newline at end of file\n"
        "+new\n"
        "\\ No newline at end of file\n"
    )
    # Only the final LF differs.
    assert loop._git_diff("a\n", "a", "f.txt") == (
        "--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-a\n+a\n\\ No newline at end of file\n"
    )
    assert loop._git_diff("same\n", "same\n", "f.txt") == ""


def test_crlf_and_unicode_separators_preserved():
    a_text = "one\r\ntwo\u2028three\ffour\r\nfive"
    b_text = "one\r\ntwo\u2028three\ffour\r\nsix"
    assert loop._git_diff(a_text, b_text, "f.txt") == (
        "--- a/f.txt\n"
        "+++ b/f.txt\n"
        "@@ -1,3 +1,3 @@\n"
        " one\r\n"
        " two\u2028three\ffour\r\n"
        "-five\n"
        "\\ No newline at end of file\n"
        "+six\n"
        "\\ No newline at end of file\n"
    )
    # CRLF-terminated lines keep CRLF and get no marker.
    assert loop._git_diff("a\r\nb\r\n", "a\r\nc\r\n", "f.txt") == (
        "--- a/f.txt\n+++ b/f.txt\n@@ -1,2 +1,2 @@\n a\r\n-b\r\n+c\r\n"
    )
    assert loop._git_diff(a_text, a_text, "f.txt") == ""


def test_numeric_prompt_restriction():
    v = {"journey": {"rule": "max", "limit": 9}}
    prompt = loop._probe_rules(v)

    assert all(number in prompt for number in ("8", "9", "10"))


def test_prompt_builds_plan_code_review():
    v = _view()
    control = {"id": "c1", "repair": True}
    for job in ("plan", "code", "review"):
        raw = loop.prompt(v, control, job)
        req = json.loads(raw)
        assert req["job"] == job
        assert req["field"]["kind"] == "textarea"
        assert req["journey"]["limit"] == 7
        assert req["journey"]["required"] is True
        assert req["control"] == control
        assert "html" not in raw.lower() and "<textarea" not in raw


def test_prompt_preserves_feedback_for_code():
    v = _view()
    fb = {"failed": [0], "summary": "blank accepted", "next": None}
    req = json.loads(loop.prompt(v, {"id": "c1"}, "code", feedback=fb))
    assert req["feedback"] == fb


def test_prompt_review_attempt_and_probes():
    v = _view()
    attempt = {
        "rows": [
            dict(
                input="",
                action="clear",
                value="",
                valid=True,
                submitted="",
                issue="",
                hash="a" * 64,
                shot="NO-SCREENSHOT-IN-PROMPT",
            )
        ]
    }
    probes = [{"n": 1}, {"n": 2}, {"n": 3}]
    raw = loop.prompt(v, {"id": "c1", "repair": True}, "review", attempt=attempt, probes=probes)
    req = json.loads(raw)
    assert req["can_follow"] is False
    assert "NO-SCREENSHOT-IN-PROMPT" not in raw
    assert req["observed"][0]["submitted"] == ""


def test_decode_contradicted_verdict_raises():
    v = _view()
    raw = json.dumps({"failed": [], "summary": "Pass", "next": {"input": "foo", "action": "paste"}})
    with pytest.raises(ValueError):
        loop.decode(raw, "review", v, [], attempt={"checks": [{"passed": False}]}, need_next=True)


def test_changed_answer_preserves_blank_expectation():
    v = _view()
    other = dict(v, number=v["number"] + 1)
    for ver in (v, other):
        req = json.loads(loop.prompt(ver, {"id": "c1"}, "code", previous={"answer": "changed"}))
        assert req["journey"]["required"] is True
        assert req["previous"]["answer"] == "changed"
