"""Optional synthetic retry for the refund lab. No project inputs go to the CLI."""

import json
import os
import re
import subprocess
import tempfile

from scripts.hub_orders import require

MODEL = "claude-sonnet-5.6"
PROMPT = """No tools. Return one raw JSON object only (no markdown), with three string fields.
Toy PostgreSQL exercise. Table refunds(order_id int, amount int, request_id text).
Only one full refund is allowed per order. A previous request_id constraint failed:
two distinct request IDs for one order produced two rows and two downstream effects.
On an empty database provide:
"conflict" an ON CONFLICT (column) DO NOTHING fragment, no semicolon,
"migration" one CREATE UNIQUE INDEX IF NOT EXISTS name ON refunds(column); with lowercase name,
"check" a Python boolean expression using only effects and rows (counts), two == 1 checks joined by and.
Use no quoted identifiers or comments."""


def fragments(parts):
    """Accept only the tiny grammar used in this exercise, including an incorrect column for QA."""
    require(isinstance(parts, dict) and parts.keys() == {"conflict", "migration", "check"}, "wrong keys")
    require(all(isinstance(v, str) and len(v) < 200 for v in parts.values()), "invalid value")
    conflict, sql, check = (parts[k] for k in ("conflict", "migration", "check"))
    column = re.fullmatch(r"ON CONFLICT ?\((order_id|request_id)\) DO NOTHING", conflict)
    index = re.fullmatch(
        r"CREATE UNIQUE INDEX IF NOT EXISTS [a-z][a-z0-9_]{0,54} ON refunds ?\((order_id|request_id)\);",
        sql,
    )
    require(column and index and column[1] == index[1], "invalid SQL")
    require(check in ("effects == 1 and rows == 1", "rows == 1 and effects == 1"), "invalid check")
    return conflict, sql, check


def parse(stdout, stderr):
    plain = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", stdout)
    # CLI banners, formatting and diagnostics never become source.
    objects = re.findall(r"\{[^{}]*\}", plain)
    require(len(objects) == 1, "expected exactly one JSON object")
    parts = json.loads(objects[0])
    fragments(parts)
    credits = re.search(r"Credits:\s*(\d+(?:\.\d+)?)", plain + stderr, re.I)
    return dict(model=MODEL, parts=parts, credits=float(credits[1]) if credits else None)


def generate():
    with tempfile.TemporaryDirectory(prefix="synthetic-refund-") as empty:
        env = {k: os.environ[k] for k in ("HOME", "PATH", "USER", "TMPDIR", "LANG") if k in os.environ}
        reply = subprocess.run(
            [
                "kiro-cli",
                "chat",
                "--v3",
                "--workspace-trust",
                "untrusted",
                "--trust-tools=",
                "--no-interactive",
                "--wrap",
                "never",
                "--model",
                MODEL,
                PROMPT,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            cwd=empty,
            env=env,
            timeout=100,
            check=True,
        )
    return parse(reply.stdout, reply.stderr)
