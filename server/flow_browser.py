import base64
import hashlib
import json
import os
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from . import shop_seal

LINE_LIMIT = 120 * 1024
PNG_LIMIT = 2 * 1024 * 1024
DEADLINE = 24.0
FRAME_KEYS = {"seq", "action", "path", "text", "controls", "errors", "sha256", "areas", "text_sha256"}
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "flow-browser.cjs"


class Browser:
    """Context manager driving scripts/flow-browser.cjs against a static export."""

    def __init__(self, root, folder):
        self.root = Path(root).resolve()
        self.folder = Path(folder)
        self.frames = []
        self._proc = None
        self._sel = None
        self._buf = b""
        self._next_seq = 0
        self._tmp = None

    def __enter__(self):
        if not self.root.is_dir():
            raise NotADirectoryError(str(self.root))
        if self.folder.exists():
            raise FileExistsError(f"refusing existing folder: {self.folder}")
        self.folder.mkdir(parents=True)
        node = shutil.which("node")
        if node is None:
            raise RuntimeError("node not found on PATH")
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        home = tmp / "home"
        home.mkdir()
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "TMPDIR": str(tmp),
            "LANG": "C.UTF-8",
        }
        self._proc = subprocess.Popen(
            [str(Path(node).resolve()), str(SCRIPT), str(self.root), str(self.folder)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(tmp),
            env=env,
            start_new_session=True,
        )
        self._sel = selectors.DefaultSelector()
        self._sel.register(self._proc.stdout, selectors.EVENT_READ)
        try:
            self._recv({"op": "start"})
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def step(self, action):
        if not isinstance(action, dict):
            raise TypeError("action must be a dict")
        self._send(action)
        if action.get("op") == "stop":
            return None
        return self._recv(action)

    def close(self):
        proc, self._proc = self._proc, None
        if self._sel is not None:
            self._sel.close()
            self._sel = None
        if proc is not None:
            try:
                if proc.poll() is None and proc.stdin is not None:
                    try:
                        proc.stdin.write(b'{"op":"stop"}\n')
                        proc.stdin.flush()
                        proc.stdin.close()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                for stream in (proc.stdin, proc.stdout):
                    if stream is not None and not stream.closed:
                        try:
                            stream.close()
                        except OSError:
                            pass
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None

    def _send(self, action):
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise RuntimeError("browser is not running")
        proc.stdin.write(json.dumps(action).encode("utf-8") + b"\n")
        proc.stdin.flush()

    def _recv(self, action):
        frame = self._parse(self._read_line(), action)
        self._attach_png(frame)
        self.frames.append(frame)
        return frame

    def _read_line(self):
        proc = self._proc
        if proc is None or proc.stdout is None or self._sel is None:
            raise RuntimeError("browser is not running")
        fd = proc.stdout.fileno()
        deadline = time.monotonic() + DEADLINE
        while True:
            idx = self._buf.find(b"\n")
            if idx >= 0:
                line, self._buf = self._buf[:idx], self._buf[idx + 1 :]
                if len(line) > LINE_LIMIT:
                    raise ValueError("frame line exceeds 120 KB")
                return line
            if len(self._buf) > LINE_LIMIT:
                raise ValueError("frame line exceeds 120 KB")
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._sel.select(remaining):
                raise TimeoutError("24s deadline exceeded waiting for frame")
            chunk = os.read(fd, 65536)
            if not chunk:
                raise EOFError(f"child closed stdout (rc={proc.poll()})")
            self._buf += chunk

    def _parse(self, line, action):
        try:
            frame = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid frame JSON: {exc}") from exc
        if not isinstance(frame, dict) or set(frame) != FRAME_KEYS:
            raise ValueError("unknown frame structure")
        seq = frame["seq"]
        if isinstance(seq, bool) or not isinstance(seq, int) or seq != self._next_seq:
            raise ValueError(f"seq mismatch: expected {self._next_seq}, got {seq!r}")
        if not isinstance(frame["action"], dict) or frame["action"] != action:
            raise ValueError("action mismatch")
        path = frame["path"]
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or path.startswith("//")
            or ".." in path.split("/")
        ):
            raise ValueError(f"invalid path: {path!r}")
        if not isinstance(frame["text"], str):
            raise ValueError("text must be a str")
        if not isinstance(frame["controls"], list):
            raise ValueError("controls must be a list")
        errors = frame["errors"]
        if not isinstance(errors, list):
            raise ValueError("errors must be a list")
        if errors:
            raise RuntimeError(f"child reported errors: {errors}")
        sha = frame["sha256"]
        if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValueError("invalid sha256 hex")
        self._next_seq += 1
        return frame

    def _attach_png(self, frame):
        p = self.folder / f"{frame['seq']}.png"
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            raise ValueError(f"missing png: {p}") from None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ValueError(f"refusing non-regular png: {p}")
        if st.st_size > PNG_LIMIT:
            raise ValueError("png exceeds 2 MB")
        raw = p.read_bytes()
        if len(raw) > PNG_LIMIT:
            raise ValueError("png exceeds 2 MB")
        if hashlib.sha256(raw).hexdigest() != frame["sha256"]:
            raise ValueError("png sha256 mismatch")
        shop_seal.check_png(raw)
        frame["png"] = base64.b64encode(raw).decode("ascii")
