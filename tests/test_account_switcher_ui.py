"""Synthetic account presentation and asynchronous switching regression checks."""
import unittest

from node_ui import requires_node, run_node_ui


class AccountSwitcherUITests(unittest.TestCase):
    @requires_node
    def test_account_cards_and_switching_lifecycle(self):
        output = run_node_ui("account_switcher_ui.js")
        self.assertIn("Account cards, switching isolation, navigation memory and cancellation checks passed", output)


if __name__ == "__main__":
    unittest.main()
