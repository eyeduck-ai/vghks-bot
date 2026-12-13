"""Synthetic PDF ownership, reuse and report proof checks across clinical tools."""
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from vghks_sdk.models import BinaryAsset, OrderReport, OrderReportRef, PdfAttachmentRef, VisitCase

from vghks_bot.analysis_fetch import clean, validate_visits
from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.retina_download.archive import checkpoints
from vghks_bot.retina_download.collect import Patient
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_download.orders import collect_soap_scans
from vghks_bot.scanned_records import scan_id
from vghks_bot.scanner import Cancelled
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings

MRN = "TEST001"
CASE = VisitCase(MRN, date(2022, 1, 2), "O", "ONE", "70", "眼科")
PDF = PdfAttachmentRef(MRN, f"//HFS01_1A0/OPG/{MRN}/REQ/scan.pdf")
FILE = BinaryAsset(b"%PDF-1.4\n%synthetic\n%%EOF", "application/pdf")
SCAN_KEY = "scan-asset:" + scan_id(PDF)
ORDER_KEY = "download_pdf:" + digest(clean(PDF))


class ScanPdfReuseTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = BotApplication(Settings(), self.folder, BotSyntheticSDK)
        self.addCleanup(self.app.close)
        self.work = self.app.workspace(self.app.login({"username": "TEST", "password": "synthetic"})["account"]["id"])
        self.orders = SimpleNamespace(download_pdf=Mock(return_value=FILE))
        self.work.gateway.connection.orders = self.orders
        self.resources = self.work.resources
        self.store = self.work.analysis.store
        self.store.save_step(MRN, "scans-history", "scan_index", [{"pdf_ref": clean(PDF)}], self.work.username)

    def scan(self):
        return self.work.scans.download(MRN, scan_id(PDF))

    def ivi(self):
        job = Job(self.folder / "ivi", [MRN])
        sdk = SimpleNamespace(orders=self.orders)
        with checkpoints(job.folder, self.work.username) as cache:
            ctx = Patient(job, sdk, cache, 1, MRN, resources=self.resources,
                          dedicated=self.resources.dedicated(MRN, sdk, job.stopping))
            ctx.verified_cases = ctx.dedicated.prepare_cases([CASE])
            note = {"soap_structure": {"scanned_pdf_refs": [clean(PDF)]}, "issues": []}
            collect_soap_scans(ctx, CASE, note)
            self.assertEqual(ctx.issues, [])
            self.assertEqual(note["attachments"][0]["sha256"], FILE.sha256)

    def delete(self, category):
        request = {"mrns": [MRN], "categories": [category]}
        preview = self.work.library_data.preview(request)
        self.work.library_data.delete({**request, "fingerprint": preview["fingerprint"]})

    def test_simultaneous_scan_and_ivi_publish_one_pdf(self):
        entered, release = threading.Event(), threading.Event()

        def slow(ref):
            entered.set()
            self.assertTrue(release.wait(3))
            return FILE

        self.orders.download_pdf.side_effect = slow
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.scan)
            self.assertTrue(entered.wait(2))
            second = pool.submit(self.ivi)
            try:
                self.assertFalse(second.done())
            finally:
                release.set()
            self.assertFalse(first.result()["cached"])
            second.result()
        self.orders.download_pdf.assert_called_once()
        self.assertFalse(self.resources._active)

    def test_scan_then_ivi_uses_one_file_and_retains_order_after_scan_deletion(self):
        self.assertFalse(self.scan()["cached"])
        self.ivi()
        self.orders.download_pdf.assert_called_once_with(PDF)
        self.assertEqual(len(list(self.store.assets.iterdir())), 1)
        self.delete("scans")
        self.assertIsNone(self.store.step(MRN, SCAN_KEY))
        self.assertEqual(self.store.step(MRN, ORDER_KEY)["payload"]["digest"], FILE.sha256)
        self.assertEqual(self.store.asset(FILE.sha256)[0].read_bytes(), FILE.content)
        self.delete("orders")
        self.assertFalse((self.store.assets / FILE.sha256).exists())

    def test_ivi_then_scan_uses_one_file_and_retains_scan_after_order_deletion(self):
        self.ivi()
        self.assertTrue(self.scan()["cached"])
        self.orders.download_pdf.assert_called_once_with(PDF)
        self.delete("orders")
        self.assertIsNone(self.store.step(MRN, ORDER_KEY))
        self.assertEqual(self.work.scans.asset_data(MRN, scan_id(PDF))["digest"], FILE.sha256)
        self.assertEqual(self.store.asset(FILE.sha256)[0].read_bytes(), FILE.content)

    def test_foreign_reference_does_not_supply_a_pdf(self):
        stolen = self.store.save_asset("TEST002", ORDER_KEY, FILE, self.work.username)
        self.store.save_step(MRN, ORDER_KEY, "asset", stolen, self.work.username)
        self.assertFalse(self.scan()["cached"])
        self.orders.download_pdf.assert_called_once_with(PDF)

    def test_incomplete_or_invalid_content_is_not_promoted(self):
        saved = self.store.save_asset(MRN, ORDER_KEY, FILE, self.work.username)
        self.store.save_step(MRN, ORDER_KEY, "asset", saved, self.work.username, assessment={"complete": False})
        self.assertFalse(self.scan()["cached"])
        self.delete("orders")
        path = self.store.asset(FILE.sha256)[0]
        path.write_bytes(b"x" * FILE.size)
        self.ivi()
        self.assertEqual(self.orders.download_pdf.call_count, 2)
        self.assertEqual(path.read_bytes(), FILE.content)

    def test_source_invalidated_during_verification_cannot_be_promoted(self):
        self.store.save_asset(MRN, ORDER_KEY, FILE, self.work.username)

        def invalidate(*_):
            with self.resources.invalidation([MRN], {"orders"}):
                pass
            return True

        with patch("vghks_bot.clinical_resources._intact", side_effect=invalidate), self.assertRaises(Cancelled):
            self.scan()
        self.orders.download_pdf.assert_not_called()
        self.assertIsNone(self.store.step(MRN, SCAN_KEY))

    def test_report_proof_reused_within_batch_only_and_invalidated_on_login_or_clear(self):
        ref = OrderReportRef(MRN, "ONE", "O", "1")
        self.orders.get_order_report = Mock(return_value=OrderReport(ref, {}, report_text="synthetic",
                                                                   report_data_status="TEXT_AVAILABLE"))

        def read(proof, mrn=MRN):
            return self.resources.branch(mrn, OrderReportRef, "get_order_report", clean(ref), verified_cases=proof)

        with patch("vghks_bot.analysis_fetch.validate_visits", wraps=validate_visits) as validate:
            proof = self.resources.prepare_cases(MRN, [CASE])
            self.assertEqual(read(proof).source, "network")
            self.assertEqual(read(proof).source, "cache")
            self.assertEqual(validate.call_count, 1)
        with self.assertRaises(ValueError):
            read(proof, "TEST002")
        with self.resources.invalidation([MRN], {"visits"}):
            pass
        with self.assertRaises(ValueError):
            read(proof)
        proof = self.resources.prepare_cases(MRN, [CASE])
        self.resources.reset()
        with self.assertRaises(ValueError):
            read(proof)
        self.orders.get_order_report.assert_called_once_with(ref)

    def test_mirrored_order_descriptors_only_check_disk_once(self):
        def read():
            return self.resources.branch(MRN, PdfAttachmentRef, "download_pdf", clean(PDF), verified_cases=[CASE])
        self.assertEqual(read().source, "network")
        with patch.object(self.store, "asset", wraps=self.store.asset) as asset:
            self.assertEqual(read().source, "cache")
            asset.assert_called_once_with(FILE.sha256)
