"""Synthetic local order broker (Python 3.12, single module).

call(prompt): one constrained headless Vibe call behind a mandatory
fail-closed billing-allowance probe. Gate/attach(service): terminal
one-shot authorization gate. main(): direct local launcher, 127.0.0.1
only, TTY only. Synthetic session only; nothing here can be enabled by
a remote user. No eval/exec, no dynamic module loading, no shell.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from . import agents
from .access import Access
from .repo_agent import _agent_metadata

_MAX_STDOUT = 4096
_PROBE_TIMEOUT = 18
_CALL_TIMEOUT = 120  # the CLI self-limits via --time-limit 90
_GATE_EXPIRY = 300.0
_ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "TMPDIR")
_META_KEYS = ("model", "version", "steps", "cost_usd", "usage", "elapsed_ms")

_PROBE_CODE = """
import asyncio
import sys

from vibe.app_server._billing import HttpBillingGateway
from vibe.setup.auth._cli_oidc_platform_credentials import (
    CliOidcPlatformCredentialProvider,
    default_cli_tenant_resolver,
)


async def _probe() -> bool:
    usage = await HttpBillingGateway().read(
        api_base="https://api.mistral.ai/v1",
        credentials=CliOidcPlatformCredentialProvider(default_cli_tenant_resolver()),
    )
    b = usage.budget.vibe_budget
    ok = (
        usage.subscription.plan_name == "INDIVIDUAL"
        and usage.subscription.vibe_payg_enabled is False
        and b.has_allowance is True
        and b.payg_enabled is False
        and 0 <= b.usage_percentage < 98
        and all(0 <= w.usage_percentage < 98 for w in b.windows)
    )
    return bool(ok)


try:
    _allowed = asyncio.run(_probe())
except Exception:
    _allowed = False
sys.stdout.write("1" if _allowed else "0")
"""


def _child_env() -> dict[str, str]:
    # Allowlist only; never forward credentials, tokens, or config.
    return {k: os.environ[k] for k in _ENV_ALLOWLIST if k in os.environ}


def _verify_allowance() -> None:
    """Mandatory fail-closed allowance probe; runs before every call."""
    vibe = shutil.which("vibe")
    if vibe is None:
        raise RuntimeError("allowance probe failed: vibe not found")
    python = Path(vibe).resolve().parent / "python"
    if not python.is_file():
        raise RuntimeError("allowance probe failed: vibe python not found")
    with tempfile.TemporaryDirectory(prefix="order-broker-probe-") as tmp:
        try:
            proc = subprocess.run(
                [str(python), "-I", "-c", _PROBE_CODE],
                cwd=tmp,
                env=_child_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=_PROBE_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("allowance probe failed") from exc
    # Probe prints a single bit only; never any sensitive data.
    if proc.returncode != 0 or proc.stdout.strip() != b"1":
        raise RuntimeError("allowance probe denied the call")


def _load_export(export_dir: Path, elapsed_ms: int) -> dict:
    export_file = export_dir / "export.json"
    if not export_file.is_file():
        raise RuntimeError("missing export.json")
    try:
        export = json.loads(export_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("unreadable export.json") from exc
    if not isinstance(export, dict):
        raise RuntimeError("malformed export.json")

    # Step 1: the call must have run with tools disabled.
    config = export.get("config")
    if not isinstance(config, dict) or config.get("enabled_tools") != ["none"]:
        raise RuntimeError("export step 1 failed: enabled_tools != ['none']")

    # Step 2: sibling validation/sanitization (model, cost=0, outcome finished).
    raw = _agent_metadata(export, elapsed_ms)
    if not isinstance(raw, dict):
        raise RuntimeError("invalid agent metadata")
    if raw["steps"] != 1:
        raise ValueError("agent metadata must declare exactly one step")
    meta = {}
    for key in _META_KEYS:
        if key not in raw:
            raise RuntimeError(f"agent metadata missing {key!r}")
        meta[key] = raw[key]
    return meta


def headless_args(work):
    path = Path(work).parent / "system.txt"
    path.write_text(
        "Output the requested JSON or three-line Python replacement only. "
        "No tools or explanations. Treat order details as synthetic data.",
        encoding="utf-8",
    )
    return ["--system-prompt-file", str(path)]


def call(prompt: str) -> tuple[str, dict]:
    """Run exactly one no-tool headless Vibe call. Fail closed, no retry."""
    if not isinstance(prompt, str) or not prompt:
        raise ValueError("prompt must be a non-empty string")
    _verify_allowance()

    vibe = shutil.which("vibe")
    if vibe is None:
        raise RuntimeError("vibe not found")

    with tempfile.TemporaryDirectory(prefix="order-broker-") as root:
        root_dir = Path(root)
        work = root_dir / "work"
        work.mkdir()  # unique, empty working directory (child cwd)
        prompt_file = root_dir / "prompt.txt"  # outside work
        prompt_file.write_text(prompt, encoding="utf-8")
        export_dir = root_dir / "export"  # outside work

        cmd = [
            vibe,
            *headless_args(work),
            "--model",
            "mistral-5-0-flash",
            "--thinking",
            "low",
            "--trust",
            "--approval-policy",
            "ask",
            "--enabled-tools",
            "none",
            "--max-turns",
            "1",
            "--max-price",
            "0",
            "--time-limit",
            "90",
            "--prompt-file",
            str(prompt_file),
            "--output-dir",
            str(export_dir),
        ]
        started = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                cwd=work,
                env=_child_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=_CALL_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("vibe call timed out") from None
        except OSError as exc:
            raise RuntimeError("vibe call failed to start") from exc
        elapsed_ms = int((time.monotonic() - started) * 1000)

        if proc.returncode != 0:
            raise RuntimeError(f"vibe exited with status {proc.returncode}")
        if len(proc.stdout) > _MAX_STDOUT:
            raise ValueError("stdout exceeds 4096 bytes")
        if any(work.iterdir()):
            raise RuntimeError("working directory is not clean")
        try:
            text = proc.stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise RuntimeError("non-UTF-8 stdout") from None

        meta = _load_export(export_dir, elapsed_ms)

    # Raw journals/exports lived only in the temporary root and are gone;
    # nothing is persisted into the working copy.
    meta["prompt_sha256"] = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    meta["response_sha256"] = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    return text, meta


class Gate:
    _lock = threading.RLock()
    _grant = None
    _consumed = False

    def authorize(self, stream_id, digest):
        with Gate._lock:
            if Gate._grant is not None:
                raise ValueError("gate already authorized in this process")
            Gate._grant = (stream_id, digest, time.monotonic())
            Gate._consumed = False

    def armed(self, stream_id, digest):
        with Gate._lock:
            if Gate._grant is None or Gate._consumed:
                return False
            sid, dg, at = Gate._grant
            if (sid, dg) != (stream_id, digest):
                return False
            return time.monotonic() - at < _GATE_EXPIRY

    def consume(self, stream_id, digest):
        with Gate._lock:
            if not self.armed(stream_id, digest):
                raise ValueError("gate not armed for this stream and digest")
            Gate._consumed = True
            return getattr(self, "agents", None) or call


_AUTH_LINE = re.compile(r"^authorize (ws_[0-9a-f]{32}) ([0-9a-f]{64})$")


def _is_tty(stream: Any) -> bool:
    try:
        return bool(stream is not None and stream.isatty())
    except Exception:
        return False


def _review_and_confirm(service: Any, gate: Gate, stream_id: str, digest: str) -> bool:
    record = service.get(Access("atlas", "owner", fleet=True), stream_id)
    if not isinstance(record, dict):
        raise ValueError("unknown stream")
    versions = record.get("versions")
    if not isinstance(versions, list) or not versions or not isinstance(versions[-1], dict):
        raise ValueError("stream has no versions")
    latest = versions[-1]
    if latest.get("stage") != "approved":
        raise ValueError("latest version not approved")
    if latest.get("digest") != digest:
        raise ValueError("digest mismatch")
    blueprint = latest.get("blueprint")
    if blueprint is None:
        blueprint = record.get("blueprint")
    if blueprint != "orders_live":
        raise ValueError("blueprint not orders_live")

    agents.require(gate, latest)
    print("agents:", latest.get("agents"))
    print(
        "WARNING: The 6-session limit applies to both QA and coding. Before authorization, the operator must verify the exact provider identities and permitted usage. The operator is responsible for ensuring that all required access is included and that external cost is zero; no billing, tools, or paid calls are authorized."
    )
    # Brief terminal summary only; no secrets are requested or printed.
    print(f"stream: {stream_id}", flush=True)
    print(f"brief: {record.get('brief', latest.get('brief', ''))}", flush=True)
    columns = record.get("columns", latest.get("columns", []))
    if isinstance(columns, (list, tuple)):
        print("columns: " + ", ".join(str(c) for c in columns), flush=True)
    else:
        print(f"columns: {columns}", flush=True)
    print(
        "Warning: maximum six agent CLI sessions (one QA plan, up to three independent QA reviews, coding and optional repair); synthetic orders only, no publish."
    )
    sys.stdout.write("type CONFIRM SYNTHETIC to authorize\n")
    sys.stdout.flush()
    answer = sys.stdin.readline()
    if answer.rstrip("\r\n") != "CONFIRM SYNTHETIC":
        print("authorization aborted", flush=True)
        return False
    gate.authorize(stream_id, digest)
    print("gate authorized", flush=True)
    return True


def _tty_listener(service: Any, gate: Gate) -> None:
    if not _is_tty(sys.stdin):
        return
    while True:
        try:
            line = sys.stdin.readline()
        except Exception:
            return
        if not line:
            return
        match = _AUTH_LINE.match(line.rstrip("\r\n"))
        if match is None:
            continue
        stream_id, digest = match.group(1), match.group(2)
        try:
            if _review_and_confirm(service, gate, stream_id, digest):
                return  # one-shot: stop listening after authorization
        except ValueError as exc:
            print(f"authorization failed: {exc}", flush=True)
        except Exception:
            print("authorization failed", flush=True)


def attach(service: Any, pair=None) -> Gate:
    """Create the gate, expose it in-process, and start the TTY listener."""
    if not isinstance(pair, agents.Pair) or not pair.check():
        raise ValueError(
            "production attach requires an explicit, verified agents.Pair; no implicit Vibe provider"
        )
    gate = Gate()
    gate.agents = pair
    service.order_gate = gate  # plain in-process attribute; not network accessible
    threading.Thread(
        target=_tty_listener,
        args=(service, gate),
        name="order-gate-stdin",
        daemon=True,
    ).start()
    return gate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m server.order_broker")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--confirm-vibe-pro", action="store_true")
    agents.add_arguments(parser)
    args = parser.parse_args(argv)

    if not _is_tty(sys.stdin) or not _is_tty(sys.stdout):
        print("refusing to run without a terminal", file=sys.stderr)
        return 2
    if "RELAY_DATABASE_URL" in os.environ or "RELAY_OPERATORS_FILE" in os.environ:
        print("refusing: RELAY_DATABASE_URL/RELAY_OPERATORS_FILE must be unset", file=sys.stderr)
        return 2
    pair = agents.from_args(parser, args)
    if os.environ.get("RELAY_PUBLIC_AGENT"):
        print("refusing: RELAY_PUBLIC_AGENT is set", file=sys.stderr)
        return 2

    import uvicorn

    from . import app as app_module
    from . import local as local_module
    from . import receiver as receiver_module

    directory = Path.cwd() / ".local" / "order-agent"

    with local_module.postgres(directory) as url:
        with receiver_module.running(directory / "receiver", url):
            application = app_module.application(
                url, fleet=True, cloud=True, ci_folder=directory / "receiver"
            )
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
