"""Focused, synthetic utility control lifecycle and confirmation regression."""
import unittest

from node_ui import requires_node, run_node_ui


class UtilityControlsUITests(unittest.TestCase):
    @requires_node
    def test_clocks_dock_and_comparison_confirmation(self):
        output = run_node_ui("utility_controls_ui.js")
        self.assertIn("Utility control clocks, dock placement, confirmations and selection isolation checks passed", output)


if __name__ == "__main__":
    unittest.main()
