from fastapi import HTTPException
from typing import Any
import copy
import hashlib
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import flow_browser, flow_build, virtax_session


@contextmanager
def attempt(lane, v, step, path, text, audit):
    target = v.get("target")
    kind = target.get("kind") if isinstance(target, dict) else None
    if kind == "virtax":
        if lane is None:
            raise HTTPException(409, "lane required for virtax target")
        with virtax_session.stage(lane, v, step, path, text, audit) as (build, b):
            yield build, b
        return
    if target == {"kind": "local"} and lane is None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "app"
            build = flow_build.build(v["snapshot"], root, path, text)
            with flow_browser.Browser(root / "out", Path(td) / "shots") as b:
                yield build, b
        return
    raise HTTPException(400, "invalid target")


_HEX64 = re.compile(r"[0-9a-f]{64}")
_KINDS = ("guest_intent", "guest_verified")
PRIOR = {
    "server/brief_cycle.py": "d7feafbab11579ad356e188b4c0b0c717d76f12bed84d636c91ad5dc5a9770f3",
    "server/brief_gate.py": "e0f30420e16c8bcd37ee0975c65e201e64065efca91d40a4c0fec3e9268a0a9c",
    "server/brief_launcher.py": "a77f96af078d7cc5bec012c09e0898dfc451f99cee2d01eb70a22ff220e24879",
    "server/brief_report.py": "58ef9eaebccee7ce9b165310a253c92484ff12106ea7e278a7f524bb1a56028d"
}


def _req(cond, msg):
    if not cond:
        raise ValueError(msg)


def verify(v, r):
    if v.get("target", {}).get("kind") != "virtax":
        _req("guest_evidence" not in r, "guest_evidence rejected for non-virtax target")
        return
    filtered = [e for e in v.get("events", []) if isinstance(e, dict) and e.get("kind") in _KINDS]
    _req(r.get("guest_evidence") == {"target": v["target"], "events": filtered}, "guest_evidence mismatch")
    prior = r.get("prior")
    specs = [("A1", r["builds"][0], r["before"])]
    if prior:
        specs += [("B1", prior["build"], prior["after"]), ("B2", r["builds"][1], r["after"])]
    else:
        specs += [("B1", r["builds"][1], r["after"])]
    _req(len(filtered) == 2 * len(specs), "events must be an exact ordered sequence of pairs")
    nonces = set()
    for i, (step, build, src) in enumerate(specs):
        intent, verified = filtered[2 * i], filtered[2 * i + 1]
        nonce = intent.get("nonce")
        screens = [f.get("sha256") for f in src]
        _req((intent.get("kind"), verified.get("kind")) == _KINDS, f"{step}: pair order guest_intent->guest_verified")
        _req(intent.get("step") == step == verified.get("step"), f"{step}: step mismatch")
        nonce_ok = isinstance(nonce, str) and bool(_HEX64.fullmatch(nonce)) and verified.get("nonce") == nonce
        _req(nonce_ok, f"{step}: nonce must be shared 64-hex within the pair")
        _req(nonce not in nonces, f"{step}: nonce must be new for each pair")
        _req(intent.get("target") == v["target"] == verified.get("target"), f"{step}: target mismatch")
        _req(isinstance(verified.get("build"), dict) and verified["build"] == build, f"{step}: build mismatch")
        screens_ok = bool(screens) and all(isinstance(s, str) and bool(_HEX64.fullmatch(s)) for s in screens)
        _req(screens_ok, f"{step}: screens must be nonempty sha256 hex values")
        _req(verified.get("screens") == screens, f"{step}: screens mismatch")
        nonces.add(nonce)


def attach(v: dict[str, Any], r: dict[str, Any]) -> None:
    if (v.get("target") or {}).get("kind") == "virtax":
        r["guest_evidence"] = copy.deepcopy(
            {
                "target": v["target"],
                "events": [e for e in v["events"] if e["kind"] in _KINDS],
            }
        )
    verify(v, r)


def digest_pins(v, pins):
    out = dict(pins)
    if "target" in v:
        base = Path(__file__).resolve().parent
        for name in ("guest", "lane", "runner", "target", "session"):
            rel = f"server/virtax_{name}.py"
            out[rel] = hashlib.sha256((base / Path(rel).name).read_bytes()).hexdigest()
    else:
        for key, digest in PRIOR.items():
            if key in pins:
                out[key] = digest
    return out
