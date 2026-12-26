"""Synthetic UI regression for one-click JSON downloads of individual earnings reports."""
import unittest

from node_ui import requires_node, run_node_ui


class EarningsExportUITests(unittest.TestCase):
    @requires_node
    def test_row_download_and_request_lifecycle(self):
        output = run_node_ui("earnings_export_ui.js")
        self.assertIn(
            "Earnings row downloads, cancellation and retry checks passed",
            output,
        )


if __name__ == "__main__":
    unittest.main()
