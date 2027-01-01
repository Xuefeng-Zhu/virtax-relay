from pathlib import Path
import pytest
from fastapi import HTTPException
from server import flow_patch, virtax_guest as g
from server.brief_launcher import build_parser

SNAPSHOT = {"root": "demo/", "editable": ["demo/pages/index.tsx"], "text": "base",
            "files": {"demo/pages/index.tsx": "base", "demo/pages/help.tsx": "other"}}
BASE_ARGS = ["--ledger", "fresh", "--allow-one-run", "--confirm-vibe-pro"]


def _msg(**over):
    return {"nonce": "a" * 64, "step": "A1", "path": None, "text": None, "snapshot": SNAPSHOT} | over


def _net(names):

    def iterdir(self):
        return [Path("/sys/class/net", n) for n in names] if str(self) == "/sys/class/net" else iter(())
    return iterdir


@pytest.fixture
def patched(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(g.flow_source, "validate", lambda *a, **k: None)
    monkeypatch.setattr(flow_patch, "_run_check", lambda p, b, a: calls.append((p, b, a)))
    monkeypatch.setattr(g, "CONSUMED", tmp_path / "marker")
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("os.getuid", lambda: 1000)
    monkeypatch.setattr(Path, "iterdir", _net({"lo"}))
    monkeypatch.setattr(Path, "is_dir", lambda p: str(p) == "/sys/class/net")
    return calls


def test_validate_job_edit_runs_check(patched):
    g._validate_job(_msg(step="B1", path="demo/pages/index.tsx", text="changed"))
    assert patched == [("demo/pages/index.tsx", "base", "changed")]


@pytest.mark.parametrize("over", [
    {"nonce": "b" * 63}, {"nonce": "zz"}, {"extra": 1}, {"snapshot": []},
    {"step": "A1", "path": "demo/pages/index.tsx"},
    {"step": "B1", "path": "demo/../pages/index.tsx", "text": "changed"},
    {"step": "B1", "path": "demo/pages/help.tsx", "text": "changed"}, {"step": "B1", "path": "demo/pages/missing.tsx", "text": "changed"},
    {"step": "B1", "path": "demo/pages/index.tsx", "text": "base"}, {"step": "B1", "path": "demo/pages/index.tsx", "text": ""},
    {"step": "B3", "path": "demo/pages/index.tsx", "text": "changed"},
])


def test_validate_job_rejects(patched, over):
    with pytest.raises(HTTPException):
        g._validate_job(_msg(**over))


def test_preconditions_single_use(patched):
    g._preconditions()
    with pytest.raises(HTTPException):
        g._preconditions()


def test_preconditions_refusals(patched, monkeypatch):
    monkeypatch.setattr(Path, "iterdir", _net({"lo", "eth0"}))
    with pytest.raises(HTTPException):
        g._preconditions()
    monkeypatch.setattr(Path, "iterdir", _net({"lo"}))
    monkeypatch.setattr("sys.platform", "darwin")
    with pytest.raises(HTTPException):
        g._preconditions()
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("os.getuid", lambda: 0)
    with pytest.raises(HTTPException):
        g._preconditions()


def test_parser_flags():
    parser = build_parser()
    args = parser.parse_args(BASE_ARGS)
    assert (args.ledger, args.allow_one_run, args.confirm_vibe_pro, args.local_development) == ("fresh", True, True, False)
    assert parser.parse_args(BASE_ARGS + ["--local-development"]).local_development is True


def test_env_is_clean(monkeypatch, tmp_path):
    monkeypatch.setenv("SYNTHETIC_SENTINEL", "leak")
    home, tmp = tmp_path / "home", tmp_path / "tmp"
    home.mkdir(); tmp.mkdir()
    env, _, _ = g._toolchain(home, tmp)
    assert "SYNTHETIC_SENTINEL" not in env
    assert env["PATH"] == "/usr/bin:/bin"
    assert env['LANG'] == "C.UTF-8" and env["CI"] == "1"
    assert env["NODE_ENV"] == "production"
    assert env["npm_config_offline"] == "true"


def test_exact_argv_and_dev_deps(tmp_path):
    home, tmp = tmp_path / "h", tmp_path / "t"
    home.mkdir(); tmp.mkdir()
    _, npm, build_argv = g._toolchain(home, tmp)
    assert npm == ["/usr/bin/npm", "ci", "--include=dev", "--offline",
                   "--cache", "/opt/relay/cache", "--ignore-scripts",
                   "--no-audit", "--no-fund"]
    assert "--include=dev" in npm
    assert build_argv == ["/usr/bin/node", "node_modules/next/dist/bin/next",
                          "build", "--webpack"]


def test_temp_path_selection(monkeypatch, tmp_path):
    real = tmp_path / "relay"
    real.mkdir()
    monkeypatch.setattr(g, "_RELAY_ROOT", real)
    with g._job_directory() as d:
        assert Path(d).parent == real
        assert Path(d).name.startswith("task-")
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setattr(g, "_RELAY_ROOT", link)
    with pytest.raises(NotADirectoryError):
        g._job_directory()


def _env(tmp_path, names=("lo",), flags="0x0", route_if="lo", ipv6_if="lo", inet6_if="lo", bad_link=False, no_flags=False, bond=False):
    root = tmp_path / "sys/class/net"; proc = tmp_path / "proc/net"
    root.mkdir(parents=True); proc.mkdir(parents=True)
    base = tmp_path / "sys/devices/virtual/net"; base.mkdir(parents=True)
    for n in names:
        (base / n).mkdir()
        target = base / n
        if bad_link and n != "lo":
            target = tmp_path / "wrong" / n
            target.parent.mkdir(parents=True, exist_ok=True); target.mkdir()
        (root / n).symlink_to(target)
        if not (no_flags and n != "lo"):
            (root / n / "flags").write_text(flags)
    if bond:
        (root / "bonding_masters").write_text("")
    hdr = "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT"
    (proc / "route").write_text(hdr + f"\n{route_if} 0 0 0 0 0 0 0 0 0 0\n")
    (proc / "ipv6_route").write_text(f"0 00 0 00 0 0 0 0 0 {ipv6_if}\n")
    (proc / "if_inet6").write_text(f"0 01 80 00 00 {inet6_if}\n")
    return root, proc

def test_inert(tmp_path):
    root, proc = _env(tmp_path, names=("lo", "dummy0", "bond0"), bond=True)
    g._offline_network(root, proc)

def test_unknown_down_eth0(tmp_path):
    root, proc = _env(tmp_path, names=("lo", "eth0"))
    with pytest.raises(HTTPException):
        g._offline_network(root, proc)

def test_active_dummy(tmp_path):
    root, proc = _env(tmp_path, names=("lo", "dummy0"), flags="0x1")
    with pytest.raises(HTTPException):
        g._offline_network(root, proc)

def test_routed(tmp_path):
    root, proc = _env(tmp_path, names=("lo", "dummy0"), route_if="eth0")
    with pytest.raises(HTTPException):
        g._offline_network(root, proc)

def test_bad_symlink(tmp_path):
    root, proc = _env(tmp_path, names=("lo", "dummy0"), bad_link=True)
    with pytest.raises(HTTPException):
        g._offline_network(root, proc)

def test_missing_flags(tmp_path):
    root, proc = _env(tmp_path, names=("lo", "dummy0"), no_flags=True)
    with pytest.raises(HTTPException):
        g._offline_network(root, proc)
