"""Browser-state regressions for bounded patient pages and lazy SOAP details."""
import unittest

from node_ui import run_node_ui


class ReviewPagingUITests(unittest.TestCase):
    def test_pages_details_and_late_responses_keep_their_account_task_scope(self):
        run_node_ui("review_paging_ui.js", timeout=20)
