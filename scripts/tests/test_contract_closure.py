"""Exercise the existing closure probe and retain its full local result."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ContractClosureControls(unittest.TestCase):
    def test_existing_coordinator_and_history_controls(self):
        script = Path(__file__).resolve().parents[1] / "contract-closure.py"
        with tempfile.TemporaryDirectory() as work:
            output = Path(work) / "closure.json"
            result = subprocess.run([sys.executable, "-B", str(script), "--output", str(output)],
                                    capture_output=True, check=False, timeout=30)
            receipt = json.loads(output.read_bytes())
        self.assertEqual(result.returncode, 0, receipt)
        self.assertEqual(receipt["overall"], "PASS")
        self.assertEqual([(r["probe"], r["fault"]) for r in receipt["rows"]], [
            ("coordination", ""), ("coordination", "priority"), ("coordination", "lock"),
            ("coordination", "early-release"), ("coordination", "cancel-both"),
            ("coordination", "retag-stale"), ("history", ""), ("history", "partial-replace"),
        ])
        self.assertTrue(all(r["pass"] for r in receipt["rows"]))
