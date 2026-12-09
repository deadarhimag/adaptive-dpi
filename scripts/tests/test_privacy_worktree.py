"""Run the real publication gate on the current Git worktree and index."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from privacy_scan import ROOT, scan_index, scan_worktree


class PrivacyWorktreeTest(unittest.TestCase):
    def test_current_tree_and_index_publication_gate(self):
        for result in (scan_worktree(ROOT, ()), scan_index(ROOT, ())):
            self.assertEqual(result["findings"], [])
