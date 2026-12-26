"""Check that saved SOAP evidence keeps its meaning in the shared viewer."""
import unittest

from node_ui import run_node_ui


class SoapViewUITests(unittest.TestCase):
    def test_tag_highlights_and_navigation(self):
        run_node_ui("soap_view_ui.js", timeout=20)
