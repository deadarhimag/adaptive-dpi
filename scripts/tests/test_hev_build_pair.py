"""Check the pinned HEV build pair without running Android code."""

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("hev_build", Path(__file__).resolve().parents[1] / "test-lab/hev-build.py")
hev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hev)


class HevBuildTests(unittest.TestCase):
    def test_both_pinned_variants_produce_the_same_abi_matrix(self):
        sdk = os.environ.get("ANDROID_HOME") or os.environ["ANDROID_SDK_ROOT"]
        with tempfile.TemporaryDirectory(prefix="adpi-hev-build-") as temporary:
            output = Path(temporary) / "result"
            try:
                report = hev.build(Path(sdk), output)
            except Exception:
                for log in sorted(output.glob("*.log")):
                    print(log.name, log.read_text(encoding="utf-8", errors="replace")[-12000:])
                raise
            self.assertEqual(set(report["variants"]), {"upstream", "adapted"})
            for variant in report["variants"].values():
                self.assertEqual({abi: row["elfMachine"] for abi, row in variant.items()}, hev.ABI_MACHINES)
            print(json.dumps(report, sort_keys=True))
