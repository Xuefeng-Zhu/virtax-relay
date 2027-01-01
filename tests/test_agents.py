import argparse
import hashlib
import json
import sys

import pytest

from server import agents

PROTO = "relay-cli/1"


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _prof(r, m):
    return {"id": r, "model": m, "fingerprint": _sha(f"{r}:{m}".encode()), "protocol": PROTO}


GOOD = (
    "import json,sys,os\n"
    "assert not os.environ.get('SECRET'),'leak'\n"
    "r=json.loads(sys.stdin.readline())\n"
    "assert r['protocol']=='relay-cli/1' and r['tools'] is False\n"
    "assert r['max_cost_usd']==0 and not isinstance(r['max_cost_usd'],bool)\n"
    "t='echo:'+r['prompt'].strip()\n"
    "out={'protocol':'relay-cli/1','role':r['role'],'model':r['model'],"
    "'prompt_sha256':r['prompt_sha256'],'text':t,'version':'1.2.3','steps':1,"
    "'tools':False,'cost_usd':0,"
    "'usage':{'input_tokens':1,'output_tokens':1,'total_tokens':2,'cached_input_tokens':0}}\n"
    "print(json.dumps(out))\n"
)


def _write(p, body):
    p.write_text("#!" + sys.executable + " -I\n" + body)
    p.chmod(0o700)


def _cfg(tmp, profiles, paths):
    p = tmp / "agents.json"
    p.write_text(
        json.dumps(
            {
                r: {
                    "id": profiles[r]["id"],
                    "model": profiles[r]["model"],
                    "executable": str(paths[r]),
                    "sha256": _sha(paths[r].read_bytes()),
                }
                for r in ("coding", "qa")
            }
        )
    )
    return p


@pytest.fixture
def rig(tmp_path):
    profiles = {r: _prof(r, m) for r, m in (("coding", "m-c"), ("qa", "m-q"))}
    paths = {r: tmp_path / f"{r}.py" for r in profiles}
    for r in paths:
        _write(paths[r], GOOD)
    cfg = _cfg(tmp_path, profiles, paths)
    pair = agents.load(str(cfg))
    return pair, pair.public(), paths, cfg, tmp_path


def _rebuild(tmp, profiles, paths, role, body):
    _write(paths[role], body)
    return agents.load(str(_cfg(tmp, profiles, paths)))


def test_happy(rig, monkeypatch):
    monkeypatch.setenv("SECRET", "should-not-leak")
    pair, profiles, paths, cfg, tmp = rig
    assert pair.check() is True and pair.public() == profiles
    pub = pair.public()
    assert set(pub) == {"coding", "qa"}
    for role, p in pub.items():
        assert set(p) == {"id", "model", "fingerprint", "protocol"}
        assert p["id"] == role and p["id"].islower() and len(p["fingerprint"]) == 64
        assert set(p["fingerprint"]) <= set("0123456789abcdef") and p["protocol"] in (
            "relay-cli/1",
            "vibe/1",
        )
        blob = json.dumps(p)
        assert "executable" not in blob and "sha256" not in blob and str(tmp) not in blob
    text, meta = agents.invoke(pair, {"agents": pub}, "coding", "  hi  ")
    assert text == "echo:hi"
    assert meta["role"] == "coding" and meta["agent_id"] == "coding" and meta["model"] == "m-c"
    assert meta["fingerprint"] == profiles["coding"]["fingerprint"]
    assert meta["prompt_sha256"] == _sha(b"  hi  ") and meta["response_sha256"] == _sha(b"echo:hi")
    assert meta["cost_usd"] == 0 and not isinstance(meta["cost_usd"], bool)
    assert meta["steps"] == 1 and meta["version"] == "1.2.3"
    assert meta["usage"] == {
        "input_tokens": 1,
        "output_tokens": 1,
        "total_tokens": 2,
        "cached_input_tokens": 0,
    }
    assert isinstance(meta["elapsed_ms"], int) and meta["elapsed_ms"] >= 0
    assert agents.validate_meta(meta, profiles["coding"], "coding") is True
    assert agents.validate_meta(meta, profiles["coding"], "qa") is False
    assert agents.validate_meta({**meta, "cost_usd": True}, profiles["coding"], "coding") is False


def test_pin_mismatch(rig):
    pair, profiles, *_ = rig
    bad = json.loads(json.dumps(profiles))
    bad["coding"]["fingerprint"] = "0" * 64
    for v in ({"agents": bad}, {"agents": {"coding": profiles["coding"]}}, {}):
        with pytest.raises((ValueError, RuntimeError)):
            agents.invoke(pair, v, "coding", "hi")


def test_binary_changed(rig):
    pair, profiles, paths, cfg, tmp = rig
    assert pair.check() is True
    paths["coding"].write_text(paths["coding"].read_text() + "# x\n")
    assert pair.check() is False
    with pytest.raises((ValueError, RuntimeError)):
        agents.invoke(pair, {"agents": pair.public()}, "coding", "hi")


def test_role_mismatch(rig):
    pair, profiles, paths, cfg, tmp = rig
    pair2 = _rebuild(tmp, profiles, paths, "coding", GOOD.replace("r['role']", "'qa'"))
    with pytest.raises((ValueError, RuntimeError)):
        agents.invoke(pair2, {"agents": pair2.public()}, "coding", "hi")


BAD = {
    "bad_prompt_hash": GOOD.replace("r['prompt_sha256']", "'0' * 64"),
    "bad_model": GOOD.replace("r['model']", "'wrong'"),
    "tools_true": GOOD.replace("'tools':False", "'tools':True"),
    "nonzero_cost": GOOD.replace("'cost_usd':0", "'cost_usd':1"),
    "bool_cost": GOOD.replace("'cost_usd':0", "'cost_usd':False"),
    "steps_zero": GOOD.replace("'steps':1", "'steps':0"),
    "steps_two": GOOD.replace("'steps':1", "'steps':2"),
    "missing_usage": GOOD.replace(
        ",'usage':{'input_tokens':1,'output_tokens':1,'total_tokens':2,'cached_input_tokens':0}", ""
    ),
    "oversized": GOOD.replace("t='echo:'+r['prompt'].strip()", "t='x' * 1000000"),
    "invalid_json": "print('not json')\n",
    "duplicates": GOOD + "print('{}')\n",
    "exit_failure": "import sys; sys.exit(3)\n",
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_bad_outputs(rig, name):
    pair, profiles, paths, cfg, tmp = rig
    pair2 = _rebuild(tmp, profiles, paths, "coding", BAD[name])
    with pytest.raises((ValueError, RuntimeError)):
        agents.invoke(pair2, {"agents": pair2.public()}, "coding", "hi")


def test_no_retry(rig):
    pair, profiles, paths, cfg, tmp = rig
    counter = tmp / "count"
    pair2 = _rebuild(
        tmp,
        profiles,
        paths,
        "coding",
        f"open({str(counter)!r},'a').write('x')\nimport sys; sys.exit(1)\n",
    )
    with pytest.raises((ValueError, RuntimeError)):
        agents.invoke(pair2, {"agents": pair2.public()}, "coding", "hi")
    assert counter.read_text() == "x"


def test_closed_config(rig, tmp_path):
    pair, profiles, paths, cfg, _ = rig
    bad = tmp_path / "bad.json"
    for mutate in (
        lambda d: d["coding"].update(extra=1),
        lambda d: d["coding"].pop("model"),
        lambda d: d.update(root=d["coding"]),
    ):
        d = json.loads(cfg.read_text())
        mutate(d)
        bad.write_text(json.dumps(d))
        with pytest.raises(ValueError):
            agents.load(str(bad))


def test_flags(rig):
    pair, profiles, paths, cfg, tmp = rig
    parser = argparse.ArgumentParser()
    agents.add_arguments(parser)
    parser.add_argument("--confirm-vibe-pro", action="store_true")
    for argv in ([], ["--confirm-vibe-pro", "--agent-config", str(cfg)]):
        with pytest.raises(SystemExit) as exc:
            agents.from_args(parser, parser.parse_args(argv))
        assert exc.value.code == 2
    assert (
        agents.from_args(parser, parser.parse_args(["--agent-config", str(cfg)])).public()
        == pair.public()
    )
    assert (
        agents.from_args(parser, parser.parse_args(["--confirm-vibe-pro"])).public()
        == agents.builtin().public()
    )
    import shutil

    assert set(agents.builtin().public()) == {"coding", "qa"} and agents.builtin().check() == bool(
        shutil.which("vibe")
    )


def test_available_reflects_gate_agents_and_executable_changes(rig):
    from types import SimpleNamespace

    pair, profiles, paths, cfg, tmp = rig
    gate = SimpleNamespace(agents=pair)
    owner = SimpleNamespace(tenant="atlas", role="owner")
    viewer = SimpleNamespace(tenant="atlas", role="viewer")
    outsider = SimpleNamespace(tenant="other", role="owner")

    assert agents.available(gate, owner) is True
    assert agents.available(gate, viewer) is False
    assert agents.available(gate, outsider) is False
    assert agents.available(None, owner) is False
    assert agents.available(SimpleNamespace(), owner) is True  # unprofiled double
    assert agents.available(SimpleNamespace(agents=None), owner) is True

    target = paths["coding"]
    original = target.read_bytes()
    try:
        target.write_bytes(original + b"\n# tampered\n")
        assert agents.available(gate, owner) is False
    finally:
        target.write_bytes(original)
    assert agents.available(gate, owner) is True
