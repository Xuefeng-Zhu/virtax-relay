import hashlib

import pytest
import test_app_loop
import test_form_loop
import test_order_loop
import test_workstreams as w

from server import agents

directory = w.directory
cloud = w.cloud
line = w.line

ROLES = ["qa", "qa", "coding", "qa", "coding", "qa"]


def _profiles(salt=""):
    return {
        role: {
            "id": "unit-" + role,
            "model": "test-" + role,
            "protocol": "relay-cli/1",
            "fingerprint": hashlib.sha256((salt + role).encode()).hexdigest(),
        }
        for role in ("coding", "qa")
    }


class Synthetic(agents.Pair):
    def __init__(self, legacy, salt=""):
        self.legacy = legacy
        self.profiles = _profiles(salt)

    def public(self):
        return {role: dict(p) for role, p in self.profiles.items()}

    def check(self):
        return True

    def call(self, role, prompt):
        text, meta = self.legacy(prompt)
        p = self.profiles[role]
        meta.update(model=p["model"], agent_id=p["id"], role=role, fingerprint=p["fingerprint"])
        return text, meta


def _bind(gate, monkeypatch):
    if getattr(gate, "agents", None) is not None:
        return
    synth = Synthetic(None)
    monkeypatch.setattr(gate, "agents", synth, raising=False)
    original = gate.consume

    def consume(sid, digest):
        synth.legacy = original(sid, digest)
        return synth

    monkeypatch.setattr(gate, "consume", consume)


@pytest.fixture
def profiled(monkeypatch):
    created, original_post = [], w.post

    def post(ln, path, data, **kw):
        if path == "":
            state = ln.client.app.state.workstreams
            for attr in ("app_gate", "form_gate", "order_gate"):
                gate = getattr(state, attr, None)
                if gate is not None:
                    _bind(gate, monkeypatch)
        stream = original_post(ln, path, data, **kw)
        if path == "" and "id" in stream:
            created.append(stream["id"])
        return stream

    monkeypatch.setattr(w, "post", post)
    return created


@pytest.mark.parametrize(
    "module,name",
    [
        (test_app_loop, "test_github_app_import_run"),
        (test_form_loop, "test_github_form_loop"),
    ],
)
def test_existing_loops_run_profiled(module, name, line, monkeypatch, profiled):
    getattr(module, name)(line, monkeypatch, "pass")
    v = w.ledger(line, "/" + profiled[-1])
    assert v["agents"] == _profiles()
    assert [e["meta"]["role"] for e in v["events"] if "meta" in e] == ROLES
    assert v["stage"] == "selected" and v["selection"] and v["report"]
    assert "tested" not in v


def test_order_gate_profile_mismatch(line, monkeypatch):
    fake = test_order_loop.FakeGate([], line)
    monkeypatch.setattr(line.client.app.state.workstreams, "order_gate", fake, raising=False)
    first = Synthetic(lambda prompt: ("ok", {}))
    fake.agents = first
    stream = w.post(line, "", test_order_loop.BODY)
    path, binding = "/" + stream["id"], w.binding(stream)
    assert w.get(line, "").json()["agent_profiles"]["orders_live"] == first.public()
    assert "agent_profiles" not in w.get(line, "", role="red").json()
    fake.agents = Synthetic(lambda prompt: ("ok", {}), salt="b")
    w.post(line, path + "/approve", binding, expect=(409,))
    fake.agents = first
    w.post(line, path + "/approve", binding)
    fake.arm(stream["id"], binding["digest"])
    fake.agents = Synthetic(lambda prompt: ("ok", {}), salt="c")
    w.post(line, path + "/run", binding, expect=(409,))
    v = w.ledger(line, path)
    assert not v.get("run_id") and not v.get("spent")
    assert not fake.consumed
