"""Private public-app launcher. Shares the single-use TTY gate with the form lane."""

import argparse
import os
import sys
import threading
from pathlib import Path

import uvicorn

from . import agents
from .form_broker import _AUTHORIZE_RE, _emit, _stdin_lines
from .form_broker import FormGate as AppGate

CONFIRM_PHRASE = "CONFIRM APP"


def _handle_authorize(service, gate, stream_id, digest, lines):
    from . import app_policy
    from .access import Access

    v = service.get(Access("atlas", "owner", fleet=True), stream_id)["versions"][-1]
    app_policy.validate_spec(v)
    if not (v["stage"] == "approved" and v["digest"] == digest and v["blueprint"] == "github_app"):
        raise ValueError("unauthorized version")
    agents.require(gate, v)
    _emit(
        {
            "agents": v.get("agents"),
            "usage": "WARNING: The 6-session limit applies to both QA and coding. Before authorization, the operator must verify the exact provider identities and permitted usage. The operator is responsible for ensuring that all required access is included and that external cost is zero; no billing, tools, or paid calls are authorized.",
        }
    )
    s = v["snapshot"]
    _emit(
        {
            "repo": s["repo"],
            "branch": s["branch"],
            "revision": s["revision"],
            "path": s["path"],
            "adapter": s["adapter"],
            "brief": v["brief"],
            "examples": v["examples"],
        }
    )
    _emit(
        {
            "warning": "npm ci --ignore-scripts on verified files only + mac sandbox build, loopback Chrome, public reducer excerpt and synthetic requirements and observations in up to 6 agent CLI sessions, no publish",
        }
    )
    _emit({"confirm": "type exactly " + CONFIRM_PHRASE + " to authorize"})
    if next(lines, None) == CONFIRM_PHRASE:
        _emit({"authorized": gate.authorize(stream_id, digest)})
    else:
        _emit({"error": "confirmation phrase mismatch"})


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
    """Set service.app_gate to a fresh AppGate and start the TTY listener."""
    if not isinstance(pair, agents.Pair) or not pair.check():
        raise ValueError(
            "production attach requires an explicit, verified agents.Pair; no implicit Vibe provider"
        )
    service.app_gate = AppGate(service)
    service.app_gate.agents = pair
    threading.Thread(
        target=_listen,
        args=(service, service.app_gate),
        name="app-gate-tty-listener",
        daemon=True,
    ).start()
    return service.app_gate


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m server.app_broker",
        description="Private local app broker launcher (127.0.0.1 only).",
    )
    parser.add_argument(
        "--confirm-vibe-pro",
        action="store_true",
        help="required confirmation for the private local launcher",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8793,
        help="local port to serve on (default: 8793)",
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

    directory = Path.cwd() / ".local" / "app-agent"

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
