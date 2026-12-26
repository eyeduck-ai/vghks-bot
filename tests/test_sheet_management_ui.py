"""Synthetic DOM checks for independent online surgery-sheet management."""
import unittest

from node_ui import requires_node, run_node_ui


class SheetManagementUITests(unittest.TestCase):
    @requires_node
    def test_account_copy_and_campus_controls(self):
        output = run_node_ui("sheet_connection_ui.js")
        self.assertIn("Sheet connection and campus UI checks passed", output)

    @requires_node
    def test_management_flows(self):
        output = run_node_ui("sheet_management_ui.js")
        self.assertIn("Sheet management UI checks passed", output)
