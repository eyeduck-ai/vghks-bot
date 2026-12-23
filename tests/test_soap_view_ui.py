"""Check that saved SOAP evidence keeps its meaning in the shared viewer."""
import subprocess
import unittest
from pathlib import Path


class SoapViewUITests(unittest.TestCase):
    def test_tag_highlights_and_navigation(self):
        subprocess.run(["node", "tests/soap_view_ui.js"],
                       cwd=Path(__file__).resolve().parents[1], check=True, timeout=20)
