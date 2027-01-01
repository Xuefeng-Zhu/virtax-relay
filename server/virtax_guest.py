"""virtax_guest: single-use offline static Next.js validation guest (NDJSON stdin/stdout)."""
import contextlib, hashlib, json, os, resource, stat, subprocess, sys, tempfile, time
from pathlib import Path, PurePosixPath
from fastapi import HTTPException
from . import flow_browser, flow_source
from . import flow_build as kit
MAX_LINE, MAX_STEPS, RUN_TIMEOUT = 3 * 1024 * 1024, 24, 130
MAX_FILES, MAX_BYTES = 512, 64 * 1024 * 1024
CONSUMED = Path("/var/lib/relay/consumed")
ACTION_OPS, JOB_KEYS = {"click", "fill", "select", "reload", "enter"}, {"snapshot", "path", "text", "step", "nonce"}


def _require(cond, status, detail):
    if not cond:
        raise HTTPException(status_code=status, detail=detail)


def _offline_network(root=Path("/sys/class/net"), proc=Path("/proc/net")):
    try:
        entries = {p.name: p for p in root.iterdir()}
        _require("lo" in entries, 400, "lo missing")
        names = set(entries)
        if names == {"lo"}:
            return
        bond = entries.get("bonding_masters")
        if bond is not None:
            _require(stat.S_ISREG(bond.lstat().st_mode), 400, "bad bonding_masters")
            names.discard("bonding_masters")
        names.discard("lo")
        inert = {"bond0", "dummy0", "ifb0", "ifb1", "sit0", "tunl0"}
        _require(names <= inert, 400, "unknown interface")
        base = root.parent.parent / "devices/virtual/net"
        for name in names:
            p = entries[name]
            _require(p.is_symlink(), 400, "interface not symlink")
            _require(p.resolve(strict=True) == base / name, 400, "bad interface symlink")
            for attr in ("device", "master"):
                try:
                    (p / attr).lstat()
                except FileNotFoundError:
                    continue
                _require(False, 400, f"interface has {attr}")
            flags = int((p / "flags").read_text().strip(), 16)
            _require(flags & 0x10041 == 0, 400, "interface active")
        route_lines = (proc / "route").read_text().splitlines()
        _require(route_lines and route_lines[0].startswith("Iface"), 400, "bad route header")
        for line in route_lines[1:]:
            parts = line.split()
            if parts:
                _require(len(parts) == 11 and parts[0] == "lo", 400, "non-lo route")
        for line in (proc / "ipv6_route").read_text().splitlines():
            parts = line.split()
            if parts:
                _require(len(parts) == 10 and parts[-1] == "lo", 400, "non-lo ipv6 route")
        for line in (proc / "if_inet6").read_text().splitlines():
            parts = line.split()
            if parts:
                _require(len(parts) == 6 and parts[-1] == "lo", 400, "non-lo address")
    except (OSError, ValueError, RuntimeError) as e:
        _require(False, 400, f"offline network preflight failed: {e}")


def _preconditions():
    _require(sys.platform.startswith("linux") and os.getuid() != 0, 400, "bad host")
    _offline_network()
    try:
        os.close(os.open(CONSUMED, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except OSError as exc:
        _require(False, 409 if isinstance(exc, FileExistsError) else 500, "consumed marker")


def _read_msg():
    line = sys.stdin.buffer.readline(MAX_LINE + 1)
    msg = None
    with contextlib.suppress(ValueError):
        msg = json.loads(line)
    _require(bool(line) and len(line) <= MAX_LINE and isinstance(msg, dict), 400, "invalid message")
    return msg


def _emit(obj):
    print(json.dumps(obj, separators=(",", ":")), flush=True)

_FORBIDDEN = {"node_modules", ".virtax", "dist", "build", ".next", "out", "coverage", "__pycache__", ".git"}


def _resolve_rel(snapshot, path):
    root = snapshot.get("root") or ""
    rel = path.removeprefix(root)
    p = PurePosixPath(rel)
    if p.is_absolute() or not rel or any(part in ("", ".", "..") for part in p.parts):
        _require(False, 400, "invalid source path")
    if any(part in _FORBIDDEN or ".config." in part for part in p.parts):
        _require(False, 400, "invalid source path")
    norm = p.as_posix()
    _require(norm == rel, 400, "invalid source path")
    return norm


def _check_rel(snapshot, path):
    _require(isinstance(path, str) and bool(path) and not path.startswith(("/", "-")) and "\\" not in path
             and all(s not in ("", ".", "..") for s in path.split("/")), 400, "invalid path")
    rel = None
    with contextlib.suppress(Exception):
        rel = str(kit._rel(snapshot, path)).lstrip("/")
    _require(rel == _resolve_rel(snapshot,path), 400, "invalid path")


def _validate_job(msg):
    _require(set(msg) == JOB_KEYS, 400, "invalid job keys")
    nonce, step, snapshot, path, text = (msg[k] for k in ("nonce", "step", "snapshot", "path", "text"))
    _require(isinstance(nonce, str) and len(nonce) == 64 and all(c in "0123456789abcdef" for c in nonce), 400, "invalid nonce")
    _require(isinstance(snapshot, dict), 400, "invalid snapshot")
    edited = step in ("B1", "B2")
    ok = (path is None and text is None) if step == "A1" else (edited and isinstance(path, str) and isinstance(text, str))
    _require(ok, 400, "invalid step or job shape")
    flow_source.validate(snapshot)
    files = snapshot.get("files")
    for name in (files if isinstance(files, dict) else {}): _check_rel(snapshot, name)
    if edited:
        _check_rel(snapshot, path)
        from . import flow_patch

        _require(
            path in snapshot["editable"] and path in snapshot["files"],
            400,
            "path is not editable in this snapshot",
        )
        _require(
            isinstance(text, str) and len(text) > 0 and text != snapshot["files"][path],
            400,
            "edit must be a nonempty string that changes the file",
        )
        _require(
            len(text.encode("utf-8")) <= 60000,
            400,
            "edit exceeds the 60000 utf-8 byte limit",
        )
        flow_patch._run_check(path, snapshot["files"][path], text)

    source = text if edited else snapshot.get("text")
    _require(isinstance(source, str), 400, "invalid source text")
    return nonce, snapshot, path, text, source


_RELAY_ROOT = Path("/var/lib/relay")


def _job_directory() -> tempfile.TemporaryDirectory:
    root = _RELAY_ROOT
    if root.is_symlink() or not root.is_dir():
        raise NotADirectoryError(f"{root} must be a real directory, not a symlink")
    return tempfile.TemporaryDirectory(prefix="task-", dir=root)


def _toolchain(home: Path, tmp: Path):
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "LANG": "C.UTF-8",
        "CI": "1",
        "NODE_ENV": "production",
        "NEXT_TELEMETRY_DISABLED": "1",
        "npm_config_offline": "true",
    }
    npm = [
        "/usr/bin/npm", "ci", "--include=dev", "--offline",
        "--cache", "/opt/relay/cache", "--ignore-scripts",
        "--no-audit", "--no-fund",
    ]
    build_argv = [
        "/usr/bin/node", "node_modules/next/dist/bin/next", "build", "--webpack",
    ]
    return env, npm, build_argv


def main():
    _preconditions()
    os.environ.clear()
    os.environ.update(
        {
            "HOME": "/var/lib/relay",
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
        }
    )
    os.umask(0o077)
    nonce, snapshot, path, text, source = _validate_job(_read_msg())
    with _job_directory() as td:
        base = Path(td)
        home, tmp, root = base / "home", base / "tmp", base / "app"
        for d in (home, tmp, root): d.mkdir()
        kit._stage(snapshot, root, path, text)
        kit._write_configs(root)
        kit._copy_kit(root)
        _require(not kit._find_tailwind_css(root), 415, "tailwind css unsupported")
        env, npm, build_argv = _toolchain(home, tmp)

        def _limits():
            resource.setrlimit(resource.RLIMIT_CPU, (RUN_TIMEOUT, RUN_TIMEOUT + 5))
            resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))

        started = time.monotonic()
        for argv in (npm, build_argv):
            subprocess.run(argv, cwd=str(root), env=env, timeout=RUN_TIMEOUT, check=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=_limits)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        out, index = root / "out", root / "out" / "index.html"
        st = None
        with contextlib.suppress(OSError):
            st = index.lstat()
        _require(st is not None and stat.S_ISREG(st.st_mode) and out.is_dir() and not out.is_symlink(), 500, "invalid export")
        nfiles = nbytes = routes = 0
        for p in out.rglob("*"):
            _require(not p.is_symlink(), 500, "symlink in export")
            if p.is_file():
                nfiles, nbytes = nfiles + 1, nbytes + p.stat().st_size
                routes += p.suffix == ".html"
        _require(0 < routes and nfiles <= MAX_FILES and nbytes <= MAX_BYTES, 500, "export limits exceeded")
        build = {"index_sha256": hashlib.sha256(index.read_bytes()).hexdigest(),
                 "source_sha256": hashlib.sha256(source.encode()).hexdigest(), "elapsed_ms": elapsed_ms, "routes": routes}
        with flow_browser.Browser(out, base / "shots") as b:
            _emit({"nonce": nonce, "build": build, "frame": b.frames[-1]})
            for index in range(MAX_STEPS + 1):
                action = _read_msg()
                op = action.get("op")
                if op == "stop" and action == {"op": "stop"}:
                    _emit({"nonce": nonce, "closed": True})
                    return 0
                _require(op in ACTION_OPS, 400, "invalid op")
                _require(index < MAX_STEPS, 400, "step limit exceeded")
                b.step(action)
                _emit({"nonce": nonce, "frame": b.frames[-1]})
            _require(False, 400, "step budget exhausted")
    return 1
if __name__ == "__main__":
    try:
        code = main()
    except BaseException: code = 1
    sys.exit(code)
