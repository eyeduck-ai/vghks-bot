"""Incremental IVI order reads use a synthetic SDK and the real account cache."""
import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from vghks_sdk.models import (
    BinaryAsset,
    ClinicalOrder,
    OrderDetail,
    OrderDetailRef,
    OrderHistoryFilter,
    OrderReport,
    OrderReportRef,
    PacsImageRef,
    PacsStudy,
    PacsStudyRef,
    PdfAttachmentRef,
    VisitCase,
)

from vghks_bot.analysis_fetch import clean, order_identity
from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.order_indexes import OrderIndexes
from vghks_bot.report_cache import order_revision
from vghks_bot.retina_download.archive import checkpoints
from vghks_bot.retina_download.collect import Patient
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_download.orders import collect_orders, scan_orders
from vghks_bot.review import case_key
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings, timestamp, today

MRN, EXAM = "SYN001", "Microsonography"
ALL_DAYS = OrderHistoryFilter().lookback_days


class DailyOrderTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        app = BotApplication(Settings(), self.folder, BotSyntheticSDK)
        self.addCleanup(app.close)
        self.work = app.workspace(app.login({"username": "TEST", "password": "synthetic"})["account"]["id"])
        self.day = today()
        self.date = self.day.isoformat()
        self.recent = VisitCase(MRN, self.day, "O", "NEW", "70", "眼科")
        self.older = replace(self.recent, visit_date=self.day - timedelta(days=21), case_no="OLD")
        self.eyes = [self.recent, self.older]
        self.visits = [*self.eyes, replace(self.recent, case_no="MED", section_code="10", section_name="內科")]
        self.orders = Mock()
        self.cases, self.histories = {}, {}
        self.orders.get_case_orders.side_effect = lambda case: self.cases.get(case.case_no, [])
        self.orders.get_order_history.side_effect = lambda mrn, query, **kw: self.histories.get(
            (query.lookback_days, query.category), [])

    def patient(self, folder):
        job = Job(self.folder / folder, [MRN])
        sdk, resources = SimpleNamespace(orders=self.orders), self.work.resources
        cache = self.enterContext(checkpoints(job.folder, self.work.username))
        ctx = Patient(job, sdk, cache, 1, MRN, resources=resources,
                      dedicated=resources.dedicated(MRN, sdk, job.stopping))
        ctx.verified_cases = ctx.dedicated.prepare_cases(self.visits)
        return ctx

    def order(self, case, **links):
        day = case.visit_date.isoformat()
        return ClinicalOrder(MRN, case.case_no, "O", EXAM, day, day, status="已執行", **links)

    def test_refresh_finds_new_and_cross_visit_execution_without_replacing_the_full_history(self):
        ctx = self.patient("today")
        old = self.order(self.older, report_ref=OrderReportRef(MRN, "OLD", "O", "1"))
        self.histories[ALL_DAYS, "*"] = [old]
        scan_orders(ctx, self.visits, self.eyes)
        self.orders.reset_mock()
        new = self.order(self.recent, report_ref=OrderReportRef(MRN, "NEW", "O", "1"))
        self.cases["NEW"] = [new]
        executed = replace(old, execution_date=f"{self.day.year - 1911}/{self.day:%m/%d} 14:50")
        self.histories[1, "*"] = [new, executed, self.order(self.older), self.order(self.visits[-1])]
        rows = scan_orders(ctx, self.visits, self.eyes, refresh_day=self.date)
        self.assertEqual([row["case_no"] for row in rows], ["NEW", "OLD", "MED"])
        self.orders.get_case_orders.assert_called_once_with(self.recent)
        self.orders.get_order_history.assert_called_once()
        query = self.orders.get_order_history.call_args.args[1]
        self.assertEqual((query.lookback_days, query.category, query.order_date), (1, "*", None))
        store = self.work.analysis.store
        self.assertEqual(store.step(MRN, "orders-history:*")["payload"], clean([old]))
        self.assertEqual(store.step(MRN, "orders-case:" + digest(self.recent.identity))["payload"], clean([new]))
        self.orders.reset_mock()
        final = scan_orders(ctx, self.visits, self.eyes, in_range=lambda _: False, prior=rows)
        self.assertEqual([row["execution_date"] for row in final], [self.date, executed.execution_date, self.date])
        self.assertEqual(self.orders.mock_calls, [])
        self.assertFalse(ctx.issues)

    def test_history_pass_uses_prior_attachment_owners_without_modifying_the_published_rows(self):
        ctx = self.patient("stages")
        case_order = self.order(self.older, pacs_ref=PacsStudyRef(MRN, "STUDY"))
        self.cases["OLD"] = [replace(case_order, status="未執行")]
        rows = scan_orders(ctx, self.visits, self.eyes, history=False,
                           in_range=lambda day: day == self.older.visit_date.isoformat())
        self.orders.get_case_orders.assert_called_once_with(self.older)
        self.orders.get_order_history.assert_not_called()
        before = deepcopy(rows)
        pdf = PdfAttachmentRef(MRN, rf"\\hfs01_1A0\REPORT\{MRN}\synthetic.pdf")
        self.histories[ALL_DAYS, "*"] = [replace(case_order, case_no="", pdf_refs=(pdf,))]
        final, = scan_orders(ctx, self.visits, self.eyes, in_range=lambda _: False, prior=rows)
        self.assertEqual(rows, before)
        self.assertEqual(final["id"], rows[0]["id"])
        self.assertEqual(final["status"], case_order.status)
        self.assertEqual(final["_links"]["pdf"], [clean(pdf)])
        self.assertEqual(self.orders.get_order_history.call_count, 2)
        self.orders.get_case_orders.assert_called_once_with(self.older)
        self.assertFalse(ctx.issues)
        foreign = [dict(rows[0], mrn="OTHER"), dict(rows[0], source_mrn="OTHER")]
        self.assertEqual(scan_orders(ctx, self.visits, self.eyes, history=False,
                                     in_range=lambda _: False, prior=foreign), [])
        self.assertEqual({issue["code"] for issue in ctx.issues}, {"ORDER_PATIENT_MISMATCH", "ORDER_CASE_UNVERIFIED"})

    def test_ivi_supplement_changes_current_order_in_review_and_cataract_without_replacing_coverage(self):
        # No new visit. The examination ordered during a previous encounter
        # now has an execution date, even though the recent query has fewer links.
        ctx = self.patient("changed")
        history, store = self.work.review.history, self.work.analysis.store
        store.save_step(MRN, "visits", "visits", clean(self.visits), self.work.username)
        original = replace(self.order(self.older, detail_ref=OrderDetailRef(MRN, "OLD", "O", "1"),
                                      pacs_ref=PacsStudyRef(MRN, "ORIGINAL")),
                           name="DBR, free charge", execution_date="", status="未執行")
        self.histories[ALL_DAYS, "*"] = [original]
        self.cases["OLD"] = [original]
        scan_orders(ctx, self.visits, self.eyes)
        key = order_identity(clean(original))
        stale = {"status": "not_executed", "order": clean(original),
                 "order_revision": order_revision(clean([original]))}
        for prefix, kind in [("history-order:", "order_report"), ("collected-order:", "order")]:
            store.save_step(MRN, prefix + key, kind, stale, self.work.username)
        self.assertEqual(history._stored(MRN, "order_report", key)[0]["status"], "not_executed")
        full = store.step(MRN, "orders-history:*")
        changed = replace(original, execution_date=self.date, status="已執行", pacs_ref=None)
        self.histories[1, "*"] = [changed]
        scan_orders(ctx, self.visits, self.eyes, refresh_day=self.date)
        # Even another window with no matching result is not a deletion.
        self.histories[1, "*"] = []
        scan_orders(ctx, self.visits, self.eyes, refresh_day=self.date)
        self.orders.reset_mock()
        for resource, reference in (("orders", ""), ("case_orders", case_key(self.older))):
            (row,), _ = history._stored(MRN, resource, reference)
            self.assertEqual((row["id"], row["status"], row["execution_date"]), (key, "已執行", self.date))
        self.assertTrue(any(x["pacs_ref"] for x in history.order(MRN, key)))
        self.assertIsNone(history._stored(MRN, "order_report", key)[0])
        cataract, = self.work.analysis.cataract_orders(MRN)
        self.assertEqual((cataract["execution_status"], cataract["date"]), ("已執行", self.date))
        self.assertFalse(cataract["report_complete"])
        self.assertEqual(store.step(MRN, "orders-history:*"), full)
        self.assertEqual(self.orders.mock_calls, [])
        # A subsequent verified single encounter correction takes precedence.
        updated = replace(changed, execution_date=self.older.visit_date.isoformat())
        self.cases["OLD"] = [updated]
        scan_orders(ctx, self.visits, self.eyes, refresh_day=self.older.visit_date.isoformat(), history=False)
        self.assertEqual(self.work.analysis.cataract_orders(MRN)[0]["date"], updated.execution_date)

    def test_recent_coverage_never_certifies_history_or_follows_a_changed_encounter(self):
        indexes = OrderIndexes(self.work, MRN, self.visits)
        first = self.order(self.older, detail_ref=OrderDetailRef(MRN, "OLD", "O", "1"))
        corrected = replace(first, execution_date=self.date)
        old_date = first.order_date
        older = old_date + "T00:00:00.000000+08:00"
        indexes.save_recent("*", clean([corrected, self.order(self.older)]), self.date, self.date, timestamp(), {})
        indexes.save_recent("*", clean([first]), old_date, old_date, older, {})
        self.assertEqual(indexes.current()[0], {"*": clean([corrected])})
        self.assertFalse(any(indexes.required_steps()))
        self.assertFalse(any(indexes.required_steps(self.older)))
        self.assertFalse(self.work.analysis.store.step(MRN, "orders-history:*"))
        indexes.save_recent("*", clean([first]), old_date, self.date, timestamp(), {"complete": False})
        self.assertEqual(indexes.current()[0], {"*": clean([corrected])})
        amended = replace(self.older, detail_params={"dbSource": "archive"})
        self.assertFalse(OrderIndexes(self.work, MRN, [amended]).current()[0])
        self.assertFalse(OrderIndexes(self.work, MRN, [self.recent]).current()[0])
        with self.assertRaises(ValueError):
            indexes.save_recent("*", [dict(clean(corrected), mrn="OTHER")], old_date, self.date, timestamp(), {})

    def test_refresh_updates_report_manifests_once_and_only_downloads_new_images(self):
        detail = OrderDetailRef(MRN, "NEW", "O", "1")
        report = OrderReportRef(MRN, "NEW", "O", "1", fee_code="OCT")
        study = PacsStudyRef(MRN, "STUDY")
        first, second = [PacsImageRef(MRN, "STUDY", uid=uid) for uid in ("1", "2")]
        pdf = PdfAttachmentRef(MRN, rf"\\hfs01_1A0\REPORT\{MRN}\synthetic.pdf")
        self.cases["NEW"] = [self.order(self.recent, detail_ref=detail)]
        self.orders.get_order_detail.return_value = OrderDetail(detail, {"eye": "OD"}, (report,))
        self.orders.get_order_report.return_value = OrderReport(
            report, {"exam": "OCT"}, (pdf,), (study,), "OD", "TEXT_AVAILABLE")
        self.orders.get_pacs_study.return_value = PacsStudy(study, (first,), "IMAGES_AVAILABLE")
        self.orders.download_pacs_image.side_effect = lambda ref: BinaryAsset(
            b"\xff\xd8\xffsynthetic" + ref.uid.encode() + b"\xff\xd9", "image/jpeg")
        self.orders.download_pdf.return_value = BinaryAsset(b"%PDF-1.2\n%%EOF", "application/pdf")
        ctx = self.patient("initial")
        row, = scan_orders(ctx, self.visits, self.eyes, history=False)
        initial, = collect_orders(ctx, [row], {EXAM})
        self.assertEqual(initial["report_status"], "ready")

        # A new checkpoint forces binary reuse to go through the main library.
        ctx = self.patient("update")
        shown = []
        def publish(current):
            shown.append((len(current["attachments"]), self.orders.download_pacs_image.call_count))
        ctx.on_attachment = publish
        self.orders.reset_mock()
        self.orders.get_pacs_study.return_value = PacsStudy(study, (first, second), "IMAGES_AVAILABLE")
        updated, duplicate = collect_orders(ctx, [row, dict(row, id="other")], {EXAM}, refresh_day=self.date)
        self.assertEqual(shown[:3], [(1, 0), (2, 1), (3, 1)])
        self.assertEqual(updated["attachments"], duplicate["attachments"])
        self.assertEqual([item["kind"] for item in updated["attachments"]], ["image", "image", "pdf"])
        self.orders.get_order_detail.assert_called_once_with(detail)
        self.orders.get_order_report.assert_called_once_with(report)
        self.orders.get_pacs_study.assert_called_once_with(study)
        self.orders.download_pacs_image.assert_called_once_with(second)
        self.orders.download_pdf.assert_not_called()
        self.orders.reset_mock()
        self.assertEqual(collect_orders(self.patient("final"), [row], {EXAM}), [updated])
        self.assertEqual(self.orders.mock_calls, [])
