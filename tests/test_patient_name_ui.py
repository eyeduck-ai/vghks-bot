"""Patient-name display uses an SDK profile without rewriting clinical source data."""
import unittest

from node_ui import requires_node, run_node_ui


class PatientNameUITests(unittest.TestCase):
    @requires_node
    def test_profile_display_copy_and_source_preservation(self):
        output = run_node_ui("patient_name_ui.js")
        self.assertIn(
            "SDK-configured patient names, source isolation, safe rendering and raw preservation checks passed",
            output,
        )


if __name__ == "__main__":
    unittest.main()
