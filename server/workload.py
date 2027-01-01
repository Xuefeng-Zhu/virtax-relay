"""Deterministic coding tasks, also copied as a standalone script into a Python VM.

The resident owns an in-memory marker and revision counter. Its one artifact
is a duration fixture or a fee function built from a bounded arithmetic tree.
The resident never runs the source file.
"""

import argparse
import ast
import difflib
import fcntl
import hashlib
import inspect
import json
import operator
import re
import secrets
import socket
import sys
import time
from pathlib import Path

INVALID_ARTIFACT = 65
INITIAL_FEE = "fee:0"
_FEE_LIMIT = 160
_FEE_PREFIX = "def fee(minutes: int) -> int:\n    return "
_FEE_CASES = (
    ("Empty stay", 0, 0),
    ("End of free period", 15, 0),
    ("First paid minute", 16, 125),
    ("First block complete", 45, 125),
    ("Start second block", 46, 250),
    ("Last minute below cap", 225, 875),
    ("First minute at cap", 226, 1000),
    ("Full day", 1440, 1000),
)
_ARITHMETIC = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_COMPARE = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _bounded(value):
    if abs(value) > 2_147_483_647:
        raise OverflowError
    return value


def _fee_function(expression: str):
    """Bind only known operators. Validate even branches skipped by a conditional."""
    if (
        not isinstance(expression, str)
        or not 1 <= len(expression) <= _FEE_LIMIT
        or expression != expression.strip()
        or not re.fullmatch(r"[a-z0-9 ,()+*/%<>=!-]+", expression)
    ):
        raise ValueError("Expected a single arithmetic expression of 1–160 characters")
    try:
        tree = ast.parse(expression, mode="eval").body
    except SyntaxError:
        raise ValueError("Invalid Python expression") from None
    if sum(isinstance(n, ast.expr) for n in ast.walk(tree)) > 64:
        raise ValueError("Fee expression exceeds 64 nodes")

    def bind(node, depth=1):
        if depth > 12:
            raise ValueError("Fee expression exceeds 12 levels")

        def child(item):
            return bind(item, depth + 1)

        if isinstance(node, ast.Constant) and type(node.value) is int:
            if node.value > 1_000_000 or not ast.get_source_segment(expression, node).isdecimal():
                raise ValueError("Use decimal integers up to 1000000")
            return lambda minutes: node.value
        if isinstance(node, ast.Name) and node.id == "minutes":
            return lambda minutes: minutes
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            operand = child(node.operand)
            return operand if isinstance(node.op, ast.UAdd) else lambda minutes: -operand(minutes)
        if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
            op = _ARITHMETIC[type(node.op)]
            left, right = child(node.left), child(node.right)
            return lambda minutes: _bounded(op(left(minutes), right(minutes)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            function = {"min": min, "max": max}.get(node.func.id)
            if function and not node.keywords and 2 <= len(node.args) <= 4:
                args = [child(arg) for arg in node.args]
                return lambda minutes: function(arg(minutes) for arg in args)
        if isinstance(node, ast.IfExp) and isinstance(node.test, ast.Compare):
            test = node.test
            if len(test.ops) == 1 and type(test.ops[0]) in _COMPARE:
                compare = _COMPARE[type(test.ops[0])]
                left, right = bind(test.left, depth + 2), bind(test.comparators[0], depth + 2)
                yes, no = child(node.body), child(node.orelse)
                return lambda minutes: (
                    yes(minutes) if compare(left(minutes), right(minutes)) else no(minutes)
                )
        raise ValueError("Unsupported fee expression")

    return bind(tree)


def validate_fee(expression: str) -> None:
    """Check syntax and bounds. Arithmetic errors are test failures."""
    _fee_function(expression)


def _fee_tests(expression: str) -> list[dict]:
    function = _fee_function(expression)
    results = []
    failures = []
    for minutes in range(1441):
        # Independent oracle: charge once for each of the eight crossed thresholds.
        expected = 125 * sum(minutes > start for start in range(15, 226, 30))
        try:
            actual = function(minutes)
        except ArithmeticError as exc:
            actual = type(exc).__name__
        results.append(actual)
        if actual != expected:
            failures.append(f"{minutes} min expected {expected}, got {actual}")
    tests = [_case(name, str(m), expected, results[m]) for name, m, expected in _FEE_CASES]
    summary = f"{len(failures)} failed. First at {failures[0]}" if failures else 1441
    tests.append(_case("All integer inputs", "0..1440", 1441, summary))
    return tests


_MS = {"h": 3_600_000, "m": 60_000, "s": 1_000, "ms": 1}


def _baseline(text: str) -> int:
    match = re.match(r"([0-9]+)(h|m|s)", text)
    if not match:
        raise ValueError("invalid duration")
    number, unit = match.groups()
    return int(number) * _MS[unit]


def _quick(text: str) -> int:
    match = re.fullmatch(r"([0-9]+)(h|ms|m|s)", text)
    if not match:
        raise ValueError("invalid duration")
    number, unit = match.groups()
    return int(number) * _MS[unit]


def _robust(text: str) -> int:
    token = re.compile(r"([0-9]+)(h|ms|m|s)")
    position = total = 0
    while position < len(text):
        match = token.match(text, position)
        if not match:
            raise ValueError("invalid duration")
        number, unit = match.groups()
        total += int(number) * _MS[unit]
        position = match.end()
    if position == 0:
        raise ValueError("invalid duration")
    return total


_CANDIDATES = {"baseline": _baseline, "quick": _quick, "robust": _robust}
_CASES = (
    ("Whole seconds", "7s", 7_000),
    ("Whole minutes", "2m", 120_000),
    ("Milliseconds", "250ms", 250),
    ("Padded milliseconds", "005ms", 5),
    ("Minutes and seconds", "1m30s", 90_000),
    ("All four units", "1h2m3s4ms", 3_723_004),
    ("Reject trailing text", "5soops", "ValueError"),
    ("Reject missing unit", "12", "ValueError"),
)


def _source(function) -> str:
    # Export the exact function under test with a stable public entry point.
    body = inspect.getsource(function).replace(function.__name__, "duration_ms", 1)
    return f"import re\n\n_MS = {_MS!r}\n\n\n{body}"


def _case(name, text, expected, actual):
    return dict(name=name, input=text, expected=expected, actual=actual, passed=actual == expected)


def _duration_tests(function):
    tests = []
    for name, text, expected in _CASES:
        try:
            actual = function(text)
        except ValueError:
            actual = "ValueError"
        tests.append(_case(name, text, expected, actual))
    return tests


def execute(strategy: str, previous: dict | None = None) -> dict:
    """Run the fixture. Replaying the current strategy leaves progress unchanged."""
    fee = strategy.startswith("fee:")
    if previous and fee != previous["strategy"].startswith("fee:"):
        raise ValueError("Cannot change the task")
    if fee:
        filename = "fee.py"
        expression = strategy[4:]
        tests = _fee_tests(expression)
        source = _FEE_PREFIX + expression + "\n"
        baseline = _FEE_PREFIX + "0\n"
    elif strategy in _CANDIDATES:
        filename = "duration.py"
        function = _CANDIDATES[strategy]
        tests = _duration_tests(function)
        source = _source(function)
        baseline = _source(_baseline)
    else:
        raise ValueError("unknown strategy")
    diff = difflib.unified_diff(
        baseline.splitlines(keepends=True),
        source.splitlines(keepends=True),
        fromfile="a/" + filename,
        tofile="b/" + filename,
    )
    return {
        "strategy": strategy,
        "marker": previous["marker"] if previous else secrets.token_hex(16),
        "progress": previous["progress"] + (strategy != previous["strategy"]) if previous else 1,
        "sha256": hashlib.sha256(source.encode()).hexdigest(),
        "source": source,
        "diff": "".join(diff),
        "passed": sum(test["passed"] for test in tests),
        "total": len(tests),
        "tests": tests,
    }


def same_state(observed: dict, expected: dict) -> bool:
    # Python equality allows True == 1 and 1 == 1.0. Guest JSON must match
    # the trusted fixture's types as well as its values.
    return json.dumps(observed, sort_keys=True) == json.dumps(expected, sort_keys=True)


def _publish(artifact: Path, source: str) -> None:
    # The resident holds the workspace lock. Discard any unfinished write
    # from a previous process before publishing a complete file by rename.
    temporary = artifact.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    try:
        payload = source.encode()
        if temporary.write_bytes(payload) != len(payload):
            raise OSError("incomplete artifact write")
        temporary.replace(artifact)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _boot(artifact: Path) -> dict:
    fee = artifact.name == "fee.py"
    if not artifact.exists():
        current = execute(INITIAL_FEE if fee else "baseline")
        _publish(artifact, current["source"])
        return current
    # A cold process can recognize existing fixture bytes. It cannot recover
    # the original marker or counter from them, and never executes the file.
    content = artifact.read_bytes()
    if fee:
        if content.startswith(_FEE_PREFIX.encode()) and content.endswith(b"\n"):
            try:
                return execute("fee:" + content[len(_FEE_PREFIX) : -1].decode("ascii"))
            except ValueError:
                pass
        raise SystemExit("unrecognized artifact")
    for strategy, function in _CANDIDATES.items():
        if content == _source(function).encode():
            return execute(strategy)
    raise SystemExit("unrecognized artifact")


def _apply(artifact: Path, current: dict, command: str) -> dict:
    try:
        if (
            not artifact.is_file()
            or hashlib.sha256(artifact.read_bytes()).hexdigest() != current["sha256"]
        ):
            return {"error": "artifact diverged from resident state"}
        if command in ("status", current["strategy"]):
            return current
        updated = execute(command, current)
        _publish(artifact, updated["source"])
        return updated
    except ValueError:
        return {"error": "invalid strategy for this task"}
    except OSError:
        return {"error": "artifact I/O failed"}


def _serve(root: Path, task: str = "duration") -> None:
    root.mkdir(mode=0o700, exist_ok=True)
    artifacts = {"duration": root / "duration.py", "fee": root / "fee.py"}
    artifact = artifacts[task]
    address = root / "agent.sock"
    with (root / "resident.lock").open("ab") as lock, socket.socket(socket.AF_UNIX) as listener:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("resident already running")
        if any(path != artifact and path.exists() for path in artifacts.values()):
            raise SystemExit("workspace contains a different task")
        current = _boot(artifact)
        address.unlink(missing_ok=True)
        listener.bind(str(address))
        listener.listen()
        while True:
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(5)
                try:
                    with connection.makefile("rb") as request:
                        line = request.readline(len("fee:") + _FEE_LIMIT + 1)
                    command = line[:-1].decode("ascii", "replace") if line.endswith(b"\n") else ""
                    reply = _apply(artifact, current, command)
                    if "error" not in reply:
                        current = reply
                    connection.sendall(json.dumps(reply).encode() + b"\n")
                except (ConnectionError, TimeoutError):
                    # A lost reply does not undo the mutation. Read status to reconcile.
                    continue


def _request(root: Path, command: str) -> dict:
    if len(command) > len("fee:") + _FEE_LIMIT or not command.isascii() or not command.isprintable():
        raise SystemExit(INVALID_ARTIFACT)
    deadline = time.monotonic() + 5
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        while True:
            try:
                client.connect(str(root / "agent.sock"))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() >= deadline:
                    raise SystemExit("resident unavailable")
                time.sleep(0.05)
        client.sendall(command.encode() + b"\n")
        with client.makefile("rb") as response:
            result = json.loads(response.readline())
        if "error" in result:
            print(result["error"], file=sys.stderr)
            raise SystemExit(INVALID_ARTIFACT)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command")
    parser.add_argument("--task", choices=["duration", "fee"], default="duration")
    args = parser.parse_args()
    workspace = Path(__file__).resolve().parent / ".relay"
    if args.command == "serve":
        _serve(workspace, args.task)
    else:
        print(json.dumps(_request(workspace, args.command)))
