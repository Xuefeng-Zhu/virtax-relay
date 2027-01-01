"""One long-lived, bounded test-driven coding agent. No network, SDK or credentials."""

import hashlib
import json
import os
import secrets
import sys
import time
from pathlib import Path

from server.workload import _fee_function, execute

SPEC = (
    "Edit fee.py for integer minutes 0 through 1440. First 15 minutes free. "
    "Charge 125 cents for each started 30-minute block after the free time."
)
FORMAT = (
    'Reply only with JSON {"expression":"..."} containing the replacement return expression '
    "in at most 160 ASCII characters. Use only minutes, nonnegative integer literals, "
    "parentheses, + - * // %, min or max with 2 arguments. No other files or tools."
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def store(path, data):
    temp = path.with_suffix(".new")
    with temp.open("w") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)


def failures(stage, expression):
    fn = _fee_function(expression)
    examples = []
    for minutes in range(1441):
        cents = 125 * max(0, (minutes + 14) // 30)
        expected = cents if stage == "base" else min(cents, 1000)
        try:
            actual = fn(minutes)
        except ArithmeticError:
            actual = "arithmetic error"
        if actual != expected:
            examples.append([minutes, expected, actual])
    return examples


def prompt(stage, expression):
    requirement = (
        "Return integer cents with NO maximum fee."
        if stage == "base"
        else "Updated requirement: cap the whole fee at 1000 cents. Fix the failing tests."
    )
    examples = failures(stage, expression)
    return "\n".join(
        [
            SPEC,
            requirement,
            FORMAT,
            execute("fee:" + expression)["source"],
            "Failing tests [minutes, expected, actual] " + json.dumps(examples[:2] + examples[-1:]),
        ]
    )


def agent(root, trial):
    root.mkdir(mode=0o700, exist_ok=True)
    session = root / "session.json"
    artifact = root / "fee.py"
    incoming = root / "input.json"
    status = root / "status.json"
    incarnation = secrets.token_hex(16)
    # A frozen filesystem contains the commitment, never the bytes in this pipe.
    reader, writer = os.pipe()
    marker = os.urandom(32)
    commitment = digest(marker)
    os.write(writer, marker)
    os.close(writer)
    del marker
    seq, expression = 0, "0"

    def inspect_file():
        result = execute("fee:" + expression)
        if artifact.read_bytes() != result["source"].encode():
            raise ValueError("Unexpected workspace")
        return result

    def publish(phase, **extra):
        nonlocal seq
        seq += 1
        observed = inspect_file()
        state = dict(
            trial=trial,
            incarnation=incarnation,
            pid=os.getpid(),
            seq=seq,
            phase=phase,
            expression=expression,
            sha256=observed["sha256"],
            passed=observed["passed"],
            session_sha256=digest(session.read_bytes()),
            pipe_digest=commitment,
            **extra,
        )
        store(status, json.dumps(state))

    def receive(kind):
        until = time.monotonic() + 600
        while not incoming.exists():
            if time.monotonic() > until:
                raise TimeoutError("Expired tool boundary")
            time.sleep(0.03)
        message = json.loads(incoming.read_bytes())
        incoming.unlink()
        if any(
            message[name] != wanted
            for name, wanted in {
                "trial": trial,
                "incarnation": incarnation,
                "seq": seq,
                "kind": kind,
            }.items()
        ):
            raise ValueError("Stale delivery")
        return message

    def solve(stage):
        nonlocal seq, expression
        for attempt in (1, 2):
            # The resident chooses the next tool from the workspace and its own test results.
            case = failures(stage, expression)
            if not case:
                raise ValueError("No failing baseline")
            question = prompt(stage, expression)
            publish(
                "model",
                stage=stage,
                attempt=attempt,
                prompt_sha256=digest(question.encode()),
                failures=len(case),
                example=case[0],
            )
            edit = receive("edit")
            candidate = edit["expression"]
            result = execute("fee:" + candidate)
            store(artifact, result["source"])
            expression = candidate
            inspect_file()
            seq += 1
            if not failures(stage, expression):
                return
        raise RuntimeError("Agent exhausted its two edits")

    if session.exists():
        # Fresh OCI boot intentionally recovers the *same* application session.
        saved = json.loads(session.read_bytes())
        if saved["trial"] != trial or saved["phase"] != "boundary":
            raise ValueError("Wrong session")
        seq, expression = saved["seq"] - 1, saved["expression"]
        inspect_file()
    else:
        store(root / "README.md", SPEC + "\n")
        store(artifact, execute("fee:0")["source"])
        store(session, json.dumps(dict(trial=trial, phase="initial")))
        solve("base")
        store(
            session, json.dumps(dict(trial=trial, phase="boundary", seq=seq + 1, expression=expression))
        )

    publish("boundary")
    challenge = receive("challenge")["challenge"]
    payload = os.read(reader, 32)
    os.close(reader)
    if digest(payload) != commitment or failures("base", expression):
        raise RuntimeError("Lost continuation")
    publish("proved", challenge=challenge, pipe_payload=payload.hex())
    receive("add_cap")
    store(root / "README.md", SPEC + "\nMaximum daily fee 1000 cents.\n")
    solve("cap")
    store(session, json.dumps(dict(trial=trial, phase="complete", seq=seq + 1, expression=expression)))
    result = inspect_file()
    publish("complete", source=artifact.read_text(), diff=result["diff"], tests=result["tests"])
    time.sleep(600)  # Keep the result inspectable until the controller tears down this trial.


if __name__ == "__main__":
    agent(Path(sys.argv[2]) if len(sys.argv) == 3 else Path("/relay-task"), sys.argv[1])
