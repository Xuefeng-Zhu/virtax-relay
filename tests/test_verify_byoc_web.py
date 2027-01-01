"""Isolated offline CLI and consistency checks on disposable trial copies."""

import hashlib
import json
import shutil
import subprocess
import sys

import pytest

from scripts import verify_byoc_web as proof


def cli(directory):
    return subprocess.run(
        [sys.executable, "-I", "-B", "-S", proof.__file__, "--bundle", str(directory)],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_missing_or_previous_trial_is_not_web_evidence(tmp_path):
    for folder in (tmp_path, proof.ROOT / "results/byoc-native"):
        result = cli(folder)
        assert result.returncode == 1 and not result.stdout and "FAIL" in result.stderr


@pytest.mark.parametrize("bad", ['{"run":{},"run":{}}', '{"pid":NaN}', '{"pid":1e500}'])
def test_ambiguous_json_rejected(tmp_path, bad):
    (tmp_path / "web.json").write_text(bad)
    with pytest.raises(ValueError, match="Duplicate field|Invalid numeric"):
        proof.verify_bundle(tmp_path)


def test_bundle_symlink_rejected(tmp_path):
    (tmp_path / "web.json").symlink_to(proof.DEFAULT.parent / "byoc-native/finish.json")
    with pytest.raises(ValueError, match="Invalid bundle member"):
        proof.verify_bundle(tmp_path)


@pytest.mark.parametrize(
    "web,name",
    [
        (False, "../server/native.py"),
        (True, "server/native.py"),
        (False, "web/index.html"),
        (True, "web/src/../index.html"),
    ],
)
def test_source_sets_are_disjoint_and_bounded(tmp_path, web, name):
    file = tmp_path / "manifest"
    file.write_text("0" * 64 + "  " + name + "\n")
    with pytest.raises(ValueError, match="Unexpected source path"):
        proof.sources(file, web=web)
    file.write_text("")
    with pytest.raises(ValueError, match="Missing source"):
        proof.sources(file, web=web)


def test_monotonic_trail_rejects_bad_order_and_float_ns():
    for ns in (False, 1.5, 1, 0):
        with pytest.raises(ValueError):
            proof.trail(
                {"trail": [dict(kind="dropped", ns=1), dict(kind="rebuilt", ns=ns)]}, "dropped rebuilt"
            )


def test_recorded_web_cli():
    result = cli(proof.DEFAULT)
    assert result.returncode == 0 and not result.stderr
    report = json.loads(result.stdout)
    assert report["verified"] and report["tests_passed"] == 8 and report["cleanup_verified"]
    assert report["settled_charge_usd"] is None
    assert report["tunnel_down_s"] >= 45 and report["heartbeat_gap_s"] >= 45
    assert report["controller_observed_live"] is True
    assert report["browser_checks"] == 25
    assert report["source_count"] == 30 and report["web_source_count"] == 29


@pytest.mark.parametrize("member", ["sources.txt", "web-sources.txt"])
def test_manifest_digest_and_repeated_entry(tmp_path, member):
    path = tmp_path / member
    original = (proof.DEFAULT / member).read_text()
    for changed, reason in (
        ("0" * 64 + original[64:], "Source digest mismatch"),
        (original.rstrip() + "\n" + original.splitlines()[0] + "\n", "Unexpected source path"),
    ):
        path.write_text(changed)
        with pytest.raises(ValueError, match=reason):
            proof.sources(path, web=member.startswith("web-"))


def test_reverse_edits_use_current_line_numbers_and_require_current_bytes():
    current = "new\nkeep · this\nupdated\nlast".encode()
    old = "keep · this\nold\nsecond\nlast\ntail".encode()
    delta = {
        "current_sha256": hashlib.sha256(current).hexdigest(),
        "restore": [[0, 1, ""], [2, 3, "old\nsecond\n"], [3, 4, "last\ntail"]],
    }
    assert proof.restored_web_source(current, delta) == old
    for raw in (old, current.replace(b"new", b"altered")):
        with pytest.raises(ValueError, match="Current UI digest mismatch"):
            proof.restored_web_source(raw, delta)


def test_web_delta_is_pinned_outside_the_bundle(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    docs = root / "docs"
    docs.mkdir()
    delta = docs / "byoc-web-sources.json"
    original = proof.ROOT / "docs/byoc-web-sources.json"
    delta.write_bytes(original.read_bytes() + b" ")
    monkeypatch.setattr(proof, "ROOT", root)
    with pytest.raises(ValueError, match="Web source delta mismatch"):
        proof.web_delta()
    delta.unlink()
    delta.symlink_to(original)
    with pytest.raises(ValueError, match="Invalid source path"):
        proof.web_delta()


def test_trial_source_changes_cannot_hide_in_removed_lines(tmp_path, monkeypatch):
    trial = proof.DEFAULT / "web-sources.txt"
    root = tmp_path.resolve()
    for name in [row.split("  ")[1] for row in trial.read_text().splitlines()] + [
        "docs/byoc-web-sources.json"
    ]:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(proof.ROOT / name, root / name)
    monkeypatch.setattr(proof, "ROOT", root)
    assert proof.sources(trial, web=True) == 29
    for name, delta in proof.web_delta().items():
        src = root / name
        latest = src.read_bytes()
        tested = proof.restored_web_source(latest, delta)
        assert latest != tested
        for replacement in (tested, latest + b"\n"):
            src.write_bytes(replacement)
            with pytest.raises(ValueError, match="Current UI digest mismatch"):
                proof.sources(trial, web=True)
        src.write_bytes(latest)
        changed = root / "rewritten-manifest.txt"
        changed.write_text(trial.read_text().replace(hashlib.sha256(tested).hexdigest(), delta["current_sha256"]))
        with pytest.raises(ValueError, match="Source digest mismatch"):
            proof.sources(changed, web=True)


@pytest.fixture
def evidence(tmp_path):
    return shutil.copytree(proof.DEFAULT, tmp_path / "trial")


def change(folder, member, mutate):
    path = folder / f"{member}.json"
    data = json.loads(path.read_bytes())
    mutate(data)
    path.write_text(json.dumps(data))


def test_recomputed_oracle_beats_unanimous_but_wrong_digest(evidence):
    digest = json.loads((evidence / "browser.json").read_bytes())["artifact_sha256"]
    for name in ("web.json", "browser.json"):
        path = evidence / name
        text = path.read_text()
        assert digest in text
        # Replace both full digests and every short form in the operator history.
        path.write_text(text.replace(digest, "f" * 64).replace(digest[:12], "f" * 12))
    with pytest.raises(ValueError):
        proof.verify_bundle(evidence)


def test_independent_mac_and_worker_monotonic_origins(evidence):
    def offset(web):
        for row in web["trail"]:
            row["ns"] += 10**16

    def shift_sample(doc):
        doc["ns"] += 10**16
        doc["last"]["ns"] += 10**16

    change(evidence, "web", offset)
    change(evidence, "during-loss", shift_sample)
    assert proof.verify_bundle(evidence)["verified"]


def test_tunnel_failure_needs_browser_observation_while_link_is_down(evidence):
    drop = json.loads((evidence / "tunnel.json").read_bytes())["trail"][1]
    change(evidence, "browser", lambda doc: doc["trail"][1].update(ns=drop["ns"] - 1))
    with pytest.raises(ValueError):
        proof.verify_bundle(evidence)


@pytest.mark.parametrize(
    "path,value",
    [
        ("host.checks.0.ok", False),
        ("configured.assessment", "inconclusive"),
        ("web.catalog.nodes.0.placement", "excluded"),
        ("web.catalog.build", "unknown"),
        ("web.session", ""),
        ("web.pid", 0),
        ("web.trail.0.generation", 2),
        ("web.trail.1.run_id", "other-run"),
        ("web.trail.2.machine_id", "different-machine"),
        ("web.trail.2.observation_seconds", 75),
        ("web.trail.3.permitted", True),
        ("web.trail.4.permitted", True),
        ("web.trail.4.age_s", 44.99),
        ("web.trail.4.last_seen", "2020-01-01T00:00:00Z"),
        ("web.trail.4.dispatches", 2),
        ("web.trail.4.status", "ready"),
        ("web.trail.5.generation", 1),
        ("web.trail.5.dispatches", 2),
        ("web.trail.7.sha256", "0" * 64),
        ("web.trail.10.generation", 5),
        ("web.events.0.run_id", "other-run"),
        ("web.events.2.detail", "worker-0 · pool generation 2 · start"),
        ("web.events.5.kind", "restart"),
        ("web.events.7.detail", "worker-0 · pool generation 1 · checkpoint"),
        ("web.witness.worker_id", "worker-1"),
        ("web.witness.state.marker", "0" * 32),
        ("web.first.branches.0.phase", "hibernated"),
        ("web.reviewed.branches.2.state.tests.0.passed", False),
        ("web.reviewed.checkpoints.0.shared_ready", True),
        ("web.reviewed.checkpoints.0.simulated", True),
        ("web.selected.selected.source", "invalid"),
        ("web.run.selected.sha256", "0" * 64),
        ("web.run.operations.0.attempts", 2),
        ("web.run.policy.allowed", True),
        ("web.run.budget.held", 1),
        ("web.run.receipts", [{}]),
        ("web.run.resources.0.destroyed", False),
        ("web.pool.status", "ready"),
        ("web.cancelled", False),
        ("web.inventory.frozen", 1),
        ("browser.errors", ["error"]),
        ("browser.run_id", "another-run"),
        ("browser.artifact_sha256", "0" * 64),
        ("browser.checks", []),
        ("browser.first.marker", "0" * 32),
        ("browser.trail.0.machine_id", "other-machine"),
        ("browser.trail.1.status", 200),
        ("browser.trail.3.generation", 1),
        ("browser.trail.4.sha256", "0" * 64),
        ("browser.trail.2.status", "ready"),
        ("tunnel.trail.1.kind", "simulated"),
        ("during-loss.session", "a" * 32),
        ("during-loss.pid", 1),
        ("during-loss.run_id", "other-run"),
        ("during-loss.live", False),
        ("during-loss.last.dispatches", 2),
        ("during-loss.ns", 1),
        ("during-loss.ns", 2**62),
        ("inventory.writable", 1),
        ("ec2.remaining.interfaces", 1),
        ("ec2.estimated_compute_ipv4_gp3_usd", 0),
        ("ec2.credits_after.enabled_sufficient_after_estimates", False),
        ("transfer.timer", "inactive"),
        ("recheck.instance_address_detached", False),
    ],
)
def test_reject_modified_record(evidence, path, value):
    member, *keys, field = path.split(".")

    def alter(row):
        for key in keys:
            row = row[int(key) if key.isdigit() else key]
        assert row[field] != value
        row[field] = value

    change(evidence, member, alter)
    with pytest.raises(ValueError):
        proof.verify_bundle(evidence)
