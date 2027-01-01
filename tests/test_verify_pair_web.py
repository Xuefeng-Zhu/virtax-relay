"""Change one observation in a private copy. Never contact a host."""

import json
import shutil
import subprocess
import sys

import pytest

from scripts import verify_pair_web as proof


def cli(folder):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", proof.__file__, "--bundle", str(folder)],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_offline_cli():
    result = cli(proof.DEFAULT)
    assert result.returncode == 0 and not result.stderr
    out = json.loads(result.stdout)
    assert out["verified"] and out["cleanup_verified"]
    assert out["tests_passed"] == 8 and out["replayed_edits"] == 1
    assert out["safe_to_drain"] is False and out["settled_charge_usd"] is None
    assert out["source_count"] == 17 and out["web_source_count"] == 5
    assert 0 < out["dead_to_verified_ms"] < out["dead_to_complete_ms"]


def test_previous_trials_cannot_substitute_for_recovery(tmp_path):
    for name in ("pair", "byoc-web"):
        result = cli(proof.DEFAULT.parent / name)
        assert result.returncode == 1 and not result.stdout and "FAIL" in result.stderr
    (tmp_path / "report.json").symlink_to(proof.DEFAULT / "report.json")
    with pytest.raises(ValueError, match="Invalid bundle member"):
        proof.verify_bundle(tmp_path)


@pytest.mark.parametrize("payload", ['{"i":1,"i":2}', '{"i":NaN}', '{"i":1e555}'])
def test_unambiguous_json(tmp_path, payload):
    (tmp_path / "report.json").write_text(payload)
    with pytest.raises(ValueError, match="Duplicate field|Invalid numeric"):
        proof.verify_bundle(tmp_path)


@pytest.mark.parametrize("web", [True, False])
def test_source_integrity_and_path_scope(tmp_path, web):
    content = (proof.DEFAULT / ("web-sources.txt" if web else "sources.txt")).read_text()
    path = tmp_path / "manifest"
    rows = content.splitlines()
    for corrupt in (
        "",
        content[8:],
        content.rstrip() + "\n" + rows[0],
        content.replace(rows[0][66:], "../server/db.py"),
    ):
        path.write_text(corrupt)
        with pytest.raises(ValueError):
            proof.sources(path, web=web)


@pytest.fixture
def copy(tmp_path):
    for file in proof.DEFAULT.glob("*"):
        if file.suffix in (".json", ".txt") and file.is_file():
            shutil.copyfile(file, tmp_path / file.name)
    return tmp_path


def change(copy, member, mutate):
    file = copy / (member + ".json")
    data = json.loads(file.read_bytes())
    mutate(data)
    file.write_text(json.dumps(data))


def test_unanimous_wrong_hash_rejected(copy):
    digest = json.loads((copy / "report.json").read_bytes())["final"]["sha256"]
    for name in ("browser", "report", "ledger", "armed", "complete"):
        file = copy / (name + ".json")
        data = file.read_text()
        assert digest in data
        file.write_text(data.replace(digest, "f" * 64))
    with pytest.raises(ValueError):
        proof.verify_bundle(copy)


def test_restart_before_replay_rejected(copy):
    report = json.loads((copy / "report.json").read_bytes())
    dead = next(e["at"] for e in report["events"] if e["kind"] == "dead")

    def premature(rows):
        for e in rows:
            if e["event"] in ("stopped", "start_same_id"):
                e["at"] = dead

    change(copy, "interruption", premature)
    with pytest.raises(ValueError):
        proof.verify_bundle(copy)


def test_cannot_pass_off_first_point_as_latest(copy):
    def older(report):
        report["chosen"] = report["points"][0]["id"]

    for name in ("browser", "report", "complete"):
        change(copy, name, older)

    def rewind(ledger):
        first = ledger["checkpoints"][0]["id"]
        ledger["branches"][0]["checkpoint_id"] = first
        ledger["operations"][6]["params"]["checkpoint_id"] = first

    change(copy, "ledger", rewind)
    with pytest.raises(ValueError):
        proof.verify_bundle(copy)


@pytest.mark.parametrize(
    "path,bad",
    [
        ("report.stage", "complete"),
        ("report.version", "0.1.24"),
        ("report.safe_to_drain", True),
        ("report.worker", "worker-1"),
        ("report.checks.0.ok", 1),
        ("report.nodes.1.health", "dead"),
        ("report.points.1.ready", False),
        ("report.source.progress", 2),
        ("report.restored.progress", 3),
        ("report.restored.marker", "f" * 32),
        ("report.final.machine_id", "mch_other"),
        ("report.events.11.kind", "estimated_loss"),
        ("report.events.12.ms", 0),
        ("report.inventory.writable", 1),
        ("armed.nodes.0.health", "dead"),
        ("armed.chosen", "pnt_premature"),
        ("armed.events.3.at", "2024-01-01T00:00:00+00:00"),
        ("complete.nodes.0.health", "alive"),
        ("complete.nodes.1.health", "dead"),
        ("complete.restored.progress", 1),
        ("complete.events.11.kind", "manual"),
        ("browser.run_id", "run_other"),
        ("browser.requests.1", "/api/recover"),
        ("browser.errors", ["error"]),
        ("browser.armed.points.0.ready", False),
        ("browser.trail.0.ns", False),
        ("browser.stages.0", "armed"),
        ("browser.checks", []),
        ("ledger.tenant", "another"),
        ("ledger.policy.allowed", True),
        ("ledger.budget.spent", 1),
        ("ledger.receipts", [{}]),
        ("ledger.operations.6.result.allowed", True),
        ("ledger.operations.6.result.policy_version", 1),
        ("ledger.operations.6.result.budget.limit", 1),
        ("ledger.operations.6.result.worker_id", "worker-1"),
        ("ledger.operations.6.result.state.marker", "0" * 32),
        ("ledger.operations.6.allocation.machine_id", "mch_other"),
        ("ledger.operations.6.status", "pending"),
        ("ledger.operations.7.status", "succeeded"),
        ("ledger.operations.7.params.generation", 2),
        ("ledger.operations.7.attempts", 1),
        ("ledger.operations.8.params.generation", 1),
        ("ledger.operations.8.result.state.tests.0.passed", False),
        ("ledger.operations.8.kind", "select"),
        ("ledger.operations.9.elapsed_ms", 99999),
        ("ledger.selected.source", "return 0"),
        ("ledger.selected.generation", 1),
        ("ledger.resources.0.destroyed", False),
        ("ledger.checkpoints.1.simulated", True),
        ("ledger.checkpoints.1.shared_ready", True),
        ("ledger.branches.0.generation", 1),
        ("interruption.0.event", "graceful_exit"),
        ("interruption.0.worker", "worker-0"),
        ("interruption.0.machine_id", "mch_other"),
        ("interruption.0.run_id", "run_other"),
        ("interruption.1.ns", 1),
        ("ec2.count", 1),
        ("ec2.remaining.addresses", 1),
        ("ec2.host_timer_verified", False),
        ("ec2.remaining.volumes", 1),
        ("ec2.estimated_compute_ipv4_gp3_usd", 0),
        ("ec2.credits_before.enabled_sufficient_after_estimates", False),
        ("ec2.settled_charge_usd", 0),
        ("recheck.by_tag_and_id.network-interfaces", 1),
        ("inventory.machines", 1),
    ],
)
def test_corruption_rejected(copy, path, bad):
    member, *route = path.split(".")

    def mutate(data):
        for key in route[:-1]:
            data = data[int(key) if isinstance(data, list) else key]
        k = int(route[-1]) if isinstance(data, list) else route[-1]
        assert not (data[k] == bad and type(data[k]) is type(bad))
        data[k] = bad

    change(copy, member, mutate)
    with pytest.raises(ValueError):
        proof.verify_bundle(copy)
