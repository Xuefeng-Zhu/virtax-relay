"""Read only saved records. Negative cases alter disposable copies of single observations."""

import json
import shutil
import subprocess
import sys

import pytest

from scripts import verify_byoc_native as proof


def cli(folder):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", proof.__file__, "--bundle", str(folder)],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_missing_bundle_returns_nonzero(tmp_path):
    result = cli(tmp_path)
    assert result.returncode == 1 and not result.stdout and "FAIL" in result.stderr


def test_duplicate_fields_rejected(tmp_path):
    (tmp_path / "start.json").write_text('{"run": {}, "run": {}}')
    with pytest.raises(ValueError, match="Duplicate field"):
        proof.verify_bundle(tmp_path)


def test_incomplete_source_manifest(tmp_path):
    manifest = tmp_path / "sources.txt"
    manifest.write_text("")
    with pytest.raises(ValueError, match="Missing source"):
        proof.sources(manifest)


def test_recorded_byoc_entrypoint():
    result = cli(proof.DEFAULT)
    assert result.returncode == 0 and not result.stderr
    report = json.loads(result.stdout)
    assert report["verified"] and report["tests_passed"] == 8 and report["cleanup_verified"]
    assert report["settled_charge_usd"] is None


@pytest.mark.parametrize(
    "path,value",
    [
        ("prelink-observation.observation.runs", 1),
        ("prelink-observation.final_native_pool_sha256", "0" * 64),
        ("host.checks.0.ok", False),
        ("configured.assessment", "inconclusive"),
        ("start.catalog.build", "unknown"),
        ("start.catalog.nodes.0.placement", "excluded"),
        ("start.pool.generation", 2),
        ("finish.loss.gap_s", 44.99),
        ("finish.loss.denied", False),
        ("finish.loss.operations_after", 20),
        ("finish.events.0.kind", "forged"),
        ("finish.reconnect.generation", 1),
        ("finish.witness.machine_id", "wrong-machine"),
        ("finish.witness.state.marker", "0" * 32),
        ("finish.paused.branches.0.phase", "running"),
        ("finish.reviewed.branches.2.state.tests.0.passed", False),
        ("finish.reviewed.checkpoints.1.shared_ready", True),
        ("finish.reviewed.checkpoints.2.simulated", True),
        ("finish.selected.selected.source", "invalid"),
        ("finish.run.selected.sha256", "0" * 64),
        ("finish.run.operations.0.attempts", 999),
        ("finish.run.budget.spent", 1),
        ("finish.run.receipts", [{}]),
        ("finish.run.resources.0.destroyed", False),
        ("finish.inventory.writable", 1),
        ("finish.pool.status", "ready"),
        ("inventory.frozen", 1),
        ("ec2.remaining.interfaces", 1),
        ("ec2.estimated_compute_ipv4_gp3_usd", 0),
        ("ec2.credits_before.enabled_sufficient_after_estimates", False),
        ("recheck.instance_address_detached", False),
        ("transfer.timer", "inactive"),
    ],
)
def test_reject_altered_observation(tmp_path, path, value):
    folder = tmp_path / "trial"
    shutil.copytree(proof.DEFAULT, folder)
    member, *keys, field = path.split(".")
    file = folder / f"{member}.json"
    data = json.loads(file.read_bytes())
    row = data
    for key in keys:
        row = row[int(key) if key.isdigit() else key]
    assert row[field] != value
    row[field] = value
    file.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        proof.verify_bundle(folder)


def test_worker_reverse_edits_verify_both_current_and_trial_bytes(tmp_path):
    root = tmp_path.resolve()
    (root / "docs").mkdir()
    name = "docs/byoc-worker-sources.json"
    delta_file = root / name
    shutil.copyfile(proof.ROOT / name, delta_file)
    changes = proof.worker_delta(root)
    original = dict(
        row.split("  ")[::-1] for row in (proof.DEFAULT / "sources.txt").read_text().splitlines()
    )
    # The two-worker adapter was shipped with the later pair trial.
    pair = proof.DEFAULT.parent / "byoc-pair" / "sources.txt"
    original["server/pair_pool.py"] = dict(
        row.split("  ")[::-1] for row in pair.read_text().splitlines()
    )["server/pair_pool.py"]
    assert set(changes) == {
        "server/pair_pool.py",
        "server/controller.py",
        "server/db.py",
        "server/fleet.py",
        "server/fleet.sql",
        "server/jobs.py",
    }
    for filename in changes:
        src = proof.ROOT / filename
        assert proof.trial_digest(src, filename, changes) == original[filename]
        altered = root / "changed"
        altered.write_bytes(src.read_bytes() + b" ")
        with pytest.raises(ValueError, match="Current worker digest mismatch"):
            proof.trial_digest(altered, filename, changes)
    delta_file.write_bytes(delta_file.read_bytes() + b" ")
    with pytest.raises(ValueError, match="Worker source delta mismatch"):
        proof.worker_delta(root)
