import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
import test_workstreams as w

from server import catalog_source, form_loop, form_patch, form_source

directory = w.directory
cloud = w.cloud
line = w.line


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


TEXT = '<form><input id="phone" type="tel"></form>\n'

snap = dict(
    repo="demo/sample",
    branch="main",
    revision="a" * 40,
    path="form.html",
    text=TEXT,
    sha256=sha(TEXT),
    fields=form_source.fields(TEXT),
    license=Path("server/order_app/LICENSE").read_text(),
    license_path="LICENSE",
)

ref = catalog_source.digest(snap)

BODY = w.SPEC | dict(
    blueprint="github_form",
    source_ref=ref,
    field_id="phone",
    brief="Require ten digits for callback phone.",
    repair=True,
    examples=[dict(input=x, expected=y) for x, y in [("", 0), ("2065550123", 1), ("12345", 0)]],
)


@pytest.mark.parametrize("mode", ["pass", "timeout", "disagree"])
def test_github_form_loop(line, monkeypatch, mode):
    w.post(line, "", BODY, expect=(403,))
    prompts = []

    class FakeGate:
        def __init__(self):
            self.calls = 0
            self.armed_flag = False

        def armed(self, sid, digest):
            return self.armed_flag

        def consume(self, sid, digest):
            def call(prompt):
                assert w.ledger(line, path)["events"][-1]["kind"] in ("agent_intent", "qa_intent")
                prompts.append(prompt)
                self.calls += 1
                if mode == "timeout" and self.calls == 1:
                    raise TimeoutError("fake gate timeout")
                answers = [
                    {"first": 2},
                    {"decision": "pass", "failed": []}
                    if mode == "disagree"
                    else {"decision": "repair", "failed": [0, 2]},
                    {"html": "required"},
                    {"decision": "repair", "failed": [2]},
                    {"html": 'required pattern="[0-9]{10}"'},
                    {"decision": "pass", "failed": []},
                ]
                text = json.dumps(answers[self.calls - 1])
                return text, {
                    "model": "mistral-5-0-flash",
                    "version": "3.2.9",
                    "steps": 1,
                    "cost_usd": 0,
                    "elapsed_ms": 1,
                    "usage": {
                        "input_tokens": 1,
                        "output_tokens": 1,
                        "cached_input_tokens": 0,
                        "total_tokens": 2,
                    },
                    "prompt_sha256": sha(prompt),
                    "response_sha256": sha(text),
                }

            return call

    fake = FakeGate()
    monkeypatch.setattr(line.client.app.state.workstreams, "form_gate", fake)
    monkeypatch.setenv("RELAY_PUBLIC_IMPORT", "1")
    monkeypatch.setattr(form_source, "fetch", lambda *args: snap)

    response = line.client.post(
        "/api/repository/github/html-import",
        headers=line.auth["owner"] | {"Origin": "http://testserver", "Idempotency-Key": w.token(line)},
        json={k: snap[k] for k in ("repo", "branch", "revision", "path")} | {"consent": True},
    )
    assert response.json()["ref"] == ref

    w.post(line, "", BODY, role="red", expect=(403,))
    w.post(line, "", dict(BODY, source_ref="0" * 64), expect=(404,))

    stream = w.post(line, "", BODY)
    path = "/" + stream["id"]
    binding = w.binding(stream)
    w.get(line, path, role="other", expect=404)
    w.post(line, path + "/approve", binding)
    w.post(line, path + "/run", binding, expect=(409,))

    fake.armed_flag = True
    key = w.token(line)
    w.post(line, path + "/run", binding, key=key, expect=(202,))
    w.post(line, path + "/run", binding, key=key, expect=(202,))
    line.tick()

    v = w.get(line, path).json()["versions"][-1]
    if mode == "timeout":
        assert v["stage"] == "held"
        assert fake.calls == 1
        return
    if mode == "disagree":
        assert v["stage"] == "held"
        assert fake.calls == 2
        return

    assert v["stage"] == "tested"
    assert len(prompts) == 6
    assert "12345" not in prompts[2]
    assert "12345" in prompts[4]
    for i in (1, 3, 5):
        assert "<input" not in prompts[i]

    one, two = v["report"]["branches"][1]["attempts"]
    assert not one["passed"] and two["passed"]

    w.get(line, path + "/draft?version=1", expect=409)
    w.post(line, path + "/select", binding | dict(branch="B", sha256=one["sha256"]), expect=(409,))
    w.post(line, path + "/select", binding | dict(branch="B", sha256=two["sha256"]), expect=(200,))

    draft = w.get(line, path + "/draft?version=1")
    archive = zipfile.ZipFile(io.BytesIO(draft.content))
    assert "form.html" in archive.read("change.patch").decode("utf-8")

    two["observed"][0]["valid"] = True
    with pytest.raises(ValueError):
        form_loop.validate_report(v, v["report"])


def test_patch_refuses_event_handlers():
    with pytest.raises(ValueError):
        form_patch.patch(
            BODY | dict(snapshot=snap),
            {"html": '<form><input id="phone" type="tel" onclick="evil()"></form>'},
        )


def test_fetch_rejects_moved_ref(monkeypatch):
    monkeypatch.setattr(
        form_source, "discover", lambda *args, **kwargs: {"revision": "b" * 40, "paths": []}
    )
    with pytest.raises(ValueError):
        form_source.fetch(snap["repo"], snap["branch"], snap["revision"], snap["path"])


def test_revise_guard_rejects_field_change(line, monkeypatch):
    import server.form_broker as form_broker

    monkeypatch.setattr(line.client.app.state.workstreams, "form_gate", form_broker.FormGate())
    monkeypatch.setenv("RELAY_PUBLIC_IMPORT", "1")
    monkeypatch.setattr(form_source, "fetch", lambda *args: snap)
    url = "/api/repository/github/html-import"
    line.client.post(
        url,
        headers=line.auth["owner"] | {"Origin": "http://testserver", "Idempotency-Key": w.token(line)},
        json={
            "repo": snap["repo"],
            "branch": snap["branch"],
            "revision": snap["revision"],
            "path": snap["path"],
            "consent": True,
        },
    )
    stream = w.post(line, "", BODY)
    path = "/" + stream["id"]
    w.post(line, path + "/revise", BODY | w.binding(stream) | {"field_id": "another"}, expect=(409,))


def test_approve_preflight_blocks_and_preserves_review(line, monkeypatch):
    import server.form_broker as form_broker

    monkeypatch.setattr(line.client.app.state.workstreams, "form_gate", form_broker.FormGate())
    monkeypatch.setenv("RELAY_PUBLIC_IMPORT", "1")
    monkeypatch.setattr(form_source, "fetch", lambda *args: snap)
    url = "/api/repository/github/html-import"
    line.client.post(
        url,
        headers=line.auth["owner"] | {"Origin": "http://testserver", "Idempotency-Key": w.token(line)},
        json={
            "repo": snap["repo"],
            "branch": snap["branch"],
            "revision": snap["revision"],
            "path": snap["path"],
            "consent": True,
        },
    )
    stream = w.post(line, "", BODY)
    path = "/" + stream["id"]
    w.post(line, path + "/revise", BODY | w.binding(stream) | {"field_id": "another"}, expect=(409,))
    monkeypatch.setattr(
        form_loop,
        "browser",
        lambda *args: [
            {"valid": bool(ex["expected"]), "reason": "synthetic expected outcome", "index": index}
            for index, ex in enumerate(BODY["examples"])
        ],
    )
    w.post(line, path + "/approve", w.binding(stream), expect=(409,))
    assert w.get(line, path).json()["versions"][-1]["stage"] == "review"
