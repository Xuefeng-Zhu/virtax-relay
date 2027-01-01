import pytest
from server import virtax_session as s, virtax_runner as r
import json
import hashlib
import base64

import virtax


class Channel:

    def __init__(self, fault=""):
        self.fault = fault
        self.events = []
        self.seq = 0
        self.buf = b""
        self.nonce = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return self

    def __next__(self):
        if not self.events:
            raise StopIteration
        return self.events.pop(0)

    def send(self, chunk):
        assert len(chunk.bytes) <= 32768
        self.buf += chunk.bytes
        if not self.buf.endswith(b"\n"):
            return
        line, self.buf = self.buf, b""
        message = json.loads(line)
        if self.nonce is None:
            assert set(message) == {"snapshot", "path", "text", "step", "nonce"}
            self.nonce = message["nonce"]
            snapshot = message["snapshot"]
            text = message["text"] if message.get("text") else snapshot["text"]
            if self.fault == "source":
                text = snapshot["text"]
            frame = self._frame({"op": "start"})
            reply = {
                "nonce": self.nonce,
                "frame": frame,
                "build": {
                    "routes": 1,
                    "elapsed_ms": 10,
                    "index_sha256": "a" * 64,
                    "source_sha256": hashlib.sha256(text.encode()).hexdigest(),
                },
            }
        elif message.get("op") == "stop":
            reply = {"nonce": self.nonce, "closed": True}
        else:
            reply = {"nonce": self.nonce, "frame": self._frame(message)}
        if self.fault == "nonce":
            reply["nonce"] = "0" * 16
        data = json.dumps(reply).encode() + b"\n"
        mid = len(data) // 2
        self.events.append(virtax.Output(bytes=data[:mid]))
        self.events.append(virtax.Output(bytes=data[mid:]))

    def _frame(self, action):
        digest = "b" * 64 if self.fault == "hash" else hashlib.sha256(b"image").hexdigest()
        frame = {
            "seq": self.seq,
            "action": action,
            "sha256": digest,
            "png": base64.b64encode(b"image").decode("ascii"),
        }
        self.seq += 1
        return frame

    def end(self):
        self.events.append(virtax.Exited(code=1 if self.fault == "exit" else 0))


def _patch(monkeypatch):
    import json
    monkeypatch.setattr(s.Browser, '_parse', lambda self, line, action: json.loads(line))
    monkeypatch.setattr(s.shop_seal, 'check_png', lambda *a, **k: True)
    monkeypatch.setattr(s.brief_evidence, 'validate', lambda *a, **k: True)


def _lane(fault=''):
    from types import SimpleNamespace
    return SimpleNamespace(require=lambda pin: None, open=lambda pin, step: Channel(fault=fault))


def _run(lane, v, step, audit):
    path = None if step == 'A1' else 'a.ts'
    text = None if step == 'A1' else 'after'
    with s.stage(lane, v, step, path, text, audit) as (build, b):
        b.step({'op': 'reload'})
        assert b.frames and all('png' in f for f in b.frames)
        return build, b.frames


def _verified(monkeypatch, steps):
    _patch(monkeypatch)
    v = {'target': {'kind': 'virtax'}, 'snapshot': {'text': 'before'}, 'events': [], 'private': 'must stay here'}

    def audit(kind, detail): v['events'].append({'kind': kind, **detail})
    results = [_run(_lane(), v, step, audit) for step in steps]
    b0, f0 = results[0]; b1, f1 = results[-1]
    prior = None if len(results) == 2 else {'build': results[1][0], 'after': results[1][1]}
    report = {'builds': [b0, b1], 'before': f0, 'after': f1, 'prior': prior}
    r.attach(v, report); r.verify(v, report)
    return v, report


@pytest.mark.parametrize('fault', ['nonce', 'source', 'exit', 'hash'])
def test_b1_fault_rejected_without_guest_verified(monkeypatch, fault):
    import fastapi
    _patch(monkeypatch)
    v = {'target': {'kind': 'virtax'}, 'snapshot': {'text': 'before'}, 'events': [], 'private': 'must stay here'}

    def audit(kind, detail): v['events'].append({'kind': kind, **detail})
    with pytest.raises(fastapi.HTTPException):
        _run(_lane(fault), v, 'B1', audit)
    assert not any(e.get('kind') == 'guest_verified' for e in v['events'])


def test_happy_path_attach_verify(monkeypatch):
    for steps in (['A1', 'B1'], ['A1', 'B1', 'B2']):
        _verified(monkeypatch, steps)


def test_verify_rejections(monkeypatch):
    import fastapi
    v, report = _verified(monkeypatch, ['A1', 'B1'])
    for e in v['events']:
        if e.get('kind') == 'guest_verified':
            e.pop('screens', None)
    report['guest_evidence']['events'] = v['events']
    with pytest.raises(ValueError):
        r.verify(v, report)
    v, report = _verified(monkeypatch, ['A1', 'B1'])
    report.pop('guest_evidence')
    with pytest.raises(ValueError):
        r.verify(v, report)
    v, report = _verified(monkeypatch, ['A1', 'B1'])
    v['events'].reverse()
    report['guest_evidence']['events'] = v['events']
    with pytest.raises(ValueError):
        r.verify(v, report)


def test_attempt_without_lane_rejects():
    import fastapi
    v = {'target': {'kind': 'virtax'}, 'snapshot': {'text': 'before'}, 'events': [], 'private': 'must stay here'}

    def audit(kind, detail): v['events'].append({'kind': kind, **detail})
    with pytest.raises(fastapi.HTTPException):
        with r.attempt(None, v, 'A1', None, None, audit):
            pass
