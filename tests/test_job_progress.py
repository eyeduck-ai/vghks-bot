"""Synthetic crawler progress, account changes and standalone presentation."""
import unittest

from node_ui import requires_node, run_node_ui


class JobProgressTests(unittest.TestCase):
    @requires_node
    def test_dock_actions_and_notifications(self):
        run_node_ui("job_progress_ui.js")
