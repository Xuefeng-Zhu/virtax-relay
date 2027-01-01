"""Optional free-only OpenCode bridge. Only a synthetic task leaves the host."""

import hashlib
import json
import os
import signal
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from server import workload

MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
ROUTE = "sybil/" + MODEL
API = "https://api.hub.sybil.com/v1"
END = datetime(2027, 1, 1, 17, tzinfo=UTC).timestamp()
GUARD = "4ca54d9774cebc4f99fa67020266cace05da964200497b6c1b7c4261e87b976d"


def require_free(catalog, timestamp):
    matches = [item for item in catalog["data"] if item["id"] == MODEL]
    if len(matches) != 1 or matches[0].get("unbilled") is not True or timestamp + 240 >= END:
        raise RuntimeError("No verified free window for this exact model")


def ask(prompt):
    base = Path.home() / ".config/opencode"
    cfg = json.loads((base / "opencode.json").read_text())
    plugin = base / "plugins/sybil-free-only.js"
    if (
        cfg["provider"]["sybil"]["options"] != {"baseURL": API}
        or hashlib.sha256(plugin.read_bytes()).hexdigest() != GUARD
    ):
        raise RuntimeError("Expected the reviewed Sybil free-only configuration")
    catalog = subprocess.check_output(
        [
            "/usr/bin/curl",
            "-qfsS",
            "--proto",
            "=https",
            "--max-time",
            "10",
            "-H",
            "Cache-Control: no-cache",
            API + "/models",
        ]
    )
    require_free(json.loads(catalog), time.time())
    options = {
        "model": ROUTE,
        "small_model": ROUTE,
        "permission": {"*": "deny"},
        "mcp": {k: {"enabled": False} for k in cfg.get("mcp", {})},
    }
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR") if k in os.environ}
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(options)
    proof = dict(model=ROUTE, checked=datetime.now(UTC).isoformat(), unbilled=True)
    with tempfile.TemporaryDirectory() as isolated:
        process = subprocess.Popen(
            [
                "opencode",
                "run",
                "--standalone",
                "--archived",
                "--format",
                "json",
                "--title",
                "Relay synthetic fee",
                "-m",
                ROUTE,
                prompt,
            ],
            cwd=isolated,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            out, _ = process.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise RuntimeError("Free agent timed out") from None
    if process.returncode or len(out) > 1_000_000:
        raise RuntimeError("OpenCode unavailable or response too large")
    events = [json.loads(line) for line in out.splitlines() if line.strip()]
    if any(e.get("type") in ("error", "tool_use") for e in events):
        raise RuntimeError("Model failed or attempted a tool call")
    reply = "".join(e["part"]["text"] for e in events if e["type"] == "text").strip()
    fence = chr(96) * 3
    if reply.startswith(fence + "json\n") and reply.endswith(fence):
        reply = reply[8:-3].strip()
    data = json.loads(reply)
    if set(data) != {"expression"}:
        raise ValueError("Expected only the replacement expression")
    workload.validate_fee(data["expression"])
    return data["expression"], proof
