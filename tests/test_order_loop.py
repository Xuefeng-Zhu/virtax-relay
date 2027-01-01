import hashlib
import io
import json
import zipfile

import pytest
import test_workstreams as w

from server import order_broker, order_codegen, order_loop

directory = w.directory
cloud = w.cloud
line = w.line

BODY = w.SPEC | dict(
    blueprint="orders_live",
    examples=[],
    repair=True,
    scope="matching",
    columns=["id", "total", "city"],
    brief="Export all matching orders for accounting with totals and city.",
)

QA = '{"probe":"all-3"}'
BAD = 'HEADER = ["Order ID", "Total", "City"]\nfor r in rows(db, status, page):\n    writer.writerow([r["id"], r["total"], r["city"]])'
GOOD = 'HEADER = ["Order ID", "Total", "City"]\nfor r in rows(db, status, None):\n    writer.writerow([r["id"], r["total"], r["city"]])'


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def meta(prompt, text):
    return {
        "model": "mistral-5-0-flash",
        "version": "3.2.9",
        "usage": {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "cached_input_tokens": 0,
        },
        "elapsed_ms": 12,
        "cost_usd": 0,
        "steps": 1,
        "prompt_sha256": sha(prompt),
        "response_sha256": sha(text.strip()),
    }


class FakeGate:
    def __init__(self, responses, q):
        self.responses = list(responses)
        self.q = q
        self.calls = []
        self.armed_pair = None
        self.consumed = False
        self.path = None

    def arm(self, stream_id, digest):
        self.armed_pair = (stream_id, digest)

    def authorize(self, stream_id, digest):
        self.arm(stream_id, digest)

    def armed(self, stream_id, digest):
        return self.armed_pair == (stream_id, digest)

    def consume(self, stream_id, digest):
        if not self.armed(stream_id, digest) or self.consumed:
            raise ValueError("gate not armed or already consumed")
        self.consumed = True
        return self._call

    def _call(self, prompt):
        idx = len(self.calls)
        event = w.ledger(self.q, self.path)["events"][-1]
        expected = [
            ("agent_intent", "QA"),
            ("qa_intent", "A1"),
            ("agent_intent", "B1"),
            ("qa_intent", "B1"),
            ("agent_intent", "B2"),
            ("qa_intent", "B2"),
        ]
        assert (event["kind"], event["step"]) == expected[idx]
        self.calls.append(prompt)
        if idx % 2 == 0:
            text = self.responses[idx // 2]
            if idx > 0:
                assert "5500" in prompt
        else:
            if idx == 5:
                verdict = {"decision": "pass", "missing_ids": [], "shortfall_cents": 0}
            else:
                verdict = {"decision": "repair", "missing_ids": [1105], "shortfall_cents": 5500}
            text = json.dumps(verdict)
            assert "writer.writerow" not in prompt
        return text, meta(prompt, text)


def test_order_loop_end_to_end(line, monkeypatch):
    w.post(line, "", BODY, expect=(403,))
    fake = FakeGate([QA, BAD, GOOD], line)
    monkeypatch.setattr(line.client.app.state.workstreams, "order_gate", fake)

    assert fake.calls == []
    w.post(line, "", BODY, role="red", expect=(403,))
    stream = w.post(line, "", BODY)
    path = "/" + stream["id"]
    fake.path = path
    ref = w.binding(stream)

    w.post(line, path + "/approve", ref, role="read", expect=(403,))
    w.get(line, path, role="other", expect=404)
    w.post(line, path + "/approve", ref)

    w.post(line, path + "/run", ref, expect=(409,))
    fake.arm(stream["id"], ref["digest"])
    key = w.token(line)
    assert fake.calls == []
    w.post(line, path + "/run", ref, key=key, expect=(202,))
    w.post(line, path + "/run", ref, key=key, expect=(202,))

    line.tick()
    assert len(fake.calls) == 6
    with pytest.raises(ValueError):
        fake.consume(stream["id"], ref["digest"])

    v = w.get(line, path).json()["versions"][-1]
    assert v["stage"] == "tested"
    assert v["spent"] == 3
    attempts = v["report"]["branches"][1]["attempts"]
    assert [a["passed"] for a in attempts] == [False, True]
    for a in attempts:
        assert isinstance(a["passed"], bool)
        assert len(a["sha256"]) == 64
        assert isinstance(a["samples"]["shipped"], str)

    w.get(line, path + "/draft?version=1", expect=409)
    sel = ref | {"branch": "B", "sha256": attempts[1]["sha256"]}
    w.post(line, path + "/select", sel, role="read", expect=(403,))
    w.post(line, path + "/select", ref | {"branch": "B", "sha256": attempts[0]["sha256"]}, expect=(409,))
    w.post(line, path + "/select", sel, role="owner")

    resp = w.get(line, path + "/draft?version=1")
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    assert zf.read("samples/shipped.csv") == attempts[1]["samples"]["shipped"].encode()

    report = json.loads(json.dumps(v["report"]))
    report["branches"][1]["attempts"][1]["samples"]["shipped"] = "tampered"
    with pytest.raises(ValueError):
        order_loop.validate_report(v, report)


def test_fake_qa_timeout_held_and_replay(line, monkeypatch):
    class TimeoutGate(FakeGate):
        def _call(self, prompt):
            assert self.path is not None
            event = w.ledger(self.q, self.path)["events"][-1]
            assert event["kind"] == "agent_intent"
            assert event["step"] == ("QA", "B1", "B2")[len(self.calls)]
            self.calls.append(prompt)
            raise TimeoutError("qa timeout")

    fake = TimeoutGate([], line)
    monkeypatch.setattr(line.client.app.state.workstreams, "order_gate", fake)
    stream = w.post(line, "", BODY)
    path = "/" + stream["id"]
    fake.path = path
    ref = w.binding(stream)
    w.post(line, path + "/approve", ref)
    fake.arm(stream["id"], ref["digest"])
    key = w.token(line)
    w.post(line, path + "/run", ref, key=key, expect=(202,))

    line.tick()
    v = w.get(line, path).json()["versions"][-1]
    assert v["stage"] == "held"
    assert v["spent"] == 1

    before = len(fake.calls)
    w.post(line, path + "/run", ref, key=key, expect=(202,))
    line.tick()
    assert len(fake.calls) == before


def test_gate_class_contract():
    gate = order_broker.Gate()
    sid, digest = "stream", "digest"
    assert not gate.armed(sid, digest)
    gate.authorize(sid, digest)
    assert gate.armed(sid, digest)
    call = gate.consume(sid, digest)
    assert callable(call)
    assert not gate.armed(sid, digest)
    with pytest.raises(ValueError):
        gate.consume(sid, digest)


@pytest.mark.parametrize(
    "code",
    [
        'HEADER = ["Order ID", "Total", "City"]\nextra = 1\n',
        'HEADER = ["Order ID", "Total", "City"]\nfor r in rows(db, status, page):\n    writer.writerow([r["id"], r["total"], r["bogus"]])\n',
    ],
)
def test_rejects_malformed_grammar(code):
    with pytest.raises(ValueError):
        order_codegen.parse_code(code)


def test_rejects_invalid_spec():
    with pytest.raises(ValueError):
        order_codegen.validate_spec(BODY | {"columns": ["id", "total", "bogus"]})


def test_negative_false_pass_verdict():
    a = order_loop.make_attempt(BODY, "all-3", BODY["columns"], True)
    recorded = []

    def call(prompt):
        text = json.dumps({"decision": "pass", "missing_ids": [], "shortfall_cents": 0})
        return text, meta(prompt, text)

    def audit(kind, detail):
        recorded.append((kind, detail))

    with pytest.raises(ValueError):
        order_loop.review_downloads(BODY, "all-3", a, "A1", call, audit)
    kinds = [k for k, _ in recorded]
    assert "qa_intent" in kinds
    assert "qa_result" in kinds
