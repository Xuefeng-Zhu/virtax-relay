"""Exercise the isolated archive CLI. Mutations touch only the temporary copy."""

import json
import shutil
import subprocess
import sys

from scripts import archive_checks

SCRIPTS = archive_checks.HERE
NAMES = "agent_point ci egress fleet invoice native pair races resident".split()


def run(folder, *args):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(folder / "archive_checks.py"), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_archive_cli():
    cli = run(SCRIPTS)
    assert cli.returncode == 0 and not cli.stderr
    report = json.loads(cli.stdout)
    checks = report["checks"]
    assert report["verified"] and all(c["verified"] for c in checks)
    assert [c["name"] for c in checks] == NAMES
    for c in checks:
        native = c["name"] in {"agent_point", "native", "pair", "egress"}
        assert c["source"] == ("native archive" if native else "local archive")
        assert (SCRIPTS.parent / c["evidence"]).exists()
    invalid = run(SCRIPTS, "--private-input")
    assert invalid.returncode == 2 and not invalid.stdout and "private-input" not in invalid.stderr


def test_bad_invoice_fails_one_check(tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    for name in [
        "archive_checks",
        "resident",
        "resident_guest",
        "sybil",
        *["verify_" + n for n in NAMES],
    ]:
        shutil.copy(SCRIPTS / f"{name}.py", folder)
    (tmp_path / "server").symlink_to(SCRIPTS.parent / "server", target_is_directory=True)
    for name in ("agent-point", "aws", "ci", "egress", "fleet", "invoice", "pair", "resident"):
        shutil.copytree(SCRIPTS.parent / "results" / name, tmp_path / "results" / name)
    invoice = tmp_path / "results/invoice/trial.json"
    trial = json.loads(invoice.read_bytes())
    trial["cases"]["unknown"]["manifest"]["task"] = "private-marker"
    invoice.write_text(json.dumps(trial))
    cli = run(folder)
    assert cli.returncode == 1 and not cli.stderr and "private-marker" not in cli.stdout
    report = json.loads(cli.stdout)
    assert report["verified"] is False
    assert [c["name"] for c in report["checks"] if not c["verified"]] == ["invoice"]


def test_unexpected_output_and_timeout_fail_closed(monkeypatch):
    def broken(cmd, **kwargs):
        if cmd[-1].endswith("verify_pair.py"):
            raise subprocess.TimeoutExpired(cmd, 15, output="private-marker")
        return subprocess.CompletedProcess(cmd, 0, '{"verified": true, "data": "private-marker"}', "")

    monkeypatch.setattr(subprocess, "run", broken)
    report = archive_checks.verify_all()
    assert report["verified"] is False and "private-marker" not in json.dumps(report)
    for c in report["checks"]:
        assert not c["verified"]
        assert c["error"] == ("timeout" if c["name"] == "pair" else "unexpected_output")
