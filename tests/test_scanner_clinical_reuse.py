"""Registration checks and encounter content have separate cache lifetimes."""
import tempfile
import unittest
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from vghks_sdk import OutpatientPatient, SoapRecord, VisitCase

from vghks_bot.clinical_resources import ClinicalResources
from vghks_bot.library import Library
from vghks_bot.review import case_key, record_case
from vghks_bot.scanner import ScanState
from vghks_bot.settings import Settings, today
from vghks_bot.storage import Journal
from vghks_bot.workflow import patient_value, run_workflow


class RegistrationReuseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = Library(self.root / "clinical.sqlite3")
        self.settings = Settings(username="DOC1", password="test-password")
        self.day = today() - timedelta(days=3)
        self.case = VisitCase("TEST001", self.day, "O", "CASE", "70", "眼科", index=1,
                              detail_params={"dbSource": "archive", "hid": "private-session",
                                             "password": "private-password"})
        self.row = patient_value(OutpatientPatient("TEST001", "合成病人", self.day, "F", "60",
                                                   "70", "01", "DOC1", True))
        self.records = SimpleNamespace(
            get_visit_cases=Mock(return_value=[self.case]),
            get_soap=Mock(side_effect=lambda case: SoapRecord(case, ("Synthetic record",))))
        self.sdk = SimpleNamespace(records=self.records, auth=SimpleNamespace(
            check=lambda **_: SimpleNamespace(ok=True)))

    def scan(self):
        state = ScanState(self.day, self.day, id="scan", account=self.settings.username)
        state.journal = Journal(self.root, self.library)
        run_workflow(state, self.settings, self.library, rows=[self.row], sdk_factory=lambda _: nullcontext(self.sdk))
        return state.snapshot()

    def test_scan_writes_only_shareable_selectors_and_rechecking_attendance_reuses_soap(self):
        then = self.day.isoformat() + "T12:00:00+08:00"
        with patch("vghks_bot.library.timestamp", return_value=then):
            saved, = self.scan()["records"]
        self.assertEqual(saved["detail_params"], {"dbSource": "archive"})
        self.assertEqual(len(saved["query_selector_sha256"]), 64)
        for file in self.root.iterdir():
            self.assertNotIn(b"private-", file.read_bytes())
        record = self.library.get_record(case_key(self.case))
        self.assertEqual(record["updated_at"], then)
        case = record_case(record, self.case.mrn)
        self.assertTrue(ClinicalResources.cached_soap_record(record, self.case.mrn, case, dedicated=True))

        # A visit checked on the clinic day still needs a final registration check.
        self.records.get_visit_cases.return_value = [case]
        result = self.scan()
        self.assertEqual(result["counts"]["soap_cached"], 1)
        self.assertEqual(self.records.get_visit_cases.call_count, 2)
        self.records.get_soap.assert_called_once_with(self.case)

    def test_changed_or_incomplete_snapshots_cannot_satisfy_a_new_registration(self):
        key = case_key(self.case)
        self.scan()
        self.records.get_visit_cases.return_value = [replace(self.case, detail_params={"dbSource": "new"})]
        self.row["room"] = "02"
        self.assertEqual(self.scan()["counts"]["soap_cached"], 0)
        record = self.library.get_record(key, include_versions=False)
        self.assertEqual(record["detail_params"], {"dbSource": "new"})
        record.pop("soap_structure")
        self.library.save_record(record, self.settings.username, "legacy")
        self.row["room"] = "03"
        self.assertEqual(self.scan()["counts"]["soap_cached"], 0)
        self.assertEqual(self.records.get_soap.call_count, 3)

    def test_rejects_response_from_another_archive_before_stamping_selector(self):
        wrong = replace(self.case, detail_params={"dbSource": "wrong"})
        self.records.get_soap.side_effect = lambda _: SoapRecord(wrong, ("Other record",))
        result = self.scan()
        self.assertEqual(result["issues"][0]["code"], "SOAP_CASE_MISMATCH")
        self.assertIsNone(self.library.get_record(case_key(self.case)))
