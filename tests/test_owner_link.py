"""Exercise the public shell entry point with a fake interpreter in a fresh copy."""

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "owner-link"
# Service launch tests use only a stub. Bundle tests run the offline Python packager.
STUB = """#!/bin/sh
set -eu
case "$*" in
  '-B -s -m scripts.fleet_links --enable single --port '*)
    [ -z "${VIRTAX_API-}${VIRTAX_API_KEY-}${RELAY_ONE_SERVER_ID-}${RELAY_CLUSTER_ID-}${AWS_PROFILE-}" ]
    echo "fleet $8" >>calls
    ;;
  '-I -B -S scripts/compute_check.py --host') echo host >>calls ;;
  '-I -B scripts/compute_check.py --configured') echo configured >>calls ;;
  '-B -s -m scripts.byoc_service --confirm-installation test-host --worker worker-0')
    [ "$VIRTAX_API_KEY" = synthetic-only ]
    echo serve >>calls
    ;;
  *) echo unexpected >>calls; exit 91 ;;
esac
if [ -n "${VIRTAX_API_KEY-}" ]; then
  echo "$VIRTAX_API_KEY"; echo "$VIRTAX_API_KEY" >&2
fi
if [ -n "${FAIL-}" ] && [ "$FAIL" = "$(tail -1 calls)" ]; then exit 2; fi
"""


def interpreter(folder):
    exe = folder / "bin/python"
    exe.parent.mkdir(parents=True)
    exe.write_text(STUB)
    exe.chmod(0o700)
    return exe


@pytest.fixture
def copy(tmp_path):
    root = tmp_path / "fresh relay"
    (root / "web/dist").mkdir(parents=True)
    (root / "web/dist/index.html").write_text("<html></html>")
    for arch in ("x64", "arm64"):
        pg = root / f"web/node_modules/@embedded-postgres/linux-{arch}/native/bin"
        pg.mkdir(parents=True)
        for name in ("pg_ctl", "initdb"):
            (pg / name).write_text("#!/bin/sh\necho unexpected >>calls\nexit 91\n")
            (pg / name).chmod(0o700)
    shutil.copy2(LAUNCHER, root / "owner-link")
    interpreter(root / ".venv")
    return root


def run(root, *args, **extra):
    env = dict(
        HOME=str(root.parent),
        PATH="/usr/bin:/bin",
        VIRTAX_API="local-test",
        VIRTAX_API_KEY="synthetic-only",
        RELAY_ONE_SERVER_ID="test-host",
    )
    env.update(extra)
    p = subprocess.run(
        [root / "owner-link", *args], text=True, capture_output=True, cwd=root.parent, env=env, timeout=5
    )
    assert "synthetic-only" not in p.stdout + p.stderr
    calls = root / "calls"
    return p.returncode, calls.read_text().splitlines() if calls.exists() else []


@pytest.mark.parametrize("port", [None, "1024", "8744", "65535"])
def test_only_single_fleet_without_provider_environment(copy, port):
    interpreter(copy / ".venv-sqlite")
    (copy / ".venv/bin/python").write_text("#!/bin/sh\nexit 91\n")
    args = ["--port", port] if port else []
    rc, steps = run(copy, "fleet", *args, RELAY_CLUSTER_ID="unused", AWS_PROFILE="unused")
    assert (rc, steps) == (0, [f"fleet {port or '8744'}"])


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["bundle", "other.tar.gz"],
        ["pair"],
        ["serve", "worker-1"],
        ["fleet", "--enable", "pair"],
        ["fleet", "--port"],
        ["fleet", "--port", "8744", "--enable", "priority"],
        *(["fleet", "--port", port] for port in ("", "-1", "1023", "65536", "123456789", "08744", "8744 ")),
    ],
)
def test_closed_argument_set(copy, args):
    assert run(copy, *args) == (2, [])


def test_existing_build_and_environment_required(copy):
    (copy / ".venv/bin/python").unlink()
    assert run(copy, "fleet") == (1, [])
    assert run(copy, "serve") == (1, [])
    interpreter(copy / ".venv-sqlite")
    (copy / "web/dist/index.html").unlink()
    assert run(copy, "fleet") == (1, [])


@pytest.mark.parametrize("tool", ["initdb", "pg_ctl"])
def test_missing_ledger_tools_block_before_service(copy, tool):
    for exe in (copy / "web/node_modules").rglob(tool):
        exe.unlink()
    assert run(copy, "serve") == (1, ["host", "configured"])
    assert not (copy / ".local").exists()


@pytest.mark.parametrize("mode", ["fleet", "serve"])
@pytest.mark.parametrize("setting", ["RELAY_OPERATORS_FILE", "RELAY_DATABASE_URL", "RELAY_CI_TEST_DIR"])
def test_conflicting_ledger_or_auth_never_ignored(copy, mode, setting):
    assert run(copy, mode, **{setting: "override"}) == (1, [])


@pytest.mark.parametrize("setting", ["VIRTAX_API", "VIRTAX_API_KEY", "RELAY_ONE_SERVER_ID"])
def test_serve_requires_existing_single_worker_configuration(copy, setting):
    assert run(copy, "serve", **{setting: ""}) == (1, [])
    assert run(copy, "serve", RELAY_CLUSTER_ID="another") == (1, [])


@pytest.mark.parametrize("existing", ["folder", "broken-link", "linked-parent"])
def test_preserve_prior_ledger(copy, existing):
    parent = copy / ".local"
    ledger = parent / "web-trial"
    if existing == "linked-parent":
        parent.symlink_to(copy.parent)
    elif existing == "broken-link":
        parent.mkdir()
        ledger.symlink_to(copy / "missing")
    else:
        ledger.mkdir(parents=True)
        (ledger / "sentinel").write_text("unchanged")
    assert run(copy, "serve") == (1, [])
    if existing == "folder":
        assert (ledger / "sentinel").read_text() == "unchanged"


@pytest.mark.parametrize(
    ("failure", "result", "steps"),
    [
        ("host", 1, ["host"]),
        ("configured", 1, ["host", "configured"]),
        ("serve", 2, ["host", "configured", "serve"]),
        ("", 0, ["host", "configured", "serve"]),
    ],
)
def test_serve_checks_in_order_and_propagates_failure(copy, failure, result, steps):
    assert run(copy, "serve", FAIL=failure) == (result, steps)


def test_explicit_environment_takes_precedence(copy):
    active = copy.parent / "active venv"
    assert run(copy, "serve", VIRTUAL_ENV=str(active)) == (1, [])
    interpreter(active)
    (copy / ".venv/bin/python").write_text("#!/bin/sh\nexit 91\n")
    assert run(copy, "serve", VIRTUAL_ENV=str(active)) == (0, ["host", "configured", "serve"])


TRIAL = LAUNCHER.parent / "results/byoc-web/sources.txt"
EXTRA = ["server/execution.py", "owner-link", "web/package.json", "web/package-lock.json"]


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "clean relay"
    # Independent historical baseline and explicit additions, never imported from the packager.
    assert hashlib.sha256(TRIAL.read_bytes()).hexdigest() == (
        "23ba9e0d84e678260f41d2ae102d43bea534f2520f1af0a25bd955cc863408f6"
    )
    entries = [row.split("  ", 1)[1] for row in TRIAL.read_text().splitlines()]
    for name in entries + EXTRA + ["scripts/worker_bundle.py"]:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(LAUNCHER.parent / name, root / name)
    python = root / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    return root


def test_bundle_matches_worker_trial_and_excludes_local_files(checkout, tmp_path):
    for name in (".env", ".local/web-trial/web.json", "server/.env.local", "web/.npmrc", "scripts/user.py"):
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_text("private test marker")
    archive = checkout / "relay-worker.tar.gz"
    p = subprocess.run(
        [checkout / "owner-link", "bundle"], cwd=tmp_path, check=True, capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "VIRTAX_API_KEY": "private test marker"}, timeout=10,
    )
    assert p.stdout.splitlines()[0] == f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}"
    assert "private test marker" not in p.stdout + p.stderr
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    original = {n: h for h, n in (row.split("  ", 1) for row in TRIAL.read_text().splitlines())}
    current = {n: hashlib.sha256((checkout / n).read_bytes()).hexdigest() for n in [*original, *EXTRA]}
    assert {n for n in original if original[n] != current[n]} == {
        "server/controller.py", "server/db.py", "server/fleet.py", "server/fleet.sql", "server/jobs.py",
    }
    expected = "".join(f"{digest}  {name}\n" for name, digest in current.items())
    names = [row.split("  ", 1)[1] for row in expected.splitlines()] + ["SHA256SUMS"]
    dest = tmp_path / "vm"
    with tarfile.open(archive, "r:gz") as tar:
        assert tar.getnames() == ["relay-worker/" + name for name in names]
        for entry in tar:
            assert entry.isfile() and entry.mtime == 0 and not entry.uname and not entry.gname
            executable = entry.name in ("relay-worker/owner-link", "relay-worker/scripts/preflight.sh")
            assert entry.mode == (0o700 if executable else 0o600)
        tar.extractall(dest, filter="tar")
    worker = dest / "relay-worker"
    assert (worker / "SHA256SUMS").read_text() == expected
    for line in expected.splitlines():
        digest, name = line.split("  ", 1)
        data = (worker / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest and b"private test marker" not in data
    # Load the real service's dependency graph from the extracted release without
    # contacting a host, creating a ledger, or inheriting the checkout's PYTHONPATH.
    help_page = subprocess.run(
        [sys.executable, "-B", "-s", "-m", "scripts.byoc_service", "--help"],
        cwd=worker, env={"PATH": "/usr/bin:/bin"}, check=True, capture_output=True, text=True, timeout=15,
    )
    assert "--confirm-installation" in help_page.stdout and "--worker" in help_page.stdout
    assert not (worker / ".local").exists()


@pytest.mark.parametrize("kind", ["missing", "changed", "symlink", "directory-link", "fifo", "hardlink"])
def test_bundle_refuses_unreviewed_sources(checkout, kind):
    source = checkout / "server/fleet.sql"
    if kind == "missing":
        source.unlink()
    elif kind == "changed":
        source.write_text("synthetic-only")
    elif kind == "directory-link":
        parent = source.parent.rename(checkout / "other")
        source.parent.symlink_to(parent)
    elif kind == "fifo":
        source.unlink()
        os.mkfifo(source)
    else:
        target = source.rename(checkout / "same-content")
        if kind == "symlink":
            source.symlink_to(target)
        else:
            source.hardlink_to(target)
    assert run(checkout, "bundle") == (1, [])
    assert not (checkout / "relay-worker.tar.gz").exists()


@pytest.mark.parametrize("link", [True, False])
def test_bundle_never_clobbers_existing_output(checkout, link):
    output = checkout / "relay-worker.tar.gz"
    prior = checkout / "prior" if link else output
    prior.write_text("previous")
    if link:
        output.symlink_to(prior)
    assert run(checkout, "bundle") == (1, [])
    assert prior.read_text() == "previous"
