"""Synthetic patient selection and batch handoff UI regression."""
import unittest

from node_ui import requires_node, run_node_ui


class HandoffSelectionUITests(unittest.TestCase):
    @requires_node
    def test_selection_and_batch_handoff(self):
        output = run_node_ui("handoff_selection_ui.js")
        self.assertIn("Handoff selection UI checks passed", output)
