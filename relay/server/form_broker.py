"""Private local form broker launcher.

Usage:
    python -m server.form_broker --confirm-vibe-pro --port 8791

Requires an interactive stdin/stdout TTY, the explicit --confirm-vibe-pro
flag, and that RELAY_DATABASE_URL, RELAY_OPERATORS_FILE and
RELAY_PUBLIC_AGENT are NOT configured.  RELAY_PUBLIC_IMPORT is fixed to
"1".  Serves only on 127.0.0.1.  No shell, no other auth, no credentials.
"""

import argparse
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

import uvicorn

from . import agents

GRANT_TTL_SECONDS = 300.0
MAX_VIBE_SESSIONS = 6
CONFIRM_PHRASE = "CONFIRM PUBLIC"

_AUTHORIZE_RE = re.compile(r"authorize (ws_[0-9a-f]{32}) ([0-9a-f]{64})")


class FormGate:
    """Strict one-use, 300s monotonic authorization grants.

    Grants are keyed by (stream_id, digest) and expire after
    GRANT_TTL_SECONDS on a monotonic clock.  Each grant may be consumed
    exactly once; a consumed stream+digest pair is never re-armed, even
    when the subsequent response failed.  Authorizing while an unexpired
    grant is already active on the same stream is refused (no overlapping
    active grants).  No credentials are stored here.
    """

    def __init__(self, service=None):
        self._lock = threading.Lock()
        self._service = service
        self._grants = {}  # (stream_id, digest) -> monotonic deadline
        self._consumed = set()  # (stream_id, digest) permanently spent

    def authorize(self, stream_id, digest):
        """Arm a fresh grant.  False if consumed or overlapping active."""
        key = (stream_id, digest)
        now = time.monotonic()
        with self._lock:
            if key in self._consumed:
                return False
            for active_key, deadline in list(self._grants.items()):
                if now >= deadline:
                    del self._grants[active_key]
                elif active_key[0] == stream_id:
                    return False
            self._grants[key] = now + GRANT_TTL_SECONDS
            return True

    def armed(self, stream_id, digest):
        """True while an unexpired, unconsumed grant exists for the pair."""
        key = (stream_id, digest)
        with self._lock:
            deadline = self._grants.get(key)
            if deadline is None:
                return False
            if time.monotonic() >= deadline:
                del self._grants[key]
                return False
            return True

    def consume(self, stream_id, digest):
        import time

        key = (stream_id, digest)
        with self._lock:
            if key in self._consumed:
                raise ValueError("grant already consumed")
            expiry = self._grants.get(key)
            if expiry is None:
                raise ValueError("unarmed grant")
            if time.monotonic() >= expiry:
                raise ValueError("grant expired")
            self._consumed.add(key)
            self._grants.pop(key, None)
        from .order_broker import call

        return getattr(self, "agents", None) or call


def _emit(payload):
    """Print exactly one escaped, ASCII-safe JSON line to the terminal."""
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _stdin_lines(fd):
    """Yield decoded lines via raw os.read (no buffered stdin locks)."""
    buf = b""
    while True:
        while b"\n" not in buf:
            chunk = os.read(fd, 4096)
            if not chunk:
                if buf:
                    yield buf.decode("utf-8", "replace")
                return
            buf += chunk
        raw, buf = buf.split(b"\n", 1)
        yield raw.decode("utf-8", "replace").rstrip("\r")


def _handle_authorize(service, gate, stream_id, digest, lines):
    from . import form_patch
    from .access import Access

    try:
        record = service.get(Access("atlas", "owner", fleet=True), stream_id)
        v = record["versions"][-1]
    except Exception:
        _emit({"error": "record unavailable"})
        return

    if v.get("blueprint") != "github_form":
        _emit({"error": "blueprint is not github_form"})
        return
    if v.get("stage") != "approved":
        _emit({"error": "stage is not approved"})
        return

    try:
        agents.require(gate, v)
    except ValueError as exc:
        _emit({"error": str(exc)})
        return
    _emit(
        {
            "agents": v.get("agents"),
            "usage": "WARNING: The 6-session limit applies to both QA and coding. Before authorization, the operator must verify the exact provider identities and permitted usage. The operator is responsible for ensuring that all required access is included and that external cost is zero; no billing, tools, or paid calls are authorized.",
        }
    )
    snapshot = v.get("snapshot") or {}
    version_digest = v.get("digest")
    if version_digest != digest:
        _emit({"error": "digest does not match the latest version"})
        return

    try:
        display = {
            "repo": snapshot["repo"],
            "branch": snapshot["branch"],
            "revision": snapshot["revision"],
            "path": snapshot["path"],
            "sha256": snapshot["sha256"],
            "tag": form_patch.field(v)["tag"],
            "brief": v["brief"],
            "examples": v["examples"],
        }
    except Exception:
        _emit({"error": "version fields unavailable"})
        return

    _emit(display)
    _emit(
        {
            "warning": (
                "only the public example values shown above, the request and the "
                "selected field, plus edits and observations, are sent across up "
                "to six fresh agent CLI sessions"
            ),
            "max_sessions": MAX_VIBE_SESSIONS,
            "publication": False,
        }
    )
    _emit({"prompt": "type exactly " + CONFIRM_PHRASE + " to authorize"})

    try:
        answer = next(lines)
    except StopIteration:
        return
    if answer != CONFIRM_PHRASE:
        _emit({"error": "confirmation not received; no grant issued"})
        return

    if gate.authorize(stream_id, digest):
        _emit({"authorized": True, "stream": stream_id})
    else:
        _emit({"error": "grant refused"})


def _listen(service, gate):
    """TTY listener: explicit per-plan authorize requests only, then idle."""
    try:
        fd = sys.stdin.fileno()
    except Exception:
        return
    lines = _stdin_lines(fd)
    _emit(
        {
            "listener": "ready",
            "input": "authorize ws_<32 lowercase hex> <64 lowercase hex>",
        }
    )
    for line in lines:
        match = _AUTHORIZE_RE.fullmatch(line)
        if match is None:
            _emit({"error": "expected: authorize ws_<32 lowercase hex> <64 lowercase hex>"})
            continue
        try:
            _handle_authorize(service, gate, match.group(1), match.group(2), lines)
        except Exception:
            _emit({"error": "request failed"})


def attach(service, pair=None):
    """Set service.form_gate to a fresh FormGate and start the TTY listener."""
    if not isinstance(pair, agents.Pair) or not pair.check():
        raise ValueError(
            "production attach requires an explicit, verified agents.Pair; no implicit Vibe provider"
        )
    service.form_gate = FormGate(service)
    service.form_gate.agents = pair
    threading.Thread(
        target=_listen,
        args=(service, service.form_gate),
        name="form-gate-tty-listener",
        daemon=True,
    ).start()
    return service.form_gate


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m server.form_broker",
        description="Private local form broker launcher (127.0.0.1 only).",
    )
    parser.add_argument(
        "--confirm-vibe-pro",
        action="store_true",
        help="required confirmation for the private local launcher",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8791,
        help="local port to serve on (default: 8791)",
    )
    agents.add_arguments(parser)
    args = parser.parse_args(argv)

    pair = agents.from_args(parser, args)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("interactive stdin and stdout are required")
    for name in ("RELAY_DATABASE_URL", "RELAY_OPERATORS_FILE", "RELAY_PUBLIC_AGENT"):
        if os.environ.get(name):
            parser.error(name + " must not be configured for this launcher")

    os.environ["RELAY_PUBLIC_IMPORT"] = "1"

    # Deferred so RELAY_PUBLIC_IMPORT is fixed before any server import.
    from . import app, local, receiver

    directory = Path.cwd() / ".local" / "form-agent"

    with local.postgres(directory) as url, receiver.running(directory / "receiver", url):
        application = app.application(url, fleet=True, cloud=True, ci_folder=directory / "receiver")
        attach(application.state.workstreams, pair)
        uvicorn.run(
            application,
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            proxy_headers=False,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
