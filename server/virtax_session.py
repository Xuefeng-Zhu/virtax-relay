import base64
import contextlib
import hashlib
import json
import secrets
import re

import virtax
from fastapi import HTTPException

from . import brief_evidence, shop_seal
from .flow_browser import Browser

MAX_MSG, MAX_TOTAL, MAX_CHUNK = 3 * 1024 * 1024, 32 * 1024 * 1024, 32 * 1024
MAX_PNG, MAX_ACTION, MAX_STEPS = 2 * 1024 * 1024, 4096, 24
OPS = {"click", "fill", "select", "enter", "reload"}
BUILD_KEYS = {"index_sha256", "source_sha256", "elapsed_ms", "routes"}


def _fail(detail):
    raise HTTPException(status_code=400, detail=detail)


def _expect(msg, nonce, keys):
    if not isinstance(msg, dict) or set(msg) != keys or msg.get("nonce") != nonce:
        _fail("invalid guest reply")


class _Lines:

    def __init__(self, events):
        self.events, self.buf, self.total = events, b"", 0

    def line(self):
        while b"\n" not in self.buf:
            try:
                ev = next(self.events)
            except StopIteration:
                _fail("unexpected guest EOF")
            if isinstance(ev, virtax.Exited) or not isinstance(ev, virtax.Output):
                _fail("unexpected guest event")
            self.total += len(ev.bytes)
            self.buf += ev.bytes
            if self.total > MAX_TOTAL or len(self.buf) > MAX_MSG + 1:
                _fail("guest output too large")
        raw, self.buf = self.buf.split(b"\n", 1)
        try:
            msg = json.loads(raw)
        except ValueError:
            _fail("invalid guest JSON")
        if not raw or len(raw) > MAX_MSG or not isinstance(msg, dict):
            _fail("invalid guest line")
        return msg

    def finish(self):
        if self.buf:
            _fail("extra guest output")
        try:
            ev = next(self.events)
        except StopIteration:
            _fail("missing guest exit")
        if not isinstance(ev, virtax.Exited) or ev.code != 0:
            _fail("abnormal guest exit")
        try:
            next(self.events)
        except StopIteration:
            return
        _fail("extra guest events")


class _Browser:

    def __init__(self, cmd, lane, pin, nonce, lines):
        self.cmd, self.lane, self.pin, self.nonce, self.lines = cmd, lane, pin, nonce, lines
        self.parser = Browser(".", ".")
        self.frames, self.steps = [], 0

    def add(self, frame, action):
        if not isinstance(frame, dict) or not isinstance(frame.get("png"), str) \
                or not isinstance(frame.get("sha256"), str):
            _fail("invalid guest frame")
        body = {k: val for k, val in frame.items() if k != "png"}
        parsed = self.parser._parse(json.dumps(body, separators=(",", ":")).encode(), action)
        try:
            data = base64.b64decode(frame["png"], validate=True)
        except Exception:
            _fail("invalid frame png")
        if len(data) > MAX_PNG:
            _fail("frame png too large")
        shop_seal.check_png(data)
        if hashlib.sha256(data).hexdigest() != frame["sha256"]:
            _fail("frame png hash mismatch")
        brief_evidence.validate(frame)
        entry = dict(parsed) if isinstance(parsed, dict) else {}
        entry.setdefault("sha256", frame["sha256"])
        entry["png"] = frame["png"]
        self.frames.append(entry)
        return entry

    def step(self, action):
        if self.steps >= MAX_STEPS:
            _fail("too many browser steps")
        if not isinstance(action, dict) or action.get("op") not in OPS:
            _fail("invalid browser action")
        raw = json.dumps(action, separators=(",", ":")).encode() + b"\n"
        if len(raw) > MAX_ACTION:
            _fail("browser action too large")
        self.lane.require(self.pin)
        self.cmd.send(virtax.Chunk(bytes=raw))
        msg = self.lines.line()
        _expect(msg, self.nonce, {"nonce", "frame"})
        self.steps += 1
        return self.add(msg["frame"], action)


_HEX64 = re.compile(r"[0-9a-f]{64}")


def _check_build(build, v, text):
    if not isinstance(build, dict) or set(build) != BUILD_KEYS:
        _fail("invalid build keys")
    if not isinstance(build["index_sha256"], str) or not _HEX64.fullmatch(build["index_sha256"]):
        _fail("invalid index_sha256")
    src = text if text is not None else v["snapshot"]["text"]
    if build["source_sha256"] != hashlib.sha256(src.encode("utf-8")).hexdigest():
        _fail("source_sha256 mismatch")
    r = build["routes"]
    if isinstance(r, bool) or not isinstance(r, int) or not 1 <= r <= 512:
        _fail("invalid routes")
    e = build["elapsed_ms"]
    if isinstance(e, bool) or not isinstance(e, int) or not 0 <= e <= 420000:
        _fail("invalid elapsed_ms")


@contextlib.contextmanager
def stage(lane, v, step, path, text, audit):
    nonce = secrets.token_hex(32)
    pin = v["target"]
    audit("guest_intent", {"step": step, "nonce": nonce, "target": pin})
    lane.require(pin)
    build = browser = None
    yielded = False
    try:
        with lane.open(pin, step) as cmd:
            lines = _Lines(iter(cmd))
            browser = _Browser(cmd, lane, pin, nonce, lines)
            payload = json.dumps(
                dict(nonce=nonce, snapshot=v["snapshot"], step=step, path=path, text=text),
                separators=(",", ":"),
            ).encode() + b"\n"
            if len(payload) > MAX_MSG:
                _fail("guest request too large")
            for off in range(0, len(payload), MAX_CHUNK):
                lane.require(pin)
                cmd.send(virtax.Chunk(bytes=payload[off:off + MAX_CHUNK]))
            msg = lines.line()
            _expect(msg, nonce, {"nonce", "build", "frame"})
            build = msg["build"]
            _check_build(build, v, text)
            browser.add(msg["frame"], {"op": "start"})
            yielded = True
            yield build, browser
            yielded = False
            lane.require(pin)
            cmd.send(virtax.Chunk(bytes=b'{"op":"stop"}\n'))
            cmd.end()
            msg = lines.line()
            _expect(msg, nonce, {"nonce", "closed"})
            if msg["closed"] is not True:
                _fail("guest did not close cleanly")
            lines.finish()
    except HTTPException:
        raise
    except Exception:
        if yielded:
            raise
        raise HTTPException(status_code=400, detail="guest stage failed") from None
    audit("guest_verified", {"step": step, "nonce": nonce, "target": pin, "build": build,
                             "screens": [f["sha256"] for f in browser.frames]})
