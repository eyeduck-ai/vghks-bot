"""History browsing keeps patient identity, cached data and auth recovery bounded."""
from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from async_helpers import drain_workspace, wait_event
from async_helpers import wait_workspace_task as wait_task
from vghks_sdk import AuthenticationError, ParseError, RequestError, VisitCase
from vghks_sdk.models import (
    BinaryAsset,
    ClinicalOrder,
    NumericHistoryReport,
    NumericReport,
    NumericTable,
    OrderDetail,
    OrderDetailRef,
    OrderReport,
    OrderReportRef,
    PacsImageRef,
    PacsStudy,
    PacsStudyRef,
    PdfAttachmentRef,
    ScannedRecord,
    UploadHistory,
)
from vghks_sdk.models.documents import HtmlDocument

from vghks_bot.analysis_fetch import clean
from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.report_cache import result_complete
from vghks_bot.scanned_records import scan_id
from vghks_bot.scanner import Cancelled
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings, timestamp, today

MRN = "TEST001"
ALIAS = "ALIAS001"
PDF = PdfAttachmentRef(ALIAS, r"\\HFS01_1A0\EMRU\ALIAS001\report.pdf")
SCAN_OPG = PdfAttachmentRef(MRN, r"\\HFS01_1A0\OPG\TEST001\opg.pdf")
SCAN_LINKED = PdfAttachmentRef(MRN, r"\\HFS01_1A0\EMRU\TEST001\linked.pdf")
SCAN_PENDING = PdfAttachmentRef(MRN, r"\\HFS01_1A0\EMRU\TEST001\pending.pdf")
SCAN_OTHER = PdfAttachmentRef(MRN, r"\\HFS01_1A0\EMRU\TEST001\other.pdf")
EYE_CATEGORY = "門診-記錄-眼科紀錄-空白紀錄單"
OTHER_CATEGORY = "門診-記錄-內科紀錄"
CONSENT_CATEGORY = "同意書-手術/麻醉-術前標示(OPH)"
DETAIL = OrderDetailRef(ALIAS, "LEGACY", "O", "1")
REPORT = OrderReportRef(ALIAS, "LEGACY", "O", "1")
STUDY = PacsStudyRef(ALIAS, "REQUEST1")
IMAGE = PacsImageRef(ALIAS, "REQUEST1", "SERIES1", "STUDY1", "IMAGE1")


class HistorySDK(BotSyntheticSDK):
    calls = []
    logins = 0
    expire_once = False
    expire_pdf_once = False
    reject_new_sessions = False
    fail_scan_case = ""
    fail_scan_history = False
    mismatched_scan_history = False
    fail_visits = False
    cataract_order_name = ""

    def __init__(self, settings):
        super().__init__(settings)
        type(self).logins += 1
        self.auth = SimpleNamespace(check=lambda **_: SimpleNamespace(ok=not type(self).reject_new_sessions))
        self.orders = SimpleNamespace(
            get_order_history=self.order_history,
            get_case_orders=self.case_orders,
            get_order_detail=self.order_detail,
            get_order_report=self.order_report,
            get_pacs_study=self.pacs_study,
            download_pdf=self.download_pdf,
            download_pacs_image=self.download_image,
        )
        self.records.get_upload_history = self.upload_history
        self.records.get_case_scanned_records = self.case_scans

    def soap(self, case):
        value = super().soap(case)
        return replace(value, scanned_pdf_refs=(SCAN_LINKED,)) if case.case_no == "ONE" else value

    def upload_history(self, mrn):
        self.calls.append((self.card, "scan-history", mrn))
        if type(self).fail_scan_history:
            type(self).fail_scan_history = False
            raise ValueError("synthetic scan index failure")
        if type(self).mismatched_scan_history:
            return UploadHistory(mrn, HtmlDocument((), "", ""), (),
                (ScannedRecord("RECORD", PDF, category_label=EYE_CATEGORY),))
        return UploadHistory(mrn, HtmlDocument((), "", ""), (),
            (ScannedRecord("OPG", SCAN_OPG, category_label=CONSENT_CATEGORY,
                           record_date=date(2026, 2, 1), section_label="病歷類別"),
             ScannedRecord("RECORD", SCAN_LINKED, category_label=EYE_CATEGORY,
                           record_date=date(2025, 1, 15), section_label="病歷類別"),
             ScannedRecord("RECORD", SCAN_OTHER, category_label=OTHER_CATEGORY,
                           record_date=date(2024, 1, 1), section_label="病歷類別"),
             ScannedRecord("RECORD", SCAN_PENDING),
             ScannedRecord("RECORD", SCAN_LINKED, category_label=EYE_CATEGORY,
                           record_date=date(2025, 1, 15), section_label="病歷類別")))

    def case_scans(self, case):
        self.calls.append((self.card, "scan-case", case.case_no))
        if case.case_no == type(self).fail_scan_case:
            type(self).fail_scan_case = ""
            raise ValueError("synthetic scan case failure")
        refs = (PDF,) if case.case_no == "LEGACY" else (SCAN_LINKED,) if case.case_no == "ONE" else ()
        return tuple(ScannedRecord(None, ref) for ref in refs)

    def visits(self, mrn):
        if type(self).fail_visits:
            type(self).fail_visits = False
            raise ValueError("synthetic visit index failure")
        cases = super().visits(mrn)
        if mrn == MRN:
            cases += [
                VisitCase(ALIAS, today() - timedelta(days=5000), "O", "LEGACY", "70", "眼科", lookup_mrn=mrn),
                VisitCase(mrn, today() - timedelta(days=5), "A", "ADMIT", "20", "內科"),
                VisitCase(mrn, today() - timedelta(days=4), "E", "ER", "30", "急診"),
            ]
        return cases

    def history(self, mrn, options):
        if type(self).expire_once:
            type(self).expire_once = False
            raise AuthenticationError("expired synthetic session", code="AUTH_EXPIRED", retry_safe=True)
        return super().history(mrn, options)

    def order_history(self, mrn, options, *, verified_cases=()):
        self.calls.append((self.card, "orders-history", mrn, options.category))
        if mrn != MRN:
            return []
        return [ClinicalOrder(ALIAS, "LEGACY", "O", type(self).cataract_order_name or "跨科影像", "2024-01-01", "2024-01-02",
                              detail_ref=DETAIL, report_ref=REPORT, pacs_ref=STUDY, pdf_refs=(PDF,))]

    def case_orders(self, case):
        self.calls.append((self.card, "case-orders", case.case_no))
        if case.case_no == "LEGACY" and type(self).cataract_order_name:
            return [ClinicalOrder(ALIAS, "LEGACY", "O", type(self).cataract_order_name, "2024-01-01", "2024-01-02",
                                  detail_ref=DETAIL, report_ref=REPORT, pacs_ref=STUDY, pdf_refs=(PDF,))]
        return [ClinicalOrder(case.mrn, case.case_no, "O", "舊門診檢驗", "2012-01-01")]

    def order_detail(self, reference):
        self.calls.append((self.card, "order-detail", reference.case_no))
        return OrderDetail(reference, {"項目": "影像檢閱"}, (REPORT,), (STUDY,), (PDF,))

    def order_report(self, reference):
        self.calls.append((self.card, "order-report", reference.case_no))
        return OrderReport(reference, {"結果": "正常"}, (PDF,), (STUDY,), "合成文字報告")

    def pacs_study(self, reference):
        self.calls.append((self.card, "pacs-study", reference.request_no))
        return PacsStudy(reference, (IMAGE,))

    def download_pdf(self, reference):
        if type(self).expire_pdf_once:
            type(self).expire_pdf_once = False
            raise AuthenticationError("expired before attachment", code="AUTH_EXPIRED", retry_safe=True)
        self.calls.append((self.card, "pdf", reference.mrn))
        return BinaryAsset(b"%PDF-1.4\n%synthetic\n", "application/pdf")

    def download_image(self, reference):
        self.calls.append((self.card, "image", reference.mrn))
        return BinaryAsset(b"\x89PNG\r\n\x1a\nsynthetic", "image/png")


class ReviewHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        HistorySDK.calls = []
        HistorySDK.logins = 0
        HistorySDK.expire_once = False
        HistorySDK.expire_pdf_once = False
        HistorySDK.reject_new_sessions = False
        HistorySDK.fail_scan_case = ""
        HistorySDK.fail_scan_history = False
        HistorySDK.mismatched_scan_history = False
        HistorySDK.fail_visits = False
        HistorySDK.cataract_order_name = ""
        self.app = BotApplication(Settings(), Path(self.temp.name), HistorySDK)
        self.key = self.app.login({"username": "TEST", "password": "memory-only", "remember": False})["account"]["id"]
        self.work = self.app.workspace(self.key)
        resolved = self.run_task(kind="resolve", identifiers=MRN)
        self.assertEqual(resolved["status"], "completed")
        group = self.work.review.save_set({"mrns": MRN})
        self.review = self.run_task(kind="review", set_id=group["id"])
        self.history = self.work.review.history
        self.assertEqual(self.review["status"], "completed")

    def tearDown(self):
        self.app.close()
        self.temp.cleanup()

    def run_task(self, **values):
        return wait_task(self.work, self.work.review.start(values)["task_id"])

    def request(self, resource, reference=""):
        return {"review_task_id": self.review["id"], "mrn": MRN,
                "resource": resource, "reference": reference}

    def test_order_archive_contains_original_files_and_enforces_list_and_patient_scope(self):
        self.assertEqual(self.fetch("orders")["status"], "completed")
        row = next(row for row in self.history.read(self.request("orders"))["data"] if row["name"] == "跨科影像")
        self.assertEqual(self.fetch("order_report", row["id"])["status"], "completed")
        store = self.work.analysis.store
        request = dict(self.request("orders"), ids=[row["id"]])
        with self.history.archive(request) as (path, name, files, missing):
            self.assertTrue(name.endswith(".zip"))
            self.assertEqual((files, missing), (2, 0))
            with ZipFile(path) as output:
                members = {Path(member).suffix: output.read(member) for member in output.namelist()}
                self.assertEqual(members, {".pdf": b"%PDF-1.4\n%synthetic\n",
                                          ".png": b"\x89PNG\r\n\x1a\nsynthetic"})
        self.assertFalse(path.exists(), "temporary ZIP must be removed after delivery")

        self.assertEqual(self.fetch("visits")["status"], "completed")
        current = next(row for row in self.history.read(self.request("visits"))["data"] if row["case_no"] == "ONE")
        self.assertEqual(self.fetch("case_orders", current["id"])["status"], "completed")
        case_request = self.request("case_orders", current["id"])
        case_order, = self.history.read(case_request)["data"]
        with self.assertRaisesRegex(ValueError, "不在目前清單"), self.history.archive(dict(case_request, ids=[row["id"]])):
            pass

        original = BinaryAsset(b"%PDF-1.4\n%archive-fixture\n", "application/pdf")
        asset = store.save_asset(MRN, "case-test", original, self.work.username)
        foreign = store.save_asset("OTHER", "case-test", BinaryAsset(b"%PDF-1.4\n%different\n", "application/pdf"),
                                   self.work.username)
        store.save_step(MRN, "history-order:" + case_order["id"], "order_report", {
            "assets": [asset, foreign], "status": "ready"
        }, self.work.username)
        case_request["ids"] = [case_order["id"]]
        with self.history.archive(case_request) as (path, _, files, missing), ZipFile(path) as output:
            self.assertEqual((files, missing), (1, 1))
            pdf, notice = output.namelist()
            self.assertEqual(output.read(pdf), original.content)
            self.assertIn("部分附件尚未取得", output.read(notice).decode("utf-8-sig"))
        with (patch("vghks_bot.review_history.ARCHIVE_SIZE_LIMIT", 1), self.assertRaisesRegex(ValueError, "512 MiB"),
              self.history.archive(case_request)):
            pass

    def test_scan_archive_supports_visit_filter_partial_and_offline_readonly(self):
        self.assertEqual(self.fetch("visits")["status"], "completed")
        self.assertEqual(self.fetch("scans")["status"], "completed")
        current = next(row for row in self.history.read(self.request("visits"))["data"] if row["case_no"] == "ONE")
        self.assertEqual(self.fetch("scan_asset", scan_id(SCAN_LINKED))["status"], "completed")
        current_request = dict(self.request("case_scans", current["id"]), ids=[scan_id(SCAN_LINKED)])
        history_request = dict(self.request("scans"), ids=[scan_id(SCAN_LINKED), scan_id(SCAN_OPG)])
        self.app.logout(self.key)
        self.app.offline(self.key)
        calls = list(HistorySDK.calls)
        self.app.read_only = True
        with self.history.archive(current_request) as (path, _, files, missing), ZipFile(path) as output:
            self.assertEqual((files, missing), (1, 0))
            self.assertEqual(output.read(output.namelist()[0]), b"%PDF-1.4\n%synthetic\n")
        with self.history.archive(history_request) as (path, _, files, missing), ZipFile(path) as output:
            self.assertEqual((files, missing), (1, 1))
            self.assertIn(CONSENT_CATEGORY, output.read("缺漏清單.txt").decode("utf-8-sig"))
        with self.assertRaisesRegex(ValueError, "不在目前清單"), self.history.archive(dict(current_request, ids=[scan_id(SCAN_OPG)])):
            pass
        with self.assertRaisesRegex(ValueError, "沒有已取得"), self.history.archive(dict(history_request, ids=[scan_id(SCAN_OPG)])):
            pass
        self.assertEqual(HistorySDK.calls, calls, "archive generation must not refetch data")

    def test_cataract_auto_data_uses_latest_eye_soap_and_lazy_order_assets(self):
        cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                  "name": "術前分析", "mrns": MRN})
        HistorySDK.cataract_order_name = "DBR, free charge"
        HistorySDK.calls.clear()
        run_id = self.work.analysis.start({"cohort_id": cohort["id"],
                                           "modules": ["cataract"]})["run_ids"][0]
        drain_workspace(self.work, label="analysis queue finished")
        run = self.work.analysis.store.document("analysis_runs", run_id)
        self.assertEqual(run["status"], "completed", run["issues"])
        self.assertFalse(any(call[1] in {"order-detail", "order-report", "pdf", "image"}
                             for call in HistorySDK.calls))
        status = self.work.analysis.cataract_status({"cohort_id": cohort["id"]})
        self.assertFalse(status["ready"])
        result = self.work.analysis.results({"cohort_id": cohort["id"], "mrn": MRN,
                                             "module": "cataract"})
        self.assertEqual(result["latest_soap"]["record"]["case_no"], "ONE")
        self.assertEqual(len(result["orders"]), 1)
        order = result["orders"][0]
        self.assertFalse(order["report_loaded"])
        self.assertFalse(order["report_complete"])
        self.assertNotIn("texts", order)
        self.assertNotIn("assets", order)
        HistorySDK.calls.clear()
        refreshed = self.work.analysis.start({"cohort_id": cohort["id"],
                                               "modules": ["cataract"], "refresh": True})["run_ids"][0]
        drain_workspace(self.work, label="analysis queue finished")
        self.assertEqual(self.work.analysis.store.document("analysis_runs", refreshed)["status"], "completed")
        soap_cases = [call[3] for call in HistorySDK.calls if call[1] == "soap"]
        # Retry the empty note from today, then use the verified old note.
        self.assertEqual(soap_cases, ["EMPTY"])
        refreshed_result = self.work.analysis.results({"cohort_id": cohort["id"], "mrn": MRN,
                                                        "module": "cataract"})
        self.assertEqual(refreshed_result["latest_soap"]["record"]["case_no"], "ONE")
        self.assertFalse(any(call[1] in {"order-detail", "order-report", "pdf", "image"}
                             for call in HistorySDK.calls))
        HistorySDK.calls.clear()
        selected_run = self.work.analysis.start({"cohort_id": cohort["id"],
                                                 "modules": ["cataract"], "mrn": MRN})["run_ids"][0]
        drain_workspace(self.work, label="analysis queue finished")
        self.assertEqual(self.work.analysis.store.document("analysis_runs", selected_run)["status"], "completed")
        self.assertTrue(any(call[1] == "pdf" for call in HistorySDK.calls))
        self.assertTrue(any(call[1] == "image" for call in HistorySDK.calls))
        status = self.work.analysis.cataract_status({"cohort_id": cohort["id"]})
        self.assertTrue(status["ready"])
        self.assertTrue(status["members"][0]["attempted"])
        updated_order = self.work.analysis.results({"cohort_id": cohort["id"], "mrn": MRN,
                                                    "module": "cataract"})["orders"][0]
        self.assertTrue(updated_order["report_complete"])
        self.assertEqual(updated_order["asset_count"], 2)
        self.assertEqual(len(updated_order["attachments"]), 2)
        self.assertTrue(all(asset["available"] for asset in updated_order["attachments"]))
        self.assertEqual({asset["mime"] for asset in updated_order["attachments"]}, {"application/pdf", "image/png"})
        HistorySDK.calls.clear()
        cached_run = self.work.analysis.start({"cohort_id": cohort["id"],
                                               "modules": ["cataract"], "mrn": MRN})["run_ids"][0]
        drain_workspace(self.work, label="analysis queue finished")
        self.assertEqual(self.work.analysis.store.document("analysis_runs", cached_run)["status"], "completed")
        self.assertFalse(any(call[1] in {"soap", "orders-history", "order-detail", "order-report", "pdf", "image"}
                             for call in HistorySDK.calls), HistorySDK.calls)
        request = {"cohort_id": cohort["id"], "mrn": MRN,
                   "resource": "order_report", "reference": order["id"]}
        self.assertIsNotNone(self.history.read(request)["data"])
        with self.assertRaises(ValueError):
            self.history.read({**request, "reference": "invalid"})
        self.assertEqual(self.run_task(kind="history", **request)["status"], "completed")
        saved = self.history.read(request)["data"]
        self.assertTrue(saved["assets"])
        self.work.analysis.store.save_step(MRN, "history-order:" + order["id"], "order_report",
                                           {**saved, "assets": [{"digest": "f" * 64,
                                                                   "mime": "application/pdf", "size": 10}]},
                                           "TEST")
        self.assertTrue(self.work.analysis.cataract_status({"cohort_id": cohort["id"]})["ready"])
        saved = self.history.read(request)["data"]
        self.assertEqual(len(saved["assets"]), 2)
        self.app.logout(self.key)
        before = list(HistorySDK.calls)
        self.assertEqual(self.history.read(request)["data"]["assets"], saved["assets"])
        self.assertEqual(HistorySDK.calls, before)

    def test_cataract_loads_numeric_and_soap_before_order_requests(self):
        cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                  "name": "抓取順序", "mrns": MRN})
        HistorySDK.cataract_order_name = "DBR, free charge"
        HistorySDK.calls.clear()
        run_id = self.work.analysis.start({"cohort_id": cohort["id"], "modules": ["cataract"],
                                           "mrn": MRN, "refresh": True})["run_ids"][0]
        drain_workspace(self.work, label="analysis queue finished")
        run = self.work.analysis.store.document("analysis_runs", run_id)
        self.assertEqual(run["status"], "completed", run["issues"])
        stages = [call[1] for call in HistorySDK.calls]
        self.assertIn("numeric-history", stages)
        self.assertIn("soap", stages)
        self.assertIn("orders-history", stages)
        self.assertEqual(stages.count("orders-history"), 1)
        self.assertIn("order-detail", stages)
        order_start = stages.index("orders-history")
        self.assertLess(stages.index("numeric-history"), stages.index("soap"))
        self.assertLess(stages.index("soap"), order_start)
        self.assertTrue(all(index < order_start for index, stage in enumerate(stages)
                            if stage in {"numeric-history", "numeric"}))
        self.assertLess(order_start, stages.index("order-detail"))

    def test_cataract_checks_only_latest_eye_visit_when_history_has_no_usable_eye_values(self):
        cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                  "name": "數值缺漏", "mrns": MRN})
        covered = (today() - timedelta(days=2)).isoformat()
        records = self.work.gateway.connection.records
        original = records.get_numeric_history
        history_value = "—"

        def unrelated_or_covered(mrn, filters):
            return replace(original(mrn, filters), tables=(
                NumericTable("Other lab", ("日期", "數值"), ((today().isoformat(), "7"),)),
                NumericTable("Va", ("日期", "OD"), ((covered, history_value),)),
            ))

        def aggregated_report(case):
            return NumericReport(case, (NumericTable("Va", ("日期", "OD"),
                ((covered, "0.7"), (today().isoformat(), "0.5"))),))

        values = {"cohort_id": cohort["id"], "modules": ["cataract"], "mrn": MRN}
        with (patch.object(records, "get_numeric_history", side_effect=unrelated_or_covered),
              patch.object(records, "get_numeric_report", side_effect=aggregated_report) as single):
            run_id = self.work.analysis.start(values)["run_ids"][0]
            drain_workspace(self.work, label="analysis queue finished")
            self.assertEqual([call.args[0].case_no for call in single.call_args_list], ["EMPTY"])
            initial = self.work.analysis.results({"cohort_id": cohort["id"], "mrn": MRN, "module": "cataract"})
            self.assertEqual({row["date"] for row in initial["numeric"] if row["source"].startswith("numeric-case:")},
                             {covered, today().isoformat()})
            repeated = self.work.analysis.start(values)["run_ids"][0]
            drain_workspace(self.work, label="repeat analysis queue finished")
            history_value = "0.7"
            refreshed = self.work.analysis.start({**values, "refresh": True})["run_ids"][0]
            drain_workspace(self.work, label="refresh usable bulk history")
            self.assertEqual(single.call_count, 1)
        for key in (run_id, repeated, refreshed):
            self.assertEqual(self.work.analysis.store.document("analysis_runs", key)["status"], "completed")

    def test_cataract_reuses_review_soap_without_fetching_it_again(self):
        cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                  "name": "共用 SOAP", "mrns": MRN})
        review_record = next(record for patient in self.work.review.results({"id": self.review["id"]})["patients"]
                             for record in patient["records"] if record["case_no"] == "ONE")
        HistorySDK.calls.clear()
        run_id = self.work.analysis.start({"cohort_id": cohort["id"], "modules": ["cataract"],
                                           "mrn": MRN})["run_ids"][0]
        drain_workspace(self.work, label="analysis queue finished")
        self.assertEqual(self.work.analysis.store.document("analysis_runs", run_id)["status"], "completed")
        # The review stored the readable encounter. A newer empty encounter may
        # still need one check before the collector falls back to that record.
        self.assertFalse(any(call[1] == "soap" and call[3] == "ONE" for call in HistorySDK.calls))
        result = self.work.analysis.results({"cohort_id": cohort["id"], "mrn": MRN,
                                             "module": "cataract"})
        self.assertEqual(result["latest_soap"]["record"]["id"], review_record["id"])
        self.assertEqual(result["latest_soap"]["record"]["soap_structure"],
                         review_record["soap_structure"])

    def test_cataract_selected_patient_does_not_fetch_other_cohort_members(self):
        cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                  "name": "兩位病人", "mrns": MRN + "\nTEST002"})
        HistorySDK.cataract_order_name = "DBR, free charge"
        HistorySDK.calls.clear()
        with self.assertRaises(ValueError):
            self.work.analysis.start({"cohort_id": cohort["id"], "modules": ["cataract"],
                                      "mrn": "NOT-IN-COHORT"})
        with self.assertRaises(ValueError):
            self.work.analysis.start({"cohort_id": cohort["id"], "modules": ["cataract"],
                                      "mrn": ""})
        with self.assertRaises(ValueError):
            self.work.analysis.start({"cohort_id": cohort["id"], "modules": ["retina"], "mrn": MRN})
        run_id = self.work.analysis.start({"cohort_id": cohort["id"], "modules": ["cataract"],
                                           "mrn": MRN})["run_ids"][0]
        drain_workspace(self.work, label="analysis queue finished")
        run = self.work.analysis.store.document("analysis_runs", run_id)
        self.assertEqual([member["mrn"] for member in run["members"]], [MRN])
        self.assertFalse(any("TEST002" in call for call in HistorySDK.calls))
        members = {item["mrn"]: item for item in self.work.analysis.cataract_status(
            {"cohort_id": cohort["id"]})["members"]}
        self.assertTrue(members[MRN]["ready"], (members[MRN], run["issues"]))
        self.assertFalse(members["TEST002"]["ready"])
        self.assertFalse(members["TEST002"]["attempted"])
        self.work.analysis.store.save_step(MRN, "cataract-soap", "cataract_soap",
                                           {"status": "ready", "record_id": "deleted-record"}, "TEST")
        self.assertFalse(self.work.analysis.cataract_status({"cohort_id": cohort["id"]})["members"][0]["ready"])

    def fetch(self, resource, reference="", **options):
        return self.run_task(kind="history", **self.request(resource, reference), **options)

    def seed_non_image_report_branches(self):
        # Keep cold detail/report/PACS/PDF setup outside image barrier deadlines.
        # These use real identity-checked cache writes; both images stay cold.
        visits, _ = self.history._visits(MRN)
        for cls, method, reference in ((OrderDetailRef, "get_order_detail", DETAIL),
                (OrderReportRef, "get_order_report", REPORT), (PacsStudyRef, "get_pacs_study", STUDY),
                (PdfAttachmentRef, "download_pdf", PDF)):
            self.work.resources.branch(MRN, cls, method, clean(reference), verified_cases=visits,
                                       fast_attachment=method == "download_pdf")
        self.assertFalse(any(call[1] == "image" for call in HistorySDK.calls),
                         "fixture setup downloaded an image under test")

    def test_orders_backfill_older_visits_into_the_same_list_without_fetching_reports(self):
        HistorySDK.calls.clear()
        self.assertEqual(self.fetch("orders")["status"], "completed")
        saved = self.history.read(self.request("orders"))
        self.assertTrue(saved["complete"])
        self.assertEqual({row["name"] for row in saved["data"]}, {"跨科影像", "舊門診檢驗"})
        self.assertEqual([call[2] for call in HistorySDK.calls if call[1] == "case-orders"], ["LEGACY"])
        self.assertFalse(any(call[1] in {"soap", "order-detail", "order-report", "pdf", "image"}
                             for call in HistorySDK.calls))
        calls = list(HistorySDK.calls)
        self.assertEqual(self.fetch("orders")["status"], "completed")
        self.assertEqual(HistorySDK.calls, calls)

    def test_cached_history_is_incomplete_until_older_visits_are_backfilled(self):
        for category in ("*", "OR"):
            self.work.analysis.store.save_step(MRN, "orders-history:" + category, "order_index", [], "TEST")
        self.assertFalse(self.history.read(self.request("orders"))["complete"])
        HistorySDK.calls.clear()
        with patch.object(self.work.gateway.connection.orders, "get_order_history",
                          side_effect=AssertionError("complete history index was fetched again")):
            self.assertEqual(self.fetch("orders")["status"], "completed")
        self.assertEqual([call[2] for call in HistorySDK.calls if call[1] == "case-orders"], ["LEGACY"])
        saved = self.history.read(self.request("orders"))
        self.assertTrue(saved["complete"])
        self.assertEqual([row["name"] for row in saved["data"]], ["舊門診檢驗"])

    def test_partial_older_visit_keeps_rows_and_retries_only_that_visit(self):
        from vghks_bot.sdk_orders import OrderIndex

        original = self.work.gateway.connection.orders.get_case_orders

        def partial(case):
            return OrderIndex(original(case), issues=[ParseError("synthetic", code="TEST_PARSE").info])

        with patch.object(self.work.gateway.connection.orders, "get_case_orders", side_effect=partial):
            self.assertEqual(self.fetch("orders")["status"], "partial")
        saved = self.history.read(self.request("orders"))
        self.assertFalse(saved["complete"])
        self.assertEqual({row["name"] for row in saved["data"]}, {"跨科影像", "舊門診檢驗"})
        self.assertEqual(saved["issues"][0]["code"], "TEST_PARSE")
        HistorySDK.calls.clear()
        self.assertEqual(self.fetch("orders")["status"], "completed")
        self.assertEqual([call[1] for call in HistorySDK.calls], ["case-orders"])
        self.assertTrue(self.history.read(self.request("orders"))["complete"])

    def test_older_visit_rejects_an_order_from_a_different_encounter(self):
        wrong = ClinicalOrder(ALIAS, "OTHER", "O", "錯誤就診", "2012-01-01")
        with patch.object(self.work.gateway.connection.orders, "get_case_orders", return_value=[wrong]):
            self.assertEqual(self.fetch("orders")["status"], "partial")
        saved = self.history.read(self.request("orders"))
        self.assertFalse(saved["complete"])
        self.assertEqual([row["name"] for row in saved["data"]], ["跨科影像"])
        self.assertEqual(saved["issues"][0]["code"], "ORDER_REF_CASE_MISMATCH")

    def test_real_order_parser_keeps_verified_alias_and_partial_rows_then_retries_only_partial_category(self):
        from test_sdk_orders import order_page

        from vghks_bot.sdk_orders import parse_order_index

        current = order_page(photo=False).replace("caseNo=EYE1", "caseNo=ONE")
        legacy = order_page(photo=False, other_mrn=ALIAS).replace("caseNo=EYE1", "caseNo=LEGACY")
        foreign = order_page(photo=False, other_mrn="OTHER001")
        invalid = order_page(photo=False).replace("var mydate = '2026-09-01'", "var mydate = getUnknownDate()")
        calls, broken = [], True

        def query(mrn, options, *, verified_cases=()):
            calls.append(options.category)
            self.assertTrue(any(case.mrn == ALIAS and case.patient_mrn == MRN for case in verified_cases))
            if options.category == "OR":
                return []
            return parse_order_index(current + legacy + (foreign + invalid if broken else ""),
                                     mrn=mrn, verified_cases=verified_cases, allow_partial=True)

        with patch.object(self.work.gateway.connection.orders, "get_order_history", side_effect=query):
            task = self.fetch("orders")
            self.assertEqual(task["status"], "partial", task)
            saved = self.history.read(self.request("orders"))
            self.assertEqual(len(saved["data"]), 3)
            self.assertEqual(len(saved["issues"]), 2)
            self.assertFalse(saved["complete"])
            self.assertEqual({order["mrn"] for order in self.work.analysis.store.step(MRN, "orders-history:*")["payload"]}, {MRN, ALIAS})
            broken = False
            self.assertEqual(self.fetch("orders")["status"], "completed")
        self.assertEqual(calls, ["*", "OR", "*"])
        self.assertTrue(self.history.read(self.request("orders"))["complete"])
        self.assertEqual(self.history.read(self.request("orders"))["issues"], [])
        with self.assertRaises(ValueError):
            self.history.read(self.request("order_report", "unverified"))

    def test_failed_category_keeps_successful_data_and_force_refresh_retains_previous_rows(self):
        original = self.work.gateway.connection.orders.get_order_history
        calls = []

        def query(mrn, options, **kwargs):
            calls.append(options.category)
            if options.category == "OR":
                raise ParseError("synthetic changed format", code="PRQ_ORDER_HISTORY_STRUCTURE_MISSING")
            return original(mrn, options, **kwargs)

        with patch.object(self.work.gateway.connection.orders, "get_order_history", side_effect=query):
            self.assertEqual(self.fetch("orders")["status"], "partial")
        before = self.history.read(self.request("orders"))
        self.assertEqual(len(before["data"]), 2)
        self.assertFalse(before["complete"])
        with patch.object(self.work.gateway.connection.orders, "get_order_history", side_effect=ParseError("synthetic", code="TEST_PARSE")):
            self.assertEqual(self.fetch("orders", force=True)["status"], "partial")
        self.assertEqual(self.history.read(self.request("orders"))["data"], before["data"])
        self.assertEqual(calls, ["*", "OR"])
        self.assertEqual(self.fetch("orders")["status"], "completed")
        self.assertTrue(self.history.read(self.request("orders"))["complete"])

    def test_first_order_category_can_be_read_while_second_is_waiting(self):
        original = self.work.gateway.connection.orders.get_order_history
        waiting, release = threading.Event(), threading.Event()

        def query(mrn, options, **kwargs):
            if options.category == "OR":
                waiting.set()
                wait_event(release, label="second order category explicitly released", timeout=60)
            return original(mrn, options, **kwargs)

        with patch.object(self.work.gateway.connection.orders, "get_order_history", side_effect=query):
            task = self.work.review.start({"kind": "history", **self.request("orders")})
            try:
                wait_event(waiting, label="second order category entered",
                           state=lambda: {"operations": [call[1] for call in HistorySDK.calls]})
                saved = self.history.read(self.request("orders"))
                self.assertEqual(len(saved["data"]), 1)
                self.assertFalse(saved["complete"])
            finally:
                release.set()
            self.assertEqual(wait_task(self.work, task["task_id"])["status"], "completed")

    def test_visits_and_soap_preserve_current_review_and_cache_offline(self):
        original = self.work.review.results({"id": self.review["id"]})["patients"]
        self.assertIsNotNone(self.history.read(self.request("visits"))["data"])
        before_index = sum(call[1] == "index" for call in HistorySDK.calls)
        self.assertEqual(self.fetch("visits")["status"], "completed")
        self.assertEqual(sum(call[1] == "index" for call in HistorySDK.calls), before_index)
        visits = self.history.read(self.request("visits"))["data"]
        self.assertEqual({row["case_type"] for row in visits}, {"O", "A", "E"})
        legacy = next(row for row in visits if row["case_no"] == "LEGACY")
        self.assertTrue(legacy["soap_available"])
        self.assertFalse(next(row for row in visits if row["case_no"] == "ADMIT")["soap_available"])
        with self.assertRaises(ValueError):
            self.history.read(self.request("visit_soap", "unverified"))
        with self.assertRaises(ValueError):
            self.fetch("visit_soap", next(row["id"] for row in visits if row["case_no"] == "ER"))
        self.assertEqual(self.fetch("visit_soap", legacy["id"])["status"], "completed")
        saved = self.history.read(self.request("visit_soap", legacy["id"]))["data"]
        self.assertEqual(saved["source_mrn"], ALIAS)
        self.assertEqual(saved["mrn"], MRN)
        self.assertEqual(original, self.work.review.results({"id": self.review["id"]})["patients"])
        self.app.logout(self.key)
        before = list(HistorySDK.calls)
        self.assertEqual(self.history.read(self.request("visit_soap", legacy["id"]))["data"]["soap"], saved["soap"])
        self.assertEqual(before, HistorySDK.calls)

    def test_numeric_orders_dedup_lazy_assets_and_account_scope(self):
        before = list(HistorySDK.calls)
        with patch.object(self.work, "sdk_factory", side_effect=AssertionError("local history read opened SDK")):
            self.work.review.read_profile({"mrn": MRN, "review_task_id": self.review["id"]})
            for resource in ("numeric", "orders"):
                empty = self.history.read(self.request(resource))
                self.assertIsNone(empty["data"])
                self.assertFalse(empty["complete"])
        self.assertEqual(HistorySDK.calls, before)
        self.assertEqual(self.fetch("numeric")["status"], "completed")
        self.assertEqual(HistorySDK.calls[len(before):], [("TEST", "numeric-history", MRN)])
        numeric = self.history.read(self.request("numeric"))["data"]
        self.assertEqual(numeric["tables"][0]["rows"][0][0], "2025-01-01")
        self.assertEqual(self.fetch("orders")["status"], "completed")
        orders = self.history.read(self.request("orders"))
        self.assertTrue(orders["complete"])
        self.assertEqual(len(orders["data"]), 2)
        self.assertEqual(orders["data"][0]["name"], "跨科影像")
        self.assertFalse(any(call[1] in {"order-detail", "pdf", "image"} for call in HistorySDK.calls))
        ref = orders["data"][0]["id"]
        with self.assertRaises(ValueError):
            self.history.read(self.request("order_report", "unverified"))
        self.assertEqual(self.fetch("order_report", ref)["status"], "completed")
        report = self.history.read(self.request("order_report", ref))["data"]
        self.assertEqual(report["texts"][0]["text"], "合成文字報告")
        self.assertEqual({asset["mime"] for asset in report["assets"]}, {"application/pdf", "image/png"})
        self.assertEqual(sum(call[1] == "pdf" for call in HistorySDK.calls), 1)
        self.assertEqual(sum(call[1] == "image" for call in HistorySDK.calls), 1)
        for asset in report["assets"]:
            self.assertTrue(self.work.analysis.store.asset(asset["digest"])[0].is_file())
        self.assertEqual(self.fetch("order_report", ref)["items"][0]["cached"], True)
        other_key = self.app.login({"username": "OTHER", "password": "other"})["account"]["id"]
        other = self.app.workspace(other_key)
        with self.assertRaises(ValueError):
            other.review.history.read(self.request("order_report", ref))

    def test_numeric_history_supplements_only_latest_eye_visit_and_retries_cached_gap(self):
        history = NumericHistoryReport(MRN, (NumericTable("一般檢驗", ("日期", "數值"),
                                                           (("2025-01-01", "2"),)),))
        store = self.work.analysis.store
        store.save_step(MRN, "numeric-history", "numeric", clean(history), self.work.username)
        records = self.work.gateway.connection.records
        older_day = (today() - timedelta(days=7)).isoformat()
        table = NumericTable("Va", ("日期", "OD"), ((older_day, "0.4"),))
        request = self.request("numeric")
        with patch.object(records, "get_numeric_history", side_effect=AssertionError("repeat bulk request")):
            self.assertFalse(self.history.read(request)["complete"])
            with patch.object(records, "get_numeric_report", side_effect=ValueError("synthetic numeric failure")) as fetch:
                self.assertEqual(self.fetch("numeric")["status"], "partial")
                self.assertEqual(fetch.call_count, 1)
            retained = self.history.read(request)
            self.assertFalse(retained["complete"])
            self.assertEqual(retained["data"]["tables"][0]["rows"], [["2025-01-01", "2"]])
            with patch.object(records, "get_numeric_report", side_effect=lambda case: NumericReport(case, (table,))) as fetch:
                self.assertEqual(self.fetch("numeric")["status"], "completed")
                self.assertEqual(self.fetch("numeric")["items"][0]["cached"], True)
                self.assertEqual(fetch.call_count, 1)
                self.assertEqual(fetch.call_args.args[0].case_no, "EMPTY")
        result = self.history.read(request)
        self.assertTrue(result["complete"])
        supplement, = result["data"]["case_reports"]
        self.assertEqual(supplement["section"], "眼科上午")
        self.assertEqual(supplement["tables"][0]["rows"], [[older_day, "0.4"]])

    def test_numeric_history_caches_empty_latest_case_after_one_bulk_and_one_index(self):
        store = self.work.analysis.store
        self.work.review.db.delete("visits", MRN)
        with self.work.store.library.connect() as db:
            db.execute("DELETE FROM analysis_steps WHERE mrn=? AND key='visits'", (MRN,))
        records = self.work.gateway.connection.records
        with (patch.object(records, "get_numeric_history", return_value=NumericHistoryReport(MRN, ())) as bulk,
              patch.object(records, "get_visit_cases", wraps=records.get_visit_cases) as visits,
              patch.object(records, "get_numeric_report", side_effect=lambda case: NumericReport(case, ())) as single):
            self.assertEqual(self.fetch("numeric")["status"], "completed")
            result = self.history.read(self.request("numeric"))
            self.assertTrue(result["complete"])
            self.assertEqual(result["data"]["case_reports"], [])
            self.assertEqual(self.fetch("numeric")["items"][0]["cached"], True)
            self.assertEqual((bulk.call_count, visits.call_count, single.call_count), (1, 1, 1))
            self.assertEqual(single.call_args.args[0].case_no, "EMPTY")
            self.assertIsNotNone(store.step(MRN, "visits"))

    def test_numeric_history_skips_single_report_when_verified_index_has_no_eye_visit(self):
        visits = clean([VisitCase(MRN, today(), "O", "OTHER", "20", "內科")])
        self.work.review.db.save("visits", {"id": MRN, "mrn": MRN, "cases": visits})
        self.work.analysis.store.save_step(MRN, "visits", "visits", visits, self.work.username)
        records = self.work.gateway.connection.records
        with (patch.object(records, "get_numeric_history", return_value=NumericHistoryReport(MRN, ())) as bulk,
              patch.object(records, "get_visit_cases", side_effect=AssertionError("repeat visit index")) as index,
              patch.object(records, "get_numeric_report", side_effect=AssertionError("unrelated single report")) as single):
            self.assertEqual(self.fetch("numeric")["status"], "completed")
            self.assertTrue(self.history.read(self.request("numeric"))["complete"])
            self.assertEqual(self.fetch("numeric")["items"][0]["cached"], True)
            self.assertEqual((bulk.call_count, index.call_count, single.call_count), (1, 0, 0))

    def test_numeric_history_shows_saved_verified_eye_encounter_reports_offline(self):
        self.fetch("numeric")
        visits = {row["case_no"]: row for row in self.history.read(self.request("visits"))["data"]}
        self.assertEqual(self.fetch("case_numeric", visits["OTHER"]["id"])["status"], "completed")
        reference = visits["ONE"]["id"]
        case = self.history.case(MRN, reference)
        # Earlier releases did not mirror review numeric reports into analysis_steps.
        self.work.review.db.save("numeric", {"id": reference, "record_id": reference, "mrn": MRN,
            "payload": clean(NumericReport(case, (NumericTable("Va", ("OD", "OS"), (("0.4", "HM"),)),)))})
        cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                 "name": "既存數值", "mrns": MRN})
        self.app.logout(self.key)
        data = self.history.read(self.request("numeric"))["data"]
        self.assertEqual(data["tables"][0]["rows"][0][0], "2025-01-01")
        supplement, = data["case_reports"]
        self.assertEqual(supplement["id"], visits["ONE"]["id"])
        self.assertEqual(supplement["date"], visits["ONE"]["date"])
        self.assertEqual(supplement["tables"][0]["rows"], [["0.4", "HM"]])
        result = self.work.analysis.results({"cohort_id": cohort["id"], "mrn": MRN, "module": "cataract"})
        self.assertIn(visits["ONE"]["date"], {row["date"] for row in result["numeric"]})

    def test_transient_report_read_retries_only_that_attachment_at_end_of_group(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        orders = self.work.gateway.connection.orders
        original, requests = orders.download_pacs_image, []
        other = replace(IMAGE, uid="2")

        def fetch(image):
            requests.append(image)
            if len(requests) == 1:
                raise RequestError("synthetic", status_code=408, category="HTTP", retry_safe=True)
            return original(image)

        with patch.object(orders, "download_pacs_image", side_effect=fetch), \
                patch.object(orders, "get_pacs_study", return_value=PacsStudy(STUDY, (IMAGE, other))):
            result = self.fetch("order_report", ref)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(requests, [IMAGE, other, IMAGE])
        self.assertTrue(self.history.read(self.request("order_report", ref))["complete"])

    def test_partial_report_retries_only_the_failed_image_branch(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        orders = self.work.gateway.connection.orders
        original = orders.download_pacs_image
        with patch.object(orders, "download_pacs_image", side_effect=ValueError("synthetic image failure")):
            failed = self.fetch("order_report", ref)
        self.assertEqual(failed["status"], "partial")
        self.assertFalse(self.history.read(self.request("order_report", ref))["complete"])
        HistorySDK.calls.clear()
        with patch.object(orders, "download_pacs_image", side_effect=original):
            retried = self.fetch("order_report", ref)
        self.assertEqual(retried["status"], "completed")
        # A failed SDK operation invalidates PRQ's patient context. Restoring
        # that identity guard is required; successful report branches stay local.
        self.assertEqual([call[1] for call in HistorySDK.calls], ["index", "image"])
        self.assertTrue(self.history.read(self.request("order_report", ref))["complete"])

    def test_partial_report_refresh_retains_previously_saved_text_by_reference(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        request = self.request("order_report", ref)
        orders = self.work.gateway.connection.orders
        detail, report = orders.get_order_detail, orders.get_order_report
        second = replace(REPORT, sequence_no="2")

        def detail_refs(reference):
            return replace(detail(reference), report_refs=(REPORT, second))

        def initial_report(reference):
            return replace(report(reference), report_text="synthetic branch " + reference.sequence_no)

        def refreshed_report(reference):
            if reference == second:
                raise ValueError("synthetic second report temporarily unavailable")
            return replace(initial_report(reference), report_text="synthetic refreshed branch 1")

        with patch.object(orders, "get_order_detail", side_effect=detail_refs):
            with patch.object(orders, "get_order_report", side_effect=initial_report):
                self.assertEqual(self.fetch("order_report", ref)["status"], "completed")
            original = self.history.read(request)["data"]["texts"]
            self.assertEqual([row["text"] for row in original], ["synthetic branch 1", "synthetic branch 2"])
            with patch.object(orders, "get_order_report", side_effect=refreshed_report):
                self.assertEqual(self.fetch("order_report", ref, force=True)["status"], "partial")
            updated = {row["ref_key"]: row for row in self.history.read(request)["data"]["texts"]}
            self.assertEqual(updated[original[0]["ref_key"]]["text"], "synthetic refreshed branch 1")
            self.assertEqual(updated[original[1]["ref_key"]], original[1])
            self.assertEqual(len(updated), 2)
        with patch.object(orders, "get_order_report", side_effect=initial_report):
            self.assertEqual(self.fetch("order_report", ref, force=True)["status"], "completed")
        self.assertEqual(self.history.read(request)["data"]["texts"], original[:1])

    def test_partial_report_refresh_retains_previously_saved_order_detail(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        request = self.request("order_report", ref)
        orders = self.work.gateway.connection.orders
        detail = orders.get_order_detail
        alternate = replace(DETAIL, result_type="SYNTHETIC")
        original = self.history.order(MRN, ref)[0]
        variants = [original, {**original, "detail_ref": clean(alternate)}]

        def initial(reference):
            return replace(detail(reference), fields={"synthetic": "second" if reference == alternate else "first"})

        def refresh(reference):
            if reference == alternate:
                raise ValueError("synthetic second detail temporarily unavailable")
            return replace(detail(reference), fields={"synthetic": "updated"})

        with patch.object(self.history, "order", return_value=variants):
            with patch.object(orders, "get_order_detail", side_effect=initial):
                self.assertEqual(self.fetch("order_report", ref)["status"], "completed")
            saved = self.history.read(request)["data"]["details"]
            self.assertEqual([row["fields"]["synthetic"] for row in saved], ["first", "second"])
            with patch.object(orders, "get_order_detail", side_effect=refresh):
                self.assertEqual(self.fetch("order_report", ref, force=True)["status"], "partial")
            updated = self.history.read(request)["data"]["details"]
            self.assertEqual([row["fields"]["synthetic"] for row in updated], ["updated", "second"])
            self.assertEqual(updated[1], saved[1])

    def test_report_publishes_each_saved_image_before_the_remaining_download(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        second = replace(IMAGE, uid="IMAGE2")
        reached, release = threading.Event(), threading.Event()
        orders = self.work.gateway.connection.orders
        original = orders.download_pacs_image

        def download(image):
            if image.uid == "IMAGE2":
                reached.set()
                wait_event(release, label="second report image explicitly released", timeout=60)
            return BinaryAsset(original(image).content + image.uid.encode(), "image/png")

        with patch.object(orders, "get_pacs_study", return_value=PacsStudy(STUDY, (IMAGE, second))), \
                patch.object(orders, "download_pacs_image", side_effect=download):
            self.seed_non_image_report_branches()
            key = self.work.review.start({"kind": "history", **self.request("order_report", ref)})["task_id"]
            try:
                wait_event(reached, label="second report image entered",
                           state=lambda: {"task_id": key, "operations": [call[1] for call in HistorySDK.calls]})
                partial = self.history.read(self.request("order_report", ref))
                task = self.work.review.task(key, summary=True)
                self.assertFalse(partial["complete"])
                self.assertTrue(partial["data"]["processing"])
                self.assertEqual(len(partial["data"]["assets"]), 2)
                manifest = partial["data"]["attachment_items"]
                self.assertEqual([item["status"] for item in manifest], ["ready", "ready", "downloading"])
                self.assertEqual(len({item["id"] for item in manifest}), 3)
                self.assertEqual(task["progress"]["total"], 3)
                self.assertEqual(task["progress"]["completed"], 2)
                self.assertEqual(task["progress"]["unit"], "份附件")
                self.assertGreater(task["revision"], 2)
                with self.work.store.library.connect() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM analysis_versions WHERE mrn=? AND key=?",
                        (MRN, "history-order:" + ref)).fetchone()[0], 0,
                        "intermediate gallery snapshots created historical report versions")
                before_revision = partial["data"]["data_revision"]
                identities = [item["id"] for item in manifest]
            finally:
                release.set()
            final_task = wait_task(self.work, key)
            self.assertEqual(final_task["status"], "completed")
            self.assertEqual(final_task["progress"]["unit"], "份附件")
            self.assertEqual(final_task["progress"]["done"], 3)
        completed = self.history.read(self.request("order_report", ref))
        self.assertTrue(completed["complete"])
        self.assertFalse(completed["data"]["processing"])
        self.assertEqual([item["id"] for item in completed["data"]["attachment_items"]], identities)
        self.assertGreater(completed["data"]["data_revision"], before_revision)
        self.assertEqual(len(completed["data"]["assets"]), 3)
        with self.work.store.library.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM analysis_versions WHERE mrn=? AND key=?",
                (MRN, "history-order:" + ref)).fetchone()[0], 1)
        operations = [call[1] for call in HistorySDK.calls]
        self.assertEqual(operations.count("pdf"), 1)
        self.assertEqual(operations.count("image"), 2)
        HistorySDK.calls.clear()
        self.assertTrue(self.fetch("order_report", ref)["items"][0]["cached"])
        self.assertEqual(HistorySDK.calls, [])

    def test_report_cancel_saves_current_image_and_never_downloads_the_next(self):
        self.assert_delayed_image_cancellation()

    def test_delayed_image_cancellation_and_resume_remain_scoped_when_wall_clock_rolls_back(self):
        self.assert_delayed_image_cancellation(clock_fault=True)

    def assert_delayed_image_cancellation(self, *, clock_fault=False):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        second = replace(IMAGE, uid="IMAGE2")
        reached, release = threading.Event(), threading.Event()
        orders = self.work.gateway.connection.orders
        original, downloaded = orders.download_pacs_image, []
        frozen = timestamp()
        rolled_back = (datetime.fromisoformat(frozen) - timedelta(days=1)).isoformat(timespec="microseconds")
        response_clock = patch("vghks_bot.bot_gateway.timestamp", return_value=frozen) if clock_fault else nullcontext()

        def download(image):
            downloaded.append(image.uid)
            reached.set()
            wait_event(release, label="cancelled in-flight image explicitly released", timeout=60)
            return BinaryAsset(original(image).content + image.uid.encode(), "image/png")

        with patch.object(orders, "get_pacs_study", return_value=PacsStudy(STUDY, (IMAGE, second))), \
                patch.object(orders, "download_pacs_image", side_effect=download), response_clock as clock:
            self.seed_non_image_report_branches()
            key = self.work.review.start({"kind": "history", **self.request("order_report", ref)})["task_id"]
            try:
                wait_event(reached, label="first report image entered before cancellation",
                           state=lambda: {"task_id": key, "downloads": len(downloaded),
                                          "operations": [call[1] for call in HistorySDK.calls]})
                if clock_fault:
                    # The SDK read returns after the clock moves backward.
                    # All waiting still uses real monotonic deadlines.
                    clock.return_value = rolled_back
                self.work.review.stop(key)
                self.assertEqual(downloaded, [IMAGE.uid], "cancellation started another image before release")
            finally:
                release.set()
            self.assertEqual(wait_task(self.work, key)["status"], "paused")
        value = self.history.read(self.request("order_report", ref))
        self.assertEqual(downloaded, [IMAGE.uid])
        self.assertFalse(value["complete"])
        self.assertFalse(value["data"]["processing"])
        self.assertEqual(len(value["data"]["assets"]), 2)
        self.assertEqual([item["status"] for item in value["data"]["attachment_items"]], ["ready", "ready", "pending"])
        self.assertFalse(value["data"]["issues"], "cancellation was recorded as a failed clinical branch")
        for asset in value["data"]["assets"]:
            self.assertTrue(self.work.analysis.store.asset(asset["digest"])[0].is_file())
            with self.work.store.library.connect() as db:
                owners = {row[0] for row in db.execute(
                    "SELECT DISTINCT mrn FROM analysis_asset_refs WHERE digest=?", (asset["digest"],))}
            self.assertEqual(owners, {MRN}, "delayed attachment was saved under another patient or alias")
        HistorySDK.calls.clear()
        resume_clock = patch("vghks_bot.bot_gateway.timestamp", return_value=rolled_back) if clock_fault else nullcontext()
        with patch.object(orders, "get_pacs_study", return_value=PacsStudy(STUDY, (IMAGE, second))), resume_clock:
            self.assertEqual(self.fetch("order_report", ref)["status"], "completed")
        self.assertEqual([call[1] for call in HistorySDK.calls], ["image"])
        resumed = self.history.read(self.request("order_report", ref))
        self.assertTrue(resumed["complete"])
        self.assertEqual(len(resumed["data"]["assets"]), 3)
        self.assertTrue({asset["digest"] for asset in value["data"]["assets"]}.issubset(
            {asset["digest"] for asset in resumed["data"]["assets"]}), "resume discarded a verified in-flight file")

    def test_cancelled_branch_is_rethrown_instead_of_becoming_an_issue(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        orders = self.work.gateway.connection.orders
        with patch.object(orders, "download_pdf", side_effect=Cancelled()), \
                patch.object(orders, "download_pacs_image", wraps=orders.download_pacs_image) as image:
            self.assertEqual(self.fetch("order_report", ref)["status"], "paused")
        image.assert_not_called()
        saved = self.history.read(self.request("order_report", ref))["data"]
        self.assertFalse(saved["processing"])
        self.assertEqual(saved["issues"], [])

    def test_force_refresh_keeps_prior_files_until_replaced_and_after_failure(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        self.fetch("order_report", ref)
        previous = self.history.read(self.request("order_report", ref))["data"]
        reached, release = threading.Event(), threading.Event()
        orders = self.work.gateway.connection.orders

        def failed_pdf(reference):
            reached.set()
            wait_event(release, label="force-refresh PDF explicitly released", timeout=60)
            raise ValueError("synthetic new PDF failure")

        with patch.object(orders, "download_pdf", side_effect=failed_pdf):
            key = self.work.review.start({"kind": "history", **self.request("order_report", ref), "force": True})["task_id"]
            try:
                wait_event(reached, label="force-refresh PDF entered",
                           state=lambda: {"task_id": key, "operations": [call[1] for call in HistorySDK.calls]})
                refreshing = self.history.read(self.request("order_report", ref))
                self.assertFalse(refreshing["complete"])
                self.assertEqual({asset["digest"] for asset in refreshing["data"]["assets"]},
                                 {asset["digest"] for asset in previous["assets"]})
                self.assertTrue(refreshing["data"]["texts"])
                self.assertTrue(all(item.get("retained") for item in refreshing["data"]["attachment_items"]),
                                "pending force downloads did not identify their prior saved files")
            finally:
                release.set()
            self.assertEqual(wait_task(self.work, key)["status"], "partial")
        value = self.history.read(self.request("order_report", ref))["data"]
        self.assertFalse(value["processing"])
        self.assertEqual({asset["digest"] for asset in value["assets"]}, {asset["digest"] for asset in previous["assets"]})
        failed = next(item for item in value["attachment_items"] if item["status"] == "failed")
        self.assertTrue(failed["digest"], "failed update hid its prior successful file")
        self.assertTrue(failed.get("retained"), "failed force update did not mark its prior file as retained")
        ready = next(item for item in value["attachment_items"] if item["status"] == "ready")
        self.assertFalse(ready.get("retained"), "successful new download kept its retained marker")
        self.assertEqual([item["id"] for item in value["attachment_items"]],
                         [item["id"] for item in previous["attachment_items"]])
        with self.work.store.library.connect() as db:
            versions = [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM analysis_versions WHERE mrn=? AND key=?", (MRN, "history-order:" + ref))]
        self.assertEqual(len(versions), 2, "force refresh stored transient versions or lost the prior final version")
        self.assertTrue(any(version["status"] == "ready" and version["assets"] == previous["assets"] for version in versions))

    def test_late_partial_checkpoint_cannot_erase_a_newer_complete_report(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        self.fetch("order_report", ref)
        current = self.history.read(self.request("order_report", ref))["data"]
        old = copy.deepcopy(current)
        old.update(processing_run="older-task", processing=True, status="partial", assets=[], attachment_items=[])
        old["issues"] = [{"branch": "download_pdf", "code": "OLD_FAILURE", "message": "synthetic old failure"}]
        self.history._publish_order_report({"mrn": MRN, "reference": ref}, old)
        value = self.history.read(self.request("order_report", ref))
        self.assertTrue(value["complete"])
        self.assertEqual(value["data"]["assets"], current["assets"])
        self.assertEqual(value["data"]["processing_run"], current["processing_run"])
        self.assertGreater(value["data"]["data_revision"], current["data_revision"])

    def test_late_collector_cannot_restore_an_attachment_retired_by_a_newer_final_result(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        self.fetch("order_report", ref)
        old = self.history.read(self.request("order_report", ref))["data"]
        current = copy.deepcopy(old)
        current.update(processing_run="newer-completed-run", processing=False)
        current["assets"] = [asset for asset in current["assets"] if asset["kind"] == "image"]
        current["attachment_items"] = [item for item in current["attachment_items"] if item["kind"] == "image"]
        self.work.analysis.store.save_step(MRN, "history-order:" + ref, "order_report", current, self.work.username)
        old.update(status="partial", processing=False)
        old["issues"] = [{"branch": "get_order_report", "code": "OLD_FAILURE", "message": "synthetic late failure"}]
        self.history._publish_order_report({"mrn": MRN, "reference": ref}, old)
        value = self.history.read(self.request("order_report", ref))
        self.assertTrue(value["complete"])
        self.assertEqual(value["data"]["assets"], current["assets"])
        self.assertEqual(value["data"]["attachment_items"], current["attachment_items"])
        self.assertEqual(value["data"]["processing_run"], "newer-completed-run")

    def test_late_collector_can_only_supply_retained_files_in_the_current_processing_manifest(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        self.fetch("order_report", ref)
        old = self.history.read(self.request("order_report", ref))["data"]
        current = copy.deepcopy(old)
        current.update(processing_run="newer-processing-run", processing=True, status="partial")
        current["assets"] = [asset for asset in current["assets"] if asset["kind"] == "image"]
        for item in current["attachment_items"]:
            if item["kind"] == "pdf":
                item["status"] = "downloading"
                for field in ("digest", "mime", "size"):
                    item.pop(field, None)
        self.work.analysis.store.save_step(MRN, "history-order:" + ref, "order_report", current,
                                          self.work.username, version=False)
        old["assets"].append({**old["assets"][0], "ref_key": "obsolete-ref", "ordinal": 99})
        self.history._publish_order_report({"mrn": MRN, "reference": ref}, old)
        value = self.history.read(self.request("order_report", ref))
        self.assertFalse(value["complete"])
        self.assertTrue(value["data"]["processing"])
        self.assertEqual(value["data"]["processing_run"], "newer-processing-run")
        self.assertEqual(len(value["data"]["assets"]), 2)
        self.assertFalse(any(item["ref_key"] == "obsolete-ref" for item in value["data"]["attachment_items"]))
        pdf = next(item for item in value["data"]["attachment_items"] if item["kind"] == "pdf")
        self.assertEqual(pdf["status"], "downloading")
        self.assertTrue(pdf["retained"])
        self.assertTrue(pdf["digest"])

    def test_processing_manifest_is_incomplete_but_legacy_complete_cache_remains_valid(self):
        store = self.work.analysis.store
        legacy = {"status": "ready", "assets": [], "texts": [], "report_cache_revision": 1}
        self.assertTrue(result_complete(legacy, store))
        self.assertFalse(result_complete({**legacy, "processing": True}, store))
        self.assertFalse(result_complete({**legacy, "attachment_items": [{"status": "pending"}]}, store))
        self.assertFalse(result_complete({**legacy, "attachment_items": [{"status": "failed"}]}, store))

    def test_legacy_metadata_report_retries_incomplete_text_and_reuses_attachments(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        orders = self.work.gateway.connection.orders
        original = orders.get_order_report
        partial = replace(original(REPORT), report_text="", report_data_status="METADATA_ONLY",
                          text_extraction_notes=("REPORT_SCRIPT_UNSUPPORTED",))
        with patch.object(orders, "get_order_report", return_value=partial):
            self.assertEqual(self.fetch("order_report", ref)["status"], "partial")
        key = "history-order:" + ref
        legacy = self.work.analysis.store.step(MRN, key)["payload"]
        legacy.pop("report_cache_revision")
        legacy.update(status="ready", issues=[])
        for text in legacy["texts"]:
            text.pop("text_extraction_notes", None)
        self.work.analysis.store.save_step(MRN, key, "order_report", legacy, self.work.username)
        self.assertFalse(self.history.read(self.request("order_report", ref))["complete"])
        HistorySDK.calls.clear()
        self.assertEqual(self.fetch("order_report", ref)["status"], "completed")
        self.assertEqual([call[1] for call in HistorySDK.calls], ["order-report"])
        self.assertEqual(self.history.read(self.request("order_report", ref))["data"]["texts"][0]["text"], "合成文字報告")

    def test_union_image_ref_survives_storage_and_cached_reopening(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        image_url = ("http://192.168.20.137:800/xwado/PushWADO?requestType=WADO&"
                     "contentType=image%2Fjpeg&rows=512&objectUID=1.2.3")
        image = PacsImageRef(ALIAS, "REQUEST1", img_url=image_url)
        orders = self.work.gateway.connection.orders
        with patch.object(orders, "get_pacs_study", return_value=PacsStudy(STUDY, (image,))), \
                patch.object(orders, "download_pacs_image", wraps=orders.download_pacs_image) as download:
            self.assertEqual(self.fetch("order_report", ref)["status"], "completed")
            download.assert_called_once_with(image)
        saved = self.work.analysis.store.step(MRN, "history-asset:get_pacs_study:" + digest(clean(STUDY)))
        self.assertEqual(saved["payload"]["images"][0]["img_url"], image_url)
        HistorySDK.calls.clear()
        self.assertTrue(self.fetch("order_report", ref)["items"][0]["cached"])
        self.assertEqual(HistorySDK.calls, [])

    def test_missing_saved_attachment_is_redownloaded_without_other_branches(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        self.fetch("order_report", ref)
        report = self.history.read(self.request("order_report", ref))["data"]
        asset = next(asset for asset in report["assets"] if asset["mime"] == "image/png")
        self.work.analysis.store.asset(asset["digest"])[0].unlink()
        self.assertFalse(self.history.read(self.request("order_report", ref))["complete"])
        HistorySDK.calls.clear()
        self.assertEqual(self.fetch("order_report", ref)["status"], "completed")
        self.assertEqual([call[1] for call in HistorySDK.calls], ["image"])

    def test_cataract_union_image_is_saved_read_back_and_downloaded_once(self):
        cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                 "name": "聯醫合成影像", "mrns": MRN})
        HistorySDK.cataract_order_name = "DBR, free charge"
        run_id = self.work.analysis.start({"cohort_id": cohort["id"], "modules": ["cataract"]})["run_ids"][0]
        drain_workspace(self.work, label="analysis queue finished")
        self.assertEqual(self.work.analysis.store.document("analysis_runs", run_id)["status"], "completed")
        order = self.work.analysis.results({"cohort_id": cohort["id"], "mrn": MRN, "module": "cataract"})["orders"][0]
        request = {"cohort_id": cohort["id"], "mrn": MRN, "resource": "order_report", "reference": order["id"]}
        image_url = "http://192.168.20.137:800/xwado/PushWADO?requestType=WADO&contentType=image%2Fjpeg&rows=512&objectUID=1.2.3"
        image = PacsImageRef(ALIAS, "REQUEST1", img_url=image_url)
        orders = self.work.gateway.connection.orders
        with patch.object(orders, "get_pacs_study", return_value=PacsStudy(STUDY, (image,))), \
                patch.object(orders, "download_pacs_image", wraps=orders.download_pacs_image) as download:
            self.assertEqual(self.run_task(kind="history", **request)["status"], "completed")
            download.assert_called_once_with(image)
        report = self.history.read(request)
        self.assertTrue(report["complete"])
        self.assertEqual({asset["mime"] for asset in report["data"]["assets"]}, {"application/pdf", "image/png"})
        HistorySDK.calls.clear()
        self.assertTrue(self.run_task(kind="history", **request)["items"][0]["cached"])
        self.assertEqual(HistorySDK.calls, [])

    def test_current_review_case_opens_numeric_and_orders_from_verified_index(self):
        current = self.work.review.results({"id": self.review["id"]})["patients"][0]["records"][0]
        reference = current["id"]
        self.assertEqual(self.fetch("case_numeric", reference)["status"], "completed")
        numeric = self.history.read(self.request("case_numeric", reference))
        self.assertTrue(numeric["data"]["tables"])
        self.assertEqual(self.fetch("case_orders", reference)["status"], "completed")
        orders = self.history.read(self.request("case_orders", reference))
        self.assertEqual(orders["data"][0]["name"], "舊門診檢驗")
        self.assertIn(("TEST", "case-orders", current["case_no"]), HistorySDK.calls)
        self.app.logout(self.key)
        before = list(HistorySDK.calls)
        self.assertEqual(self.history.read(self.request("case_numeric", reference))["data"], numeric["data"])
        self.assertEqual(self.history.read(self.request("case_orders", reference))["data"], orders["data"])
        self.assertEqual(HistorySDK.calls, before)

    def test_missing_order_branch_is_completed_without_reloading_existing_index(self):
        self.work.analysis.store.save_step(MRN, "orders-history:*", "order_index",
                                           [], self.work.username)
        partial = self.history.read(self.request("orders"))
        self.assertEqual(partial["data"], [])
        self.assertFalse(partial["complete"])
        self.assertEqual(self.fetch("orders")["status"], "completed")
        self.assertEqual([call[3] for call in HistorySDK.calls if call[1] == "orders-history"], ["OR"])
        self.assertTrue(self.history.read(self.request("orders"))["complete"])

    def test_expired_session_recovers_once_with_only_memory_password(self):
        self.assertEqual(self.app.registry.password(self.key), "")
        HistorySDK.expire_once = True
        before = HistorySDK.logins
        task = self.fetch("numeric")
        self.assertEqual(task["status"], "completed")
        self.assertEqual(HistorySDK.logins, before + 1)
        self.assertTrue(self.work.gateway.online)
        events = self.work.diagnostics.query({"task_id": task["id"]})["sdk_events"]
        self.assertTrue(any(row["method"] == "reconnect" and row["status"] == "ok" for row in events))
        self.assertNotIn("memory-only", str(events))

    def test_expired_pdf_read_reconnects_and_finishes_the_selected_report(self):
        self.fetch("orders")
        ref = self.history.read(self.request("orders"))["data"][0]["id"]
        HistorySDK.expire_pdf_once = True
        before = HistorySDK.logins
        self.assertEqual(self.fetch("order_report", ref)["status"], "completed")
        self.assertEqual(HistorySDK.logins, before + 1)
        self.assertEqual(len(self.history.read(self.request("order_report", ref))["data"]["assets"]), 2)

    def test_failed_recovery_pauses_and_manual_login_resumes_same_task(self):
        HistorySDK.expire_once = True
        HistorySDK.reject_new_sessions = True
        task = self.fetch("numeric")
        self.assertEqual(task["status"], "paused")
        self.assertTrue(task["error_code"].startswith("AUTH_"))
        self.assertFalse(self.work.gateway.online)
        self.assertIsNone(self.history.read(self.request("numeric"))["data"])
        HistorySDK.reject_new_sessions = False
        self.app.login({"id": self.key, "password": "updated-memory-only", "remember": False})
        resumed = self.run_task(resume=task["id"])
        self.assertEqual(resumed["id"], task["id"])
        self.assertEqual(resumed["status"], "completed")
        self.assertIsNotNone(self.history.read(self.request("numeric"))["data"])

    def test_unknown_readiness_pauses_without_login_replay_and_non_read_is_not_replayed(self):
        first = self.work.gateway.connection
        with patch.object(first.auth, "check", return_value=SimpleNamespace(ok=False)):
            with self.assertRaises(AuthenticationError):
                self.work.gateway.invoke("auth", "check", only=("prq",))
        self.assertEqual(HistorySDK.logins, 1)
        self.app.login({"id": self.key, "password": "memory-only", "remember": False})
        before = HistorySDK.logins
        self.work.gateway.connection.reviews.submit_case = lambda: (_ for _ in ()).throw(
            AuthenticationError("expired", code="AUTH_EXPIRED"))
        try:
            with self.assertRaises(AuthenticationError):
                self.work.gateway.invoke("reviews", "submit_case")
        finally:
            del self.work.gateway.connection.reviews.submit_case
        self.assertEqual(HistorySDK.logins, before)

    def test_scans_reuse_soap_classify_history_and_download_lazily(self):
        current = next(record for record in self.work.review.results({"id": self.review["id"]})["patients"][0]["records"]
                       if record["case_no"] == "ONE")
        case = self.history.read(self.request("case_scans", current["id"]))
        self.assertTrue(case["complete"])
        self.assertEqual(case["data"]["scans"][0]["id"], scan_id(SCAN_LINKED))
        self.assertFalse(any(call[1] == "scan-case" for call in HistorySDK.calls))
        self.assertEqual(self.fetch("scans")["status"], "completed")
        data = self.history.read(self.request("scans"))["data"]
        self.assertEqual(len(data["scans"]), 1)
        self.assertEqual(len(data["unclassified"]), 1)
        self.assertEqual(len(data["other_history"]), 2)
        self.assertEqual(len(data["records"]), 4)
        self.assertEqual(len(data["categories"]), 3)
        self.assertNotIn(scan_id(SCAN_OPG), {row["id"] for row in data["scans"]})
        self.assertIn(scan_id(SCAN_LINKED), {row["id"] for row in data["scans"]})
        self.assertEqual(data["scans"][0]["category_label"], EYE_CATEGORY)
        self.assertEqual(data["scans"][0]["date"], "2025-01-15")
        self.assertEqual(data["checked_case_count"], 2)
        self.assertTrue(data["complete"])
        self.assertFalse(data["links_complete"])
        self.assertTrue(self.history.read(self.request("scans"))["complete"])
        self.assertFalse(any(call[1] == "pdf" for call in HistorySDK.calls))
        with self.assertRaises(ValueError):
            self.history.read(self.request("scan_asset", "f" * 64))
        self.assertEqual(self.fetch("scan_asset", scan_id(SCAN_OPG))["status"], "completed")
        asset = self.history.read(self.request("scan_asset", scan_id(SCAN_OPG)))["data"]
        self.assertEqual(asset["mime"], "application/pdf")
        self.assertEqual(sum(call[1] == "pdf" for call in HistorySDK.calls), 1)
        self.app.logout(self.key)
        before = list(HistorySDK.calls)
        self.assertEqual(self.history.read(self.request("scan_asset", scan_id(SCAN_OPG)))["data"], asset)
        self.assertEqual(before, HistorySDK.calls)

    def test_scans_backfill_partial_resumes_and_old_mrn_stays_verified(self):
        self.fetch("scans")
        HistorySDK.fail_scan_case = "LEGACY"
        task = self.fetch("scans", backfill=True)
        self.assertEqual(task["status"], "partial")
        self.assertLess(self.history.read(self.request("scans"))["data"]["checked_case_count"],
                        self.history.read(self.request("scans"))["data"]["eye_case_count"])
        resumed = self.run_task(resume=task["id"])
        self.assertEqual(resumed["status"], "completed")
        data = self.history.read(self.request("scans"))["data"]
        self.assertTrue(data["complete"])
        self.assertTrue(data["links_complete"])
        self.assertEqual(len(data["unclassified"]), 1)
        self.assertIn(scan_id(PDF), {row["id"] for row in data["scans"]})
        self.assertEqual(self.fetch("scan_asset", scan_id(PDF))["status"], "completed")
        self.assertIn(("TEST", "pdf", ALIAS), HistorySDK.calls)

    def test_old_scan_cache_is_visible_then_upgraded_to_full_category_index(self):
        legacy = clean([ScannedRecord("OPG", SCAN_OPG), ScannedRecord("RECORD", SCAN_LINKED)])
        self.work.analysis.store.save_step(MRN, "scans-history", "scan_index", legacy, self.work.username)
        before = self.history.read(self.request("scans"))
        self.assertFalse(before["complete"])
        self.assertTrue(before["data"]["index_loaded"])
        self.assertEqual(len(before["data"]["records"]), 2)
        self.assertEqual(before["data"]["categories"], [])
        self.assertEqual(self.fetch("scans")["status"], "completed")
        upgraded = self.history.read(self.request("scans"))
        self.assertTrue(upgraded["complete"])
        self.assertEqual(len(upgraded["data"]["records"]), 4)
        self.assertEqual(len([call for call in HistorySDK.calls if call[1] == "scan-history"]), 1)
        self.assertEqual(self.fetch("scans")["status"], "completed")
        self.assertEqual(len([call for call in HistorySDK.calls if call[1] == "scan-history"]), 1)

    def test_failed_scan_refresh_retains_cache_and_rejects_other_patient_ref(self):
        self.assertEqual(self.fetch("scans")["status"], "completed")
        saved = self.history.read(self.request("scans"))["data"]
        HistorySDK.fail_scan_history = True
        self.assertEqual(self.fetch("scans", force=True)["status"], "partial")
        self.assertEqual(self.history.read(self.request("scans"))["data"], saved)
        HistorySDK.mismatched_scan_history = True
        self.assertEqual(self.fetch("scans", force=True)["status"], "partial")
        self.assertEqual(self.history.read(self.request("scans"))["data"], saved)

    def test_scan_category_and_table_section_override_pdf_subtype(self):
        records = clean([
            ScannedRecord(None, SCAN_OPG, category_label=EYE_CATEGORY,
                          section_label="病歷類別", record_date=date(2026, 3, 1)),
            ScannedRecord("RECORD", SCAN_OTHER, category_label=EYE_CATEGORY,
                          section_label="病歷類別(E化表單)", record_date=date(2026, 2, 1)),
            ScannedRecord("RECORD", SCAN_OTHER, category_label=OTHER_CATEGORY,
                          section_label="病歷類別", record_date=date(2026, 2, 1)),
        ])
        self.work.analysis.store.save_step(MRN, "scans-history", "scan_index",
                                           {"schema": 2, "records": records}, self.work.username)
        data = self.history.read(self.request("scans"))["data"]
        self.assertEqual(len(data["records"]), 4)
        self.assertEqual(len(data["categories"]), 3)
        self.assertEqual({row["id"] for row in data["scans"]}, {scan_id(SCAN_OPG), scan_id(SCAN_LINKED)})
        self.assertEqual(len(data["other_history"]), 2)
        self.assertEqual(next(row for row in data["scans"] if row["id"] == scan_id(SCAN_OPG))["record_type"], "")

    def test_corrupt_scan_cache_does_not_block_refresh_or_verified_case_asset(self):
        broken = {"schema": 2, "records": [{"record_type": "RECORD", "pdf_ref": clean(PDF)}]}
        self.work.analysis.store.save_step(MRN, "scans-history", "scan_index", broken, self.work.username)
        before = self.history.read(self.request("scans"))
        self.assertFalse(before["complete"])
        self.assertTrue(before["data"]["cache_error"])
        self.assertNotIn(scan_id(PDF), {row["id"] for row in before["data"]["records"]})
        self.assertEqual(self.fetch("scan_asset", scan_id(SCAN_LINKED))["status"], "completed")
        self.assertEqual(self.fetch("scans")["status"], "completed")
        self.assertTrue(self.history.read(self.request("scans"))["complete"])

    def test_corrupt_visit_links_do_not_hide_full_history(self):
        self.assertEqual(self.fetch("scans")["status"], "completed")
        wrong = VisitCase("OTHER", today(), "O", "WRONG", "70", "眼科")
        self.work.review.db.save("visits", {"id": MRN, "cases": clean([wrong])})
        data = self.history.read(self.request("scans"))["data"]
        self.assertTrue(data["history_loaded"])
        self.assertTrue(data["link_error"])
        self.assertEqual(len(data["records"]), 4)
        self.assertEqual(len(data["scans"]), 1)
        HistorySDK.fail_visits = True
        task = self.fetch("scans", backfill=True)
        self.assertEqual(task["status"], "partial")
        self.assertTrue(self.history.read(self.request("scans"))["data"]["link_error"])
        self.assertEqual(self.run_task(resume=task["id"])["status"], "completed")
        self.assertTrue(self.history.read(self.request("scans"))["data"]["links_complete"])

    def test_corrupt_case_scan_refs_are_replaced_during_explicit_backfill(self):
        self.assertEqual(self.fetch("scans")["status"], "completed")
        case = next(case for case in self.work.scans._eye_cases(MRN) if case.case_no == "ONE")
        key = "scans-case:" + digest(case.identity)
        self.work.analysis.store.save_step(MRN, key, "scan_index",
                                           clean([ScannedRecord(None, PDF)]), self.work.username)
        self.assertTrue(self.history.read(self.request("scans"))["data"]["link_error"])
        self.assertEqual(self.fetch("scans", backfill=True)["status"], "completed")
        self.assertIn(("TEST", "scan-case", "ONE"), HistorySDK.calls)
        self.assertTrue(self.history.read(self.request("scans"))["data"]["links_complete"])

    def test_scan_legacy_soap_cache_and_cataract_cohort_scope(self):
        current = next(record for record in self.work.review.results({"id": self.review["id"]})["patients"][0]["records"]
                       if record["case_no"] == "ONE")
        record = self.work.store.library.get_record(current["id"])
        record["soap_structure"].pop("scanned_pdf_refs")
        self.work.store.library.save_record(record, self.work.username, "synthetic-old-cache")
        self.assertFalse(self.history.read(self.request("case_scans", current["id"]))["complete"])
        self.assertEqual(self.fetch("case_scans", current["id"])["status"], "completed")
        self.assertIn(("TEST", "scan-case", "ONE"), HistorySDK.calls)
        cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                 "name": "白內障合成", "mrns": MRN})
        scoped = {"cohort_id": cohort["id"], "mrn": MRN, "resource": "scans"}
        self.assertIsNotNone(self.history.read(scoped)["data"])
        self.assertEqual(self.run_task(kind="history", **scoped)["status"], "completed")
        with self.assertRaises(ValueError):
            self.history.read({**scoped, "mrn": "OTHER"})
        with self.assertRaises(ValueError):
            self.history.read({**scoped, "resource": "orders"})
        wrong = self.work.analysis.store.document("analysis_cohorts", cohort["id"])
        wrong["members"][0]["account_id"] = "f" * 32
        self.work.analysis.store.save_document("analysis_cohorts", wrong)
        with self.assertRaises(ValueError):
            self.history.read(scoped)


if __name__ == "__main__":
    unittest.main()
