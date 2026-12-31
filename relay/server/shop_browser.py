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


class Browser:
    """Context manager driving project/scripts/shop-browser.cjs frame by frame."""

    MAX_LINE = 80000  # max bytes of one JSON frame line
    MAX_FRAMES = 16  # max frames kept in self.frames
    MAX_PNG = 1500000  # max screenshot size (1.5MB)
    TIMEOUT = 24.0  # seconds to wait for one frame line
    STOP_TIMEOUT = 5.0  # seconds to wait for clean exit on ["stop"]
    PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

    def __init__(self, root: Path, folder: Path):
        self.root = Path(root)
        self.folder = Path(folder)
        self.frames = []
        self.proc = None
        self._home = None

    # ---------------------------------------------------------- lifecycle

    def __enter__(self):
        try:
            self._launch()
            self._read_frame(["start"])
            return self
        except Exception:
            self._shutdown()
            self._cleanup()
            raise

    def __exit__(self, exc_type, exc, tb):
        try:
            self._shutdown()
        finally:
            self._cleanup()
        return False

    def _launch(self):
        project = Path(__file__).resolve().parents[1]
        node = shutil.which("node")
        if not node:
            raise RuntimeError("node executable not found on PATH")
        node = str(Path(node).resolve())
        self.folder.mkdir(parents=True, exist_ok=False)
        self._home = Path(tempfile.mkdtemp(prefix=".shop-browser-home-", dir=str(self.folder.parent)))
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(self._home),
            "TMPDIR": "/tmp",
            "LANG": "en_US.UTF-8",
        }
        self.proc = subprocess.Popen(
            [
                node,
                str(project / "scripts" / "shop-browser.cjs"),
                str(self.root / "out"),
                str(self.folder),
                "1280",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )

    def _shutdown(self):
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        try:
            self._send(["stop"])
            proc.wait(timeout=self.STOP_TIMEOUT)
        except Exception:
            self._kill_group()
        if proc.poll() is None:
            self._kill_group()

    def _kill_group(self):
        proc = self.proc
        if proc is None:
            return
        try:
            pgid = os.getpgid(proc.pid)
        except Exception:
            pgid = proc.pid
        try:
            os.killpg(pgid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=self.STOP_TIMEOUT)
        except Exception:
            pass

    def _cleanup(self):
        proc = self.proc
        if proc is not None:
            for stream in (proc.stdin, proc.stdout):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
            self.proc = None
        if self._home is not None:
            shutil.rmtree(str(self._home), ignore_errors=True)
            self._home = None

    # ---------------------------------------------------------- protocol

    def step(self, *args):
        action = self._normalize(args)
        self._send(action)
        return self._read_frame(action)

    @staticmethod
    def _normalize(args):
        items = list(args)
        if items == ["reload"]:
            return ["reload"]
        if len(items) == 2 and items[0] == "click" and type(items[1]) is int:
            return ["click", items[1]]
        if len(items) == 3 and items[0] == "select" and type(items[1]) is int and type(items[2]) is str:
            return ["select", items[1], items[2]]
        raise RuntimeError("invalid step arguments: %r" % (items,))

    def _send(self, action):
        proc = self.proc
        if proc is None or proc.stdin is None:
            raise RuntimeError("browser process is not running")
        if proc.poll() is not None:
            raise RuntimeError("browser process exited unexpectedly")
        line = json.dumps(action).encode("utf-8") + b"\n"
        try:
            proc.stdin.write(line)
            proc.stdin.flush()
        except Exception as exc:
            raise RuntimeError("failed writing to browser process: %s" % exc)

    def _read_line(self):
        proc = self.proc
        if proc is None or proc.stdout is None:
            raise RuntimeError("browser process is not running")
        fd = proc.stdout.fileno()
        sel = selectors.DefaultSelector()
        try:
            sel.register(fd, selectors.EVENT_READ)
            buf = b""
            deadline = time.monotonic() + self.TIMEOUT
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("timed out waiting for browser frame")
                if not sel.select(remaining):
                    raise RuntimeError("timed out waiting for browser frame")
                chunk = os.read(fd, 65536)
                if not chunk:
                    raise RuntimeError("browser process closed its stdout")
                buf += chunk
                newline = buf.find(b"\n")
                if newline != -1:
                    line = buf[:newline]
                    if len(line) > self.MAX_LINE:
                        raise RuntimeError("frame line exceeds %d bytes" % self.MAX_LINE)
                    return line
                if len(buf) > self.MAX_LINE:
                    raise RuntimeError("frame line exceeds %d bytes" % self.MAX_LINE)
        finally:
            sel.close()

    def _read_frame(self, action):
        if len(self.frames) >= self.MAX_FRAMES:
            raise RuntimeError("frame limit (%d) reached" % self.MAX_FRAMES)
        line = self._read_line()
        try:
            frame = json.loads(line.decode("utf-8"))
        except Exception:
            raise RuntimeError("browser sent an invalid JSON frame")
        if not isinstance(frame, dict):
            raise RuntimeError("browser frame is not a JSON object")
        if frame.get("action") != action:
            raise RuntimeError("unexpected frame action: %r" % (frame.get("action"),))
        seq = len(self.frames)
        if frame.get("seq") != seq:
            raise RuntimeError("unexpected frame seq: %r" % (frame.get("seq"),))
        if frame.get("error"):
            raise RuntimeError("browser frame error: %r" % (frame.get("error"),))
        if frame.get("errors"):
            raise RuntimeError("browser frame errors: %r" % (frame.get("errors"),))
        url = frame.get("url")
        if not isinstance(url, str) or not url.startswith("/shopfront-next/"):
            raise RuntimeError("unexpected frame url: %r" % (url,))
        frame["png"] = self._read_png(seq, frame.get("sha256"))
        self.frames.append(frame)
        return frame

    def _read_png(self, seq, expected_sha):
        path = self.folder / ("%03d.png" % seq)
        try:
            st = os.lstat(str(path))
        except OSError:
            raise RuntimeError("screenshot missing: %s" % path)
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError("screenshot is not a regular file: %s" % path)
        if st.st_size > self.MAX_PNG:
            raise RuntimeError("screenshot too large: %s" % path)
        with open(str(path), "rb") as handle:
            data = handle.read(self.MAX_PNG + 1)
        if len(data) > self.MAX_PNG:
            raise RuntimeError("screenshot too large: %s" % path)
        if not data.startswith(self.PNG_MAGIC):
            raise RuntimeError("screenshot is not a PNG: %s" % path)
        digest = hashlib.sha256(data).hexdigest()
        if expected_sha != digest:
            raise RuntimeError("screenshot sha256 mismatch: %s" % path)
        return base64.b64encode(data).decode("ascii")
