"""A single, pinned SSH stdio session. Model access stays on the operator side."""

import json
import os
import re
import select
import subprocess
import sys
from pathlib import Path

from scripts.resident import guest, require, source

ACTIONS = {
    "launch",
    "capture",
    "hibernate",
    "wake",
    "restore",
    "restart",
    "select",
    "read",
    "deliver",
    "close",
}
LIMIT = 300_000


def serve():
    from scripts.resident_native import Native

    engine = None
    marker = 0

    def reply(**fields):
        raw = json.dumps(dict(fields, serial=marker), allow_nan=False)
        key = os.getenv("VIRTAX_API_KEY")
        require(not key or key not in raw, "Unsafe response")
        print(raw, flush=True)

    def observe(event):
        # Keep an independent host journal even if the operator channel closes.
        with log.open("a") as handle:
            handle.write(json.dumps(event) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        reply(event=event)

    try:
        while raw := sys.stdin.buffer.readline(8193):
            require(len(raw) <= 8192 and raw.endswith(b"\n"), "Invalid frame")
            packet = json.loads(raw)
            marker += 1
            require(packet["serial"] == marker, "Out of order")
            action = packet["action"]
            if marker == 1:
                trial, expected = packet["args"]
                require(
                    action == "init" and re.fullmatch(r"[0-9a-f]{32}", trial), "Expected fresh trial"
                )
                program = source()
                require(guest.digest(program.encode()) == expected, "Inconsistent guest program")
                log = Path("resident-" + trial + ".jsonl")
                log.touch(mode=0o600, exist_ok=False)
                engine = Native(program, trial, observe)
                reply(value=expected)
                continue
            require(action in ACTIONS, "Unsupported operation")
            result = getattr(engine, action)(*packet["args"])
            reply(value=result)
            if action == "close":
                return
    except Exception as error:
        reply(error=type(error).__name__)
    finally:
        if engine is not None and not engine.closed:
            engine.close()


class Link:
    def __init__(self, alias, trial, journal):
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,120}", alias), "Use a pinned SSH alias")
        self.journal, self.serial = journal, 0
        self.process = subprocess.Popen(
            [
                "ssh",
                "-T",
                "-oBatchMode=yes",
                "-oStrictHostKeyChecking=yes",
                "-oForwardAgent=no",
                "-oClearAllForwardings=yes",
                "-oConnectTimeout=10",
                alias,
                "cd relay && . ./resident-env && exec .venv/bin/python -m scripts.resident_link",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
        )
        try:
            expected = guest.digest(source().encode())
            require(self.call("init", trial, expected) == expected, "Guest source mismatch")
        except BaseException:
            self.finish()
            raise

    def __getattr__(self, action):
        if action not in ACTIONS:
            raise AttributeError(action)
        return lambda *args: self.call(action, *args)

    def call(self, action, *args):
        self.serial += 1
        packet = json.dumps(dict(serial=self.serial, action=action, args=args))
        require(len(packet) <= 8191, "Oversized request")
        stdin, stdout = self.process.stdin, self.process.stdout
        raw = (packet + "\n").encode()
        require(stdin.write(raw) == len(raw), "Partial request")
        while True:
            require(select.select([stdout], [], [], 180)[0], "Unresolved host operation")
            row = stdout.readline(LIMIT + 1)
            require(row and len(row) <= LIMIT and row.endswith(b"\n"), "Truncated host report")
            message = json.loads(row)
            require(message["serial"] == self.serial, "Unexpected host reply")
            if "event" in message:
                self.journal(message["event"])
            elif "value" in message:
                return message["value"]
            else:
                raise RuntimeError("Host operation failed: " + action)

    def finish(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=45)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=10)
        finally:
            self.process.stdout.close()

    def close(self):
        try:
            self.call("close")
        finally:
            self.finish()


if __name__ == "__main__":
    serve()
