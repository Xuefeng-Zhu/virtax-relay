"""Public journey broker: one operator, one confirmation, one run.

Run with: python -m server.journey_broker
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from pathlib import Path

import uvicorn

from . import agents, journey_loop
from .access import Access
from .form_broker import _AUTHORIZE_RE, FormGate, _emit, _stdin_lines

_REFUSED_ENV = ("RELAY_DATABASE_URL", "RELAY_OPERATORS_FILE", "RELAY_PUBLIC_AGENT")


def attach(service, pair):
    """Install the journey gate on a workstreams service and start listening."""
    if not isinstance(pair, agents.Pair) or not pair.check():
        raise TypeError("attach requires a verified agents.Pair")
    service.form_gate = gate = FormGate(service)
    gate.journey = True
    gate.agents = pair
    threading.Thread(target=_listen, args=(service, gate), daemon=True).start()
    return gate


def _listen(service, gate):
    import sys

    lines = iter(_stdin_lines(sys.stdin.fileno()))
    for line in lines:
        try:
            m = _AUTHORIZE_RE.fullmatch(line)
            if m is None:
                raise ValueError("malformed request")
            stream_id, digest = m.group(1), m.group(2)
            v = service.get(Access("atlas", "owner", fleet=True), stream_id)["versions"][-1]
            if v["snapshot"]["schema"] != "journey/1":
                raise ValueError("unsupported schema")
            if v["stage"] != "approved":
                raise ValueError("spec not approved")
            if v["digest"] != digest:
                raise ValueError("digest mismatch")
            if v["blueprint"] != "github_form":
                raise ValueError("unsupported blueprint")
            journey_loop.validate_spec(v)
            agents.require(gate, v)
            _emit(
                {
                    "agents": v["agents"],
                    "revision": v["snapshot"]["revision"],
                    "path": v["snapshot"]["path"],
                    "repo": v["snapshot"]["repo"],
                    "field_id": v["field_id"],
                    "brief": v["brief"],
                    "question": v["question"],
                    "journey": v["journey"],
                    "examples": v["examples"],
                    "repair": v["repair"],
                    "scope": "one native field only",
                    "warning": "Up to six CLI sessions. Confirm zero additional cost and no external submissions. Type CONFIRM PUBLIC to authorize this plan once.",
                }
            )
            if next(lines, None) == "CONFIRM PUBLIC":
                _emit({"authorized": gate.authorize(stream_id, digest)})
            else:
                _emit({"authorized": False})
        except Exception:
            _emit({"error": "request rejected: invalid, expired, or unauthorized"})
            continue


def main(argv=None):
    parser = argparse.ArgumentParser(prog="journey_broker")
    parser.add_argument("--port", type=int, default=8794)
    parser.add_argument("--confirm-vibe-pro", action="store_true")
    agents.add_arguments(parser)
    args = parser.parse_args(argv)
    pair = agents.from_args(parser, args)

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("journey_broker requires an interactive stdin and stdout")
    for name in _REFUSED_ENV:
        if os.environ.get(name):
            parser.error(f"refusing to run with {name} configured")
    os.environ["RELAY_PUBLIC_IMPORT"] = "1"

    from . import app, local, receiver

    directory = Path.cwd() / ".local" / "journey"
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


if __name__ == "__main__":
    main()
