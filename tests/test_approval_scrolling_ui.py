"""Browser-state regressions for continuously loaded approval lists."""
import unittest

from node_ui import run_node_ui


class ApprovalScrollingUITests(unittest.TestCase):
    def test_batches_keep_the_current_filter_and_scroll_position(self):
        run_node_ui("approval_scrolling_ui.js", timeout=20)
