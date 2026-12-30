"""IVI report branches share an account library, never the foreground SDK session."""
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock

from vghks_sdk import ParseError
from vghks_sdk.models import (
    BinaryAsset,
    OrderDetail,
    OrderDetailRef,
    OrderReport,
    OrderReportRef,
    PacsImageRef,
    PacsStudy,
    PacsStudyRef,
    PdfAttachmentRef,
    VisitCase,
)

from vghks_bot.analysis_fetch import PatientCollector, clean
from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.encoding import _report_attachment_scope
from vghks_bot.retina_download.archive import checkpoints
from vghks_bot.retina_download.collect import Patient
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_download.orders import collect_orders, collect_soap_scans
from vghks_bot.scanner import ScanState
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings

MRN, OLD, EXAM = "TEST001", "OLDTEST", "Microsonography"
CASE = VisitCase(OLD, date(2020, 1, 2), "O", "ONE", "70", "眼科", lookup_mrn=MRN)
DETAIL = OrderDetailRef(OLD, "ONE", "O", "1")
REPORT = OrderReportRef(OLD, "ONE", "O", "1", fee_code="OCT")
STUDY = PacsStudyRef(OLD, "REQ1")
IMAGE = PacsImageRef(OLD, "REQ1", uid="123")
PDF = PdfAttachmentRef(OLD, rf"\\hfs01_1A0\REPORT\{OLD}\synthetic.pdf")
ORDER = {"mrn": MRN, "source_mrn": OLD, "case_no": "ONE", "case_type": "O", "id": "demo", "name": EXAM,
         "status": "已執行", "_links": {"detail": [clean(DETAIL)]}}
BRANCHES = {
    "get_order_detail": DETAIL, "get_order_report": REPORT, "get_pacs_study": STUDY,
    "download_pacs_image": IMAGE, "download_pdf": PDF,
}


class SharedOrdersTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        app = BotApplication(Settings(), self.folder, BotSyntheticSDK)
        self.addCleanup(app.close)
        self.work = app.workspace(app.login({"username": "TEST", "password": "synthetic"})["account"]["id"])
        self.store = self.work.analysis.store
        self.orders = Mock(spec=list(BRANCHES))
        self.orders.get_order_detail.return_value = OrderDetail(DETAIL, {"eye": "OD"}, (REPORT,))
        self.orders.get_order_report.return_value = OrderReport(
            REPORT, {"exam": "OCT"}, (PDF,), (STUDY,), "OD", "TEXT_AVAILABLE")
        self.orders.get_pacs_study.return_value = PacsStudy(STUDY, (IMAGE,), "IMAGES_AVAILABLE")
        self.orders.download_pacs_image.return_value = BinaryAsset(b"\xff\xd8\xffsynthetic\xff\xd9", "image/jpeg")
        self.orders.download_pdf.return_value = BinaryAsset(b"%PDF-1.2\n%%EOF", "application/pdf")

    def patient(self, folder):
        job = Job(self.folder / folder, [MRN])
        sdk = SimpleNamespace(orders=self.orders)
        resources = self.work.resources
        cache = self.enterContext(checkpoints(job.folder, self.work.username))
        ctx = Patient(job, sdk, cache, 1, MRN, resources=resources,
                      dedicated=resources.dedicated(MRN, sdk, job.stopping))
        ctx.verified_cases = ctx.dedicated.prepare_cases([CASE])
        return ctx

    def capture_scope(self):
        scopes = {}
        for method in BRANCHES:
            def capture(_reference, name=method):
                scopes.setdefault(name, []).append(_report_attachment_scope.get())
                return DEFAULT
            getattr(self.orders, method).side_effect = capture
        return scopes

    def test_ivi_skips_jitter_for_report_images_only(self):
        scopes = self.capture_scope()
        row, = collect_orders(self.patient("integrated"), [ORDER], {EXAM})
        self.assertEqual(row["report_status"], "ready")
        self.assertEqual(scopes, {name: [name == "download_pacs_image"] for name in BRANCHES})
        self.assertFalse(_report_attachment_scope.get())

    def test_advanced_analysis_scopes_only_images_with_or_without_shared_worker(self):
        self.work.gateway.connection.orders = self.orders
        scopes = self.capture_scope()
        for review in (self.work.review, None):
            with self.subTest(shared=bool(review)):
                scopes.clear()
                state = ScanState(CASE.visit_date, CASE.visit_date, kind="analysis")
                state.data["counts"].update(analysis_cached=0, analysis_fetched=0)
                collector = PatientCollector(self.store, state, {"mrn": MRN},
                    replace(self.work.settings, username="TEST", password="synthetic"),
                    self.work.sdk_factory, {"force": True}, review=review)
                self.addCleanup(collector.stack.close)
                collector.allowed_mrns, collector.verified_cases = {MRN, OLD}, [CASE]
                row = collector.collect_order([{"order": {"detail_ref": clean(DETAIL)}}], "demo", False)
                self.assertFalse(collector.issues)
                self.assertEqual(row["status"], "complete")
                self.assertEqual(scopes, {name: [name == "download_pacs_image"] for name in BRANCHES})
                self.assertFalse(_report_attachment_scope.get())

    def test_two_way_reuse_with_alias_and_new_checkpoint(self):
        first = self.patient("first")
        row, = collect_orders(first, [ORDER], {EXAM})
        self.assertEqual(first.issues, [])
        self.assertEqual(row["report_status"], "ready")
        self.assertEqual([a["kind"] for a in row["attachments"]], ["image", "pdf"])
        for forbidden in ("file_path", "img_url", "_links", "synthetic.pdf"):
            self.assertNotIn(forbidden, json.dumps(row))
        for method, ref in BRANCHES.items():
            getattr(self.orders, method).assert_called_once_with(ref)
            shared = self.work.resources.branch(MRN, type(ref), method, clean(ref), verified_cases=[CASE])
            self.assertEqual(shared.source, "cache")
        self.orders.reset_mock()
        other = self.patient("other")
        self.assertEqual(collect_orders(other, [ORDER], {EXAM}), [row])
        self.assertEqual(other.controller.state["cached"], 5)
        self.assertEqual(self.orders.mock_calls, [])
        for item in row["attachments"]:
            self.assertTrue(other.store.valid(1, item))

        # A scanned SOAP referencing the same PDF should also hit the main library.
        soap = {"soap_structure": {"scanned_pdf_refs": [clean(PDF)]}, "issues": []}
        scan = self.patient("scan")
        collect_soap_scans(scan, CASE, soap)
        self.assertEqual(soap["attachments"][0]["sha256"], row["attachments"][1]["sha256"])
        self.assertEqual(scan.controller.state["cached"], 1)
        self.assertEqual(self.orders.mock_calls, [])

    def test_missing_legacy_navigation_is_repaired_without_losing_images(self):
        ctx = self.patient("legacy")
        key = "get_order_detail:" + digest(clean(DETAIL))
        legacy = clean(self.orders.get_order_detail.return_value)
        del legacy["report_refs"]
        self.store.save_step(MRN, key, "report", legacy, self.work.username, assessment={"complete": True})
        row, = collect_orders(ctx, [ORDER], {EXAM})
        self.orders.get_order_detail.assert_called_once_with(DETAIL)
        self.assertEqual(len(row["attachments"]), 2)
        self.assertEqual(self.store.step(MRN, key)["payload"]["report_refs"], [clean(REPORT)])

    def test_shared_branch_checks_nested_references_against_parent_on_read_and_reuse(self):
        self.work.gateway.connection.orders = self.orders
        other_sequence = replace(REPORT, sequence_no="2")
        cases = (
            ("get_order_detail", "report_refs", other_sequence, replace(REPORT, case_no="OTHER"),
             "ORDER_REF_CASE_MISMATCH"),
            ("get_order_detail", "report_refs", other_sequence, replace(REPORT, case_type="E"),
             "ORDER_REF_CASE_MISMATCH"),
            ("get_pacs_study", "images", IMAGE, replace(IMAGE, request_no="OTHER"),
             "PACS_REF_REQUEST_MISMATCH"),
        )
        for method, field, valid, unrelated, code in cases:
            with self.subTest(method=method, unrelated=unrelated):
                ref = BRANCHES[method]
                key = method + ":" + digest(clean(ref))
                read = getattr(self.orders, method)
                good = replace(read.return_value, **{field: (valid,)})
                bad = replace(good, **{field: (unrelated,)})
                read.reset_mock()
                read.return_value = bad

                branch = partial(self.work.resources.branch, MRN, type(ref), method, clean(ref), verified_cases=[CASE])
                previous = self.store.step(MRN, key)
                with self.assertRaises(ParseError) as error:
                    branch(force=True)
                self.assertEqual(error.exception.info.code, code)
                self.assertEqual(self.store.step(MRN, key), previous)
                for prefix in ("", "history-asset:"):
                    self.store.save_step(MRN, prefix + key, "report", clean(bad), self.work.username,
                                         assessment={"complete": True})
                read.return_value = good
                self.assertEqual(branch().value, clean(good))
                self.assertEqual(branch().source, "cache")
                self.assertEqual(read.call_count, 2)

    def test_ivi_keeps_valid_siblings_without_publishing_mixed_references(self):
        self.orders.get_order_detail.return_value = replace(
            self.orders.get_order_detail.return_value, report_refs=(replace(REPORT, case_no="OTHER"), REPORT))
        self.orders.get_pacs_study.return_value = replace(
            self.orders.get_pacs_study.return_value, images=(IMAGE, replace(IMAGE, request_no="OTHER")))
        row, = collect_orders(self.patient("mixed"), [ORDER], {EXAM})
        self.assertEqual(row["report_status"], "partial")
        self.assertIn("ORDER_REF_CASE_MISMATCH", row["issues"])
        self.assertIn("PACS_REF_REQUEST_MISMATCH", row["issues"])
        self.orders.get_order_report.assert_called_once_with(REPORT)
        self.orders.download_pacs_image.assert_called_once_with(IMAGE)
        self.assertEqual([a["kind"] for a in row["attachments"]], ["image", "pdf"])
        for method in ("get_order_detail", "get_pacs_study"):
            key = method + ":" + digest(clean(BRANCHES[method]))
            self.assertIsNone(self.store.step(MRN, key))
            self.assertIsNone(self.store.step(MRN, "history-asset:" + key))

    def test_main_report_supersedes_legacy_ivi_checkpoint_but_reuses_its_valid_files(self):
        ctx = self.patient("existing")
        legacy = Patient(ctx.controller, ctx.sdk, ctx.store, 1, MRN)
        old, = collect_orders(legacy, [ORDER], {EXAM})
        self.assertEqual(old["reports"][0]["text"], "OD")
        self.orders.get_order_report.return_value = replace(
            self.orders.get_order_report.return_value, report_text="updated")
        for method in ("get_order_detail", "get_order_report", "get_pacs_study"):
            ref = BRANCHES[method]
            self.work.resources.branch(MRN, type(ref), method, clean(ref), verified_cases=[CASE],
                                       dedicated=ctx.dedicated)
        self.orders.reset_mock()
        current, = collect_orders(ctx, [ORDER], {EXAM})
        self.assertEqual(current["reports"][0]["text"], "updated")
        self.assertEqual(current["attachments"], old["attachments"])
        self.assertEqual(ctx.controller.state["cached"], 5)
        self.assertEqual(self.orders.mock_calls, [])

    def test_unverified_alias_cannot_reuse_an_existing_main_cache(self):
        collect_orders(self.patient("verified"), [ORDER], {EXAM})
        self.orders.reset_mock()
        ctx = self.patient("unverified")
        ctx.verified_cases = ctx.dedicated.prepare_cases([VisitCase(MRN, CASE.visit_date, "O", "ONE", "70", "眼科")])
        row, = collect_orders(ctx, [ORDER], {EXAM})
        self.assertEqual(row["report_status"], "failed")
        self.assertEqual(ctx.files, {})
        self.assertEqual(self.orders.mock_calls, [])

    def test_corrupted_image_is_not_reused_and_only_it_is_refetched(self):
        collect_orders(self.patient("first"), [ORDER], {EXAM})
        expected = self.orders.download_pacs_image.return_value
        path, _ = self.store.asset(expected.sha256)
        path.write_bytes(b"\xff\xd8\xffcorrupted\xff\xd9")
        self.orders.reset_mock()
        ctx = self.patient("fresh")
        row, = collect_orders(ctx, [ORDER], {EXAM})
        self.assertEqual(row["report_status"], "ready")
        self.assertEqual(ctx.controller.state["cached"], 4)
        self.orders.download_pacs_image.assert_called_once_with(IMAGE)
        self.assertEqual(len(self.orders.mock_calls), 1)
        self.assertEqual(path.read_bytes(), expected.content)


if __name__ == "__main__":
    unittest.main()
