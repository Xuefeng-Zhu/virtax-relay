"""Exercise the public handoff with only Python, the verifier and its pinned record."""

import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_hub_trial.py"
proof = runpy.run_path(str(SCRIPT))


class Handoff(unittest.TestCase):
    def test_standalone_and_pin(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "scripts" / SCRIPT.name
            trial = root / "results/hub-handoff/trial.json"
            for path, origin in [(target, SCRIPT), (trial, proof["TRIAL"])]:
                path.parent.mkdir(parents=True)
                path.write_bytes(origin.read_bytes())
            command = [sys.executable, "-I", "-B", "-S", str(target)]
            result = subprocess.run(command, cwd=root, text=True, capture_output=True, check=True)
            self.assertFalse(result.stderr)
            lines = result.stdout.splitlines()
            self.assertLessEqual(len(lines), 9)
            self.assertLessEqual(max(map(len, lines)), 80)
            for text in (
                "offline",
                "worker-1 -> worker-0",
                "1105",
                "7101",
                "7102",
                "22.606s",
                "14.812s",
                "+7075ms",
                "422.687s",
                "human review",
            ):
                self.assertIn(text, result.stdout)
            trial.write_bytes(trial.read_bytes() + b" ")
            result = subprocess.run(command, cwd=root, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            self.assertIn("FAIL", result.stderr)

    def test_inconsistent_receipts_even_without_the_file_pin(self):
        for path, changed in [
            ("closed", False),
            ("events.3.point_id", "different"),
            ("events.5.worker", "worker-1"),
            ("events.6.inventory.port", 1),
            ("diagnosis_receipt.production_access", True),
            ("diagnosis_receipt.diagnostics.evidence_digest", "0" * 64),
            ("copy_observation.disks.redis", "0" * 64),
            ("copy_observation.redis.1105", "shipped"),
            ("copy_observation.clock_ms", 0),
            ("timeline.4.1", 1),
            ("development.events.7.point_id", "different"),
            ("development.events.12.operation_id", "wrong"),
            ("development.commands.2.receipt", "0" * 64),
            ("development.outcomes.reproduction.dead", []),
            ("development.outcomes.preview.redis.7102", "pending"),
            ("development.repair_result.task_id", "unrelated"),
            ("development.repair_result.status", "approved"),
        ]:
            with self.subTest(path=path):
                trial = proof["read_trial"]()
                node = trial
                *route, key = path.split(".")
                for step in route:
                    node = node[int(step) if isinstance(node, list) else step]
                node[int(key) if isinstance(node, list) else key] = changed
                with self.assertRaises(ValueError):
                    proof["verify"](trial)
