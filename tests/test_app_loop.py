import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
import test_workstreams as w

import server.app_build
import server.app_qa
from server import app_loop, app_source, catalog_source

directory = w.directory
cloud = w.cloud
line = w.line

snap = json.loads(Path("examples/github-app/next.json").read_text())
ref = catalog_source.digest(snap)
BODY = w.SPEC | dict(
    blueprint="github_app",
    source_ref=ref,
    field_id="duplicates",
    brief="Ignore case for duplicate active tasks and allow new tasks after completion.",
    repair=True,
    examples=[dict(input=x, expected=1) for x in ["foldCase", "foldSpaces", "allowAfterDone"]],
)


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


class Workspace:
    install = {
        "adapter": "next",
        "lock_sha256": app_source.PINS["next"]["files"]["package-lock.json"],
        "installer": "npm ci --ignore-scripts",
        "install_ms": 10,
        "packages": 501,
    }

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Render:
    def __init__(self):
        self.count = 0

    def __call__(self, source):
        index = self.count
        self.count += 1
        return index, {"build_ms": 5, "entry_sha256": "d" * 64, "source_sha256": sha(source)}


def browser(index, adapter, probe):
    observed = [
        {"key": k, "titles": list(t)}
        for k, t in server.app_qa.contract(BODY | dict(snapshot=snap), probe).items()
    ]
    if index in (0, 1):
        key = "exact" if index == 0 else "spaces"
        for item in observed:
            if item["key"] == key and item["titles"]:
                item["titles"].append(item["titles"][0])
    return dict(
        chrome="159.0.8154.113",
        observed=observed,
        frames=[{"key": k, "png": "iVBORw0KGgo="} for k in ("spaces", "clear")],
    )


class Gate:
    def __init__(self, reply):
        self.reply = reply
        self.pair = None

    def armed(self, sid, digest):
        return self.pair == (sid, digest)

    def consume(self, sid, digest):
        assert self.pair == (sid, digest)
        return self.reply


@pytest.mark.parametrize("mode", ["pass", "timeout", "disagree"])
def test_github_app_import_run(line, monkeypatch, mode):
    monkeypatch.setattr(server.app_build, "environment", lambda *a, **k: {"ready": True})
    monkeypatch.setattr(app_loop, "environment", lambda *a, **k: {"ready": True})
    monkeypatch.setattr(server.app_build, "workspace", lambda v: Workspace())
    monkeypatch.setattr(Workspace, "render", Render(), raising=False)
    monkeypatch.setattr(app_loop, "browser", browser)
    w.post(line, "", BODY, expect=(403,))
    prompts, kinds = [], []
    guard1 = "if (state.some((item) => !item.completed && item.title.toLowerCase() === title.toLowerCase())) return state;"
    guard2 = r'if (state.some((item) => !item.completed && item.title.toLowerCase().replace(/\s+/g, " ") === title.toLowerCase().replace(/\s+/g, " "))) return state;'
    answers = iter(
        [
            {"probe": "ship"},
            {"decision": "pass", "failed": []}
            if mode == "disagree"
            else {"decision": "repair", "failed": ["exact"]},
            {"guard": guard1},
            {"decision": "repair", "failed": ["spaces"]},
            {"guard": guard2},
            {"decision": "pass", "failed": []},
        ]
    )

    def reply(prompt):
        kind = w.ledger(line, path)["events"][-1]["kind"]
        assert kind in ("agent_intent", "qa_intent")
        prompts.append(prompt)
        kinds.append(kind)
        if mode == "timeout" and len(prompts) == 1:
            raise TimeoutError
        text = json.dumps(next(answers))
        return text, dict(
            model="mistral-5-0-flash",
            version="3.2.9",
            steps=1,
            cost_usd=0,
            elapsed_ms=1,
            usage=dict(input_tokens=1, output_tokens=1, cached_input_tokens=0, total_tokens=2),
            prompt_sha256=sha(prompt),
            response_sha256=sha(text),
        )

    fake = Gate(reply)
    monkeypatch.setattr(line.client.app.state.workstreams, "app_gate", fake)
    monkeypatch.setenv("RELAY_PUBLIC_IMPORT", "1")
    monkeypatch.setattr(app_source, "fetch", lambda *args: snap)
    r = line.client.post(
        "/api/repository/github/app-import",
        headers=line.auth["owner"] | {"Origin": "http://testserver", "Idempotency-Key": w.token(line)},
        json={k: snap[k] for k in ("repo", "branch", "revision", "path")} | {"consent": True},
    )
    assert r.json()["ref"] == ref
    w.post(line, "", BODY, role="red", expect=(403,))
    w.post(line, "", dict(BODY, source_ref="0" * 64), expect=(404,))
    stream = w.post(line, "", BODY)
    path = "/" + stream["id"]
    binding = w.binding(stream)
    w.get(line, path, role="other", expect=404)
    w.post(line, path + "/approve", binding)
    w.post(line, path + "/run", binding, expect=(409,))
    fake.pair = (stream["id"], binding["digest"])
    key = w.token(line)
    w.post(line, path + "/run", binding, key=key, expect=(202,))
    w.post(line, path + "/run", binding, key=key, expect=(202,))
    line.tick()
    v = w.get(line, path).json()["versions"][-1]
    if mode in ("timeout", "disagree"):
        assert v["stage"] == "held"
        assert len(prompts) == (1 if mode == "timeout" else 2)
        return
    assert v["stage"] == "tested"
    assert len(prompts) == 6
    assert "spaces" in prompts[4]
    assert all("state.some" not in p for k, p in zip(kinds, prompts) if k == "qa_intent")
    one, two = v["report"]["branches"][1]["attempts"]
    assert not one["passed"] and two["passed"]
    w.get(line, path + "/draft?version=1", expect=409)
    w.post(line, path + "/select", binding | dict(branch="B", sha256=one["sha256"]), expect=(409,))
    w.post(line, path + "/select", binding | dict(branch="B", sha256=two["sha256"]), expect=(200,))
    r = w.get(line, path + "/draft?version=1")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert "lib/todoReducer.ts" in z.read("change.patch").decode()
    two["browser"]["observed"][0]["titles"] = []
    with pytest.raises(ValueError):
        app_loop.validate_report(v, v["report"])
