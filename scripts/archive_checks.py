"""Check the nine bundled archives offline. Usage: python3 -I -S scripts/archive_checks.py"""

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVES = {
    "agent_point": ("native archive", "agent-point"),
    "ci": ("local archive", "ci/trial.json"),
    "egress": ("native archive", "egress"),
    "fleet": ("local archive", "fleet/trial.json"),
    "invoice": ("local archive", "invoice/trial.json"),
    "native": ("native archive", "aws"),
    "pair": ("native archive", "pair"),
    "races": ("local archive", "ci/races.json"),
    "resident": ("local archive", "resident/trial.json"),
}

# Only native emits plain text. For JSON, check the success fields and the
# types of variable summaries. The child verifiers own the detailed assertions.
NATIVE = (
    "PASS  Native trial records agree across restart. 30 checks, 40 operations, 7 resources released.\n"
)
AGENT = dict(
    verified=True,
    live=True,
    trial=str,
    model=str,
    model_calls=dict,
    cold_restart_preserved_pipe=False,
    sha256=str,
    passed=9,
    total=9,
)
EXPECTED = {
    "agent_point": dict(
        AGENT,
        backend="virtax",
        pipe_proofs=3,
        host_events=int,
        timings_ms=dict,
        cleanup_verified=True,
        ec2=dict,
    ),
    "ci": dict(
        consistent=True, acceptance_count=1, imported_receipts=1, spent=1, separate_unknown_hold=1
    ),
    "egress": dict(
        consistent=True,
        source=str,
        target=str,
        observation_ms=float,
        existing=dict,
        fresh=dict,
        control=dict,
        safe_to_drain=False,
    ),
    "fleet": dict(provider="emulator", model="fixture", batches=list, two_minus_one_ms=float),
    "invoice": {
        "lost_ack": dict(stale="denied", accepted=1, receipts=1, spent=1, held=0),
        "unknown": dict(stale="denied", accepted=1, receipts=0, spent=0, held=1),
    },
    "pair": dict(
        consistent=True,
        controller=dict,
        network=dict,
        network_setup=dict,
        worker_service=dict,
        host_stop=dict,
        cleanup="empty recorded inventories",
    ),
    "races": dict(consistent=True, cases=4, posts=5, accepted=2, spent=2, held=2),
    "resident": dict(AGENT, backend="local", pipe_proofs=2),
}


def matches(value, expected):
    if isinstance(expected, type):
        return type(value) is expected and (expected is float or bool(value))
    if isinstance(expected, dict):
        return (
            isinstance(value, dict)
            and value.keys() == expected.keys()
            and all(matches(value[k], v) for k, v in expected.items())
        )
    return type(value) is type(expected) and value == expected


def accepted(name, output):
    if name == "native":
        return output == NATIVE
    result = json.loads(output)
    # Reject repeated keys, non-finite numbers and surrounding diagnostics.
    return json.dumps(result, indent=2, allow_nan=False) + "\n" == output and matches(
        result, EXPECTED[name]
    )


def check(name):
    script = HERE / f"verify_{name}.py"
    try:
        if script.is_symlink() or not script.is_file():
            return "missing_verifier"
        child = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(script)],
            cwd=HERE.parent,
            env={},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=15,
        )
        if child.returncode:
            return "verifier_failed"
        if child.stderr or not accepted(name, child.stdout):
            return "unexpected_output"
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "unavailable"
    except (ValueError, RecursionError):
        return "unexpected_output"
    return None


def verify_all() -> dict:
    checks = []
    for name, (source, path) in ARCHIVES.items():
        error = check(name)
        row = dict(name=name, verified=error is None, source=source, evidence=f"results/{path}")
        if error:
            row["error"] = error
        checks.append(row)
    return {
        "verified": all(row["verified"] for row in checks),
        "checks": checks,
        "boundary": "Offline consistency of archived records only. No live resources or models run. "
        "Origin and current service health are unverified.",
    }


if __name__ == "__main__":
    if sys.argv[1:]:
        if sys.argv[1:] in (["--help"], ["-h"]):
            print(__doc__)
            sys.exit(0)
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    report = verify_all()
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["verified"] else 1)
