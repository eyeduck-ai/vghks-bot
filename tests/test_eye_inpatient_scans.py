"""Synthetic admission, discharge and progress PDFs in a single upload index."""
from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from async_helpers import wait_workspace_task
from test_eye_export import SECOND
from test_eye_scans import EYE_SCAN, ScanSDK
from test_review_history import MRN
from vghks_sdk.core.errors import RequestError
from vghks_sdk.models import BinaryAsset, PdfAttachmentRef, ScannedRecord

from tools.browser_bot_fixture import synthetic_pdf
from vghks_bot.bot import BotApplication
from vghks_bot.eye_import import build_offline_database
from vghks_bot.eye_patient import INPATIENT_SCANS, OPTIONS
from vghks_bot.eye_scans import _category, restore
from vghks_bot.scanned_records import scan_id
from vghks_bot.settings import Settings

DOCUMENTS = {
    "inpatient_scans": "住院-記錄-入院紀錄",
    "discharge_scans": "出院摘要",
    "progress_scans": "住院-紀錄-病程記錄",
    "surgery": "住院-紀錄-手術紀錄",
    "nursing": "住院病歷-護理紀錄",
    "consent": "病程紀錄同意書",
    "outpatient": "門診-記錄-病程紀錄",
}
REFS = {key: PdfAttachmentRef(MRN, f"//HFS01_1A0/EMRU/{MRN}/{key}.pdf") for key in DOCUMENTS}


class InpatientScanSDK(ScanSDK):
    calls = []

    def upload_history(self, mrn):
        index = super().upload_history(mrn)
        if mrn != MRN:
            return index
        rows = tuple(ScannedRecord("RECORD", REFS[key], category_label=label,
                                   section_label="病歷類別", record_date=date(2025, 1, 2))
                     for key, label in DOCUMENTS.items())
        return replace(index, scanned_records=(*index.scanned_records, *rows))

    def download_pdf(self, reference):
        for key, ref in REFS.items():
            if ref == reference:
                self.calls.append((self.card, "inpatient-pdf", scan_id(ref)))
                return BinaryAsset(synthetic_pdf("SYNTHETIC ONLY - " + key), "application/pdf")
        return super().download_pdf(reference)


def only(*keys):
    return {key: key in keys for key in OPTIONS}


class InpatientScanTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = BotApplication(Settings(), self.folder / "source", InpatientScanSDK)
        self.addCleanup(app.close)
        key = app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = app.workspace(key)
        self.sdk = self.work.gateway.connection

    def batch(self, *keys, mrn=MRN):
        review = self.work.review
        resolved = review.start({"kind": "resolve", "identifiers": mrn})
        wait_workspace_task(self.work, resolved["task_id"])
        group = review.save_set({"mrns": mrn})
        cohort = review.cohort({"set_id": group["id"], "module": "eyeExport"})["id"]
        self.sdk.calls.clear()
        task = review.start({"kind": "eye_export", "cohort_id": cohort, **only(*keys)})["task_id"]
        result = wait_workspace_task(self.work, task)
        self.params = {"cohort_id": cohort, "task_id": task}
        return result

    def offline(self, *subset):
        before = self.sdk.calls.copy()
        args = dict(self.params, categories=only(*subset)) if subset else self.params
        folder = self.folder / "offline"
        with self.work.eye_export.download(args) as (path, _, _), ZipFile(path) as archive:
            patient = json.loads(archive.read("patients/0001/patient.json"))
            build_offline_database(path, folder, Settings())
        self.assertEqual(before, self.sdk.calls)
        app = BotApplication(Settings(), folder, lambda *_: self.fail("離線檢閱不可使用 SDK"))
        self.addCleanup(app.close)
        key = app.registry.preference("last_account")
        app.offline(key)
        work = app.workspace(key)
        task, = work.review.db.task_summaries()
        self.review = {"mrn": patient["mrn"], "review_task_id": task["id"]}
        self.cataract = {"mrn": patient["mrn"],
                         "cohort_id": work.review.tool_state()["modules"]["cataract"]["cohort_id"]}
        return work, patient

    def test_selected_documents_only_share_index_without_visit_requests(self):
        keys = ("inpatient_scans", "progress_scans")
        with patch.object(self.sdk.records, "get_visit_cases", side_effect=AssertionError("unexpected visits")):
            task = self.batch(*keys)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(sum(kind == "scan-history" for _, kind, *_ in self.sdk.calls), 1)
        self.assertEqual({call[2] for call in self.sdk.calls if call[1].endswith("-pdf")},
                         {scan_id(REFS[k]) for k in keys})
        work, patient = self.offline()
        self.assertEqual(patient["visits"], [])
        self.assertEqual(patient["counts"], dict.fromkeys(keys, 1))
        self.assertIs(patient["scan_coverage"]["native_text"], False)
        history = work.review.history
        data = history.read({**self.review, "resource": "scans"})["data"]
        self.assertFalse(data["history_loaded"])
        self.assertTrue(data["packaged_complete"])
        self.assertEqual(data["scans"], [])
        self.assertEqual({row["scan_type"] for row in data["records"]}, set(keys))
        for row in data["records"]:
            asset = history.read(dict(self.review, resource="scan_asset", reference=row["id"]))["data"]
            self.assertEqual(asset["mime"], "application/pdf")
        self.assertFalse(history.read({**self.cataract, "resource": "scans"})["data"]["index_loaded"])

    def test_mixed_archive_review_and_cataract_have_distinct_scopes(self):
        self.batch("scans", *INPATIENT_SCANS)
        work, patient = self.offline()
        self.assertEqual(len(patient["scans"]), 4)
        self.assertEqual(patient["counts"]["scan_files"], 1)
        self.assertEqual(patient["counts"]["scans"], 1)
        history = work.review.history
        self.assertEqual(len(history.read(dict(self.review, resource="scans"))["data"]["records"]), 4)
        eye, = history.read(dict(self.cataract, resource="scans"))["data"]["records"]
        self.assertEqual(eye["id"], scan_id(EYE_SCAN))
        other = scan_id(REFS["discharge_scans"])
        with self.assertRaises(ValueError):
            history.read(dict(self.cataract, resource="scan_asset", reference=other))
        with self.assertRaises(ValueError), history.archive(dict(self.cataract, resource="scans", ids=[other])):
            self.fail("白內障原檔 ZIP 不應包含出院病歷")
        with history.archive(dict(self.review, resource="scans", ids=[other])) as (_, _, count, missing):
            self.assertEqual((count, missing), (1, 0))
        scope = self.cataract["cohort_id"], MRN, "scans"
        biometry = work.analysis.biometry
        values = {"action": "start", "mode": "all"}
        catalog = biometry._catalog(scope, values)
        document, = biometry._selection("scans", catalog, values)
        self.assertEqual(document["id"], eye["id"])
        with self.assertRaises(ValueError):
            biometry._selection("scans", catalog, {"mode": "selected", "documents": [{"id": other}]})

    def test_narrowed_archive_revalidates_category_patient_and_selection_before_read(self):
        self.batch("scans", *INPATIENT_SCANS)
        work, patient = self.offline("discharge_scans")
        row, = patient["scans"]
        self.assertEqual(row["scan_type"], "discharge_scans")
        self.assertEqual(patient["counts"], {"discharge_scans": 1})
        patient.pop("scan_coverage")
        for change in ({"scan_type": "scans"}, {"scan_type": "progress_scans"}, {"mrn": SECOND},
                       {"source_mrn": SECOND}, {"category_label": "住院病歷-手術紀錄"}, {"cases": ["0" * 24]},
                       {"category_label": ""}, {"section_label": "病歷類別(E化表單)"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                restore(work, {**patient, "scans": [{**row, **change}]}, lambda _: self.fail("錯誤分類不可讀檔"),
                        options=only("scans", *INPATIENT_SCANS))
        for options in (None, only("inpatient_scans")):
            with self.assertRaises(ValueError):
                restore(work, patient, lambda _: self.fail("未選取分類不可讀檔"), options=options)

    def test_no_uploaded_documents_preserves_checked_scope(self):
        self.batch("progress_scans", mrn=SECOND)
        work, patient = self.offline()
        self.assertTrue(patient["scans_checked_at"])
        self.assertEqual(patient["scans"], [])
        data = work.review.history.read({**self.review, "resource": "scans"})["data"]
        self.assertTrue(data["index_loaded"])
        self.assertFalse(data["history_loaded"])
        self.assertIn("原生", data["scope_note"])
        scope, = data["scan_scope"]
        self.assertEqual((scope["key"], scope["count"]), ("progress_scans", 0))

    def test_index_failure_marks_every_selected_part_and_never_downloads(self):
        failure = RequestError("synthetic", status_code=400, category="HTTP", retry_safe=False)
        with patch.object(self.sdk.records, "get_upload_history", side_effect=failure):
            task = self.batch("scans", *INPATIENT_SCANS)
        item = self.work.review.db.item(task["id"], MRN)
        self.assertEqual(item["status"], "partial")
        self.assertEqual({issue["part"] for issue in item["issues"]}, {"scans", *INPATIENT_SCANS})
        self.assertFalse(any(row[1].endswith("-pdf") for row in self.sdk.calls))

    def test_missing_discharge_pdf_does_not_mark_eye_subset_incomplete(self):
        def download(reference):
            if reference == REFS["discharge_scans"]:
                raise ValueError("synthetic missing document")
            return self.sdk.download_pdf(reference)

        with patch.object(self.sdk.orders, "download_pdf", side_effect=download):
            self.batch("scans", "discharge_scans")
        work, patient = self.offline()
        self.assertEqual(patient["counts"]["discharge_scans"], 0)
        self.assertEqual(patient["counts"]["scan_files"], 1)
        self.assertEqual({issue["part"] for issue in patient["issues"]}, {"discharge_scans"})
        review = work.review.history.read(dict(self.review, resource="scans"))["data"]
        self.assertFalse(review["packaged_complete"])
        self.assertIsNone(review["other_history"][0]["asset"])
        cataract = work.review.history.read(dict(self.cataract, resource="scans"))["data"]
        self.assertTrue(cataract["packaged_complete"])
        self.assertTrue(cataract["scans"][0]["asset"])

    def test_explicit_types_only_and_ambiguous_documents_are_skipped(self):
        def kind(label):
            return _category(self.work.scans, {"category_label": label, "section_label": "病歷類別"})

        for label in ("入院記錄", "住院病歷", "住院-記錄-入院紀錄單"):
            self.assertEqual(kind(label), "inpatient_scans")
        for label in ("住院-記錄-出院病歷", "出院病歷摘要", "出院摘要"):
            self.assertEqual(kind(label), "discharge_scans")
        for label in ("病程記錄", "病程紀錄", "住院病歷-病程紀錄單"):
            self.assertEqual(kind(label), "progress_scans")
        for label in ("住院", "住院-紀錄", "住院病歷-護理紀錄", "病程紀錄同意書", "門診-記錄-病程紀錄"):
            self.assertIsNone(kind(label))
        index = self.sdk.upload_history(MRN)
        conflict = ScannedRecord("RECORD", REFS["inpatient_scans"], category_label="病程紀錄")
        duplicate = replace(index, scanned_records=(*index.scanned_records, conflict))
        with patch.object(self.sdk.records, "get_upload_history", return_value=duplicate):
            task = self.batch("inpatient_scans")
        item = self.work.review.db.item(task["id"], MRN)
        self.assertEqual(item["issues"], [{"part": "inpatient_scans", "code": "UNVERIFIED"}])
        self.assertFalse(any(row[1].endswith("-pdf") for row in self.sdk.calls))
