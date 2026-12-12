"""Browser-state regressions for continuously loaded approval lists."""
import subprocess
import unittest
from pathlib import Path


class ApprovalScrollingUITests(unittest.TestCase):
    def test_batches_keep_the_current_filter_and_scroll_position(self):
        subprocess.run(["node", "tests/approval_scrolling_ui.js"],
                       cwd=Path(__file__).resolve().parents[1], check=True, timeout=20)
