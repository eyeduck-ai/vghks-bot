"""All eye scan tests use synthetic identifiers and generated PDF text layers."""
from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from async_helpers import wait_until, wait_workspace_task
from test_eye_export import EyeSDK
from test_review_history import (
    EYE_CATEGORY,
    MRN,
    OTHER_CATEGORY,
    SCAN_LINKED,
    SCAN_OTHER,
    SCAN_PENDING,
    HistorySDK,
)
from vghks_sdk import AuthorizationError
from vghks_sdk.models import BinaryAsset, PdfAttachmentRef, ScannedRecord, UploadHistory
from vghks_sdk.models.documents import HtmlDocument

from vghks_bot.bot import BotApplication
from vghks_bot.encoding import _report_attachment_scope
from vghks_bot.eye_import import build_offline_database
from vghks_bot.eye_patient import OPTIONS
from vghks_bot.eye_scans import restore
from vghks_bot.scanned_records import scan_id
from vghks_bot.selftest_biometry import synthetic_biometry_pdf
from vghks_bot.settings import Settings

EYE_SCAN = PdfAttachmentRef(MRN, f"//HFS01_1A0/EMRU/{MRN}/biometry.pdf")
ONLY_SCANS = {**dict.fromkeys(OPTIONS, False), "scans": True}


class ScanSDK(EyeSDK):
    calls = []

    def soap(self, case):
        note = HistorySDK.soap(self, case)
        return note if case.patient_mrn == MRN else replace(note, scanned_pdf_refs=())

    def upload_history(self, mrn):
        self.calls.append((self.card, "scan-history", mrn))
        eye = ScannedRecord("RECORD", EYE_SCAN, category_label=EYE_CATEGORY,
                            section_label="病歷類別", record_date=date(2025, 1, 1))
        rows = (eye, eye, ScannedRecord(None, SCAN_LINKED), ScannedRecord(None, SCAN_PENDING),
                ScannedRecord("RECORD", SCAN_OTHER, category_label=OTHER_CATEGORY))
        return UploadHistory(mrn, HtmlDocument((), "", ""), (), rows if mrn == MRN else ())

    def download_pdf(self, reference):
        if reference in (EYE_SCAN, SCAN_LINKED, SCAN_PENDING, SCAN_OTHER):
            self.calls.append((self.card, "scan-pdf", scan_id(reference)))
            return BinaryAsset(synthetic_biometry_pdf("23.62", "23.62", include_iol=True), "application/pdf")
        return super().download_pdf(reference)


class EyeScansTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = BotApplication(Settings(), self.folder / "source", ScanSDK)
        self.addCleanup(app.close)
        account = app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = app.workspace(account)
        review = self.work.review
        wait_workspace_task(self.work, review.start({"kind": "resolve", "identifiers": MRN})["task_id"])
        group = review.save_set({"mrns": MRN})
        self.cohort = review.cohort({"set_id": group["id"], "module": "eyeExport"})["id"]
        ScanSDK.calls.clear()

    def batch(self, **changes):
        args = {"kind": "eye_export", "cohort_id": self.cohort, **ONLY_SCANS, **changes}
        return wait_workspace_task(self.work, self.work.review.start(args)["task_id"])

    def restored(self, task):
        before = ScanSDK.calls.copy()
        folder = self.folder / "offline"
        with self.work.eye_export.download({"cohort_id": self.cohort, "task_id": task["id"]}) as (path, _, missing):
            self.assertEqual(missing, 0)
            with ZipFile(path) as archive:
                raw = archive.read("patients/0001/patient.json")
                self.assertNotIn(b"HFS01", raw)
                patient = json.loads(raw)
                self.assertEqual(patient["counts"]["scan_files"], len(patient["scans"]))
            build_offline_database(path, folder, Settings())
        self.assertEqual(ScanSDK.calls, before)
        app = BotApplication(Settings(), folder, lambda *_: self.fail("離線檢閱不可使用 SDK"))
        self.addCleanup(app.close)
        key = app.registry.preference("last_account")
        app.offline(key)
        return app.workspace(key), patient

    def test_only_eye_scans_are_paced_and_readable_by_offline_biometry(self):
        calls = []
        gateway, invoke = self.work.gateway, self.work.gateway.invoke

        def observe(service, method, *args, **kwargs):
            if method in ("get_upload_history", "download_pdf"):
                calls.append((method, gateway.local.task["task_kind"], getattr(gateway.local, "foreground", False),
                              _report_attachment_scope.get()))
            return invoke(service, method, *args, **kwargs)

        with patch.object(gateway, "invoke", side_effect=observe):
            task = self.batch()
        self.assertEqual(calls, [(name, "eye_export", False, False) for name in ("get_upload_history", "download_pdf")])
        self.assertFalse(any(row[1] in {"soap", "numeric", "scan-case", "orders-history"} for row in ScanSDK.calls))
        work, patient = self.restored(task)
        self.assertFalse(any("soap" in row for row in patient["visits"]))
        cohort = work.review.tool_state()["modules"]["cataract"]["cohort_id"]
        scope = {"mrn": MRN, "cohort_id": cohort, "source": "scans"}
        data = work.review.history.read({**scope, "resource": "scans"})["data"]
        self.assertFalse(data["history_loaded"])
        self.assertTrue(data["packaged_complete"])
        scan, = data["records"]
        self.assertEqual(scan["id"], scan_id(EYE_SCAN))
        self.assertEqual(scan["category_label"], EYE_CATEGORY)
        asset = work.review.history.read({**scope, "resource": "scan_asset", "reference": scan["id"]})["data"]
        self.assertEqual(asset["mime"], "application/pdf")
        with self.assertRaises(ValueError):
            work.review.history.read({**scope, "resource": "scan_asset", "reference": scan_id(SCAN_OTHER)})

        def biometry(action, **values):
            return work.analysis.handle("cataract/biometry", {**scope, "action": action, **values})

        selection = [{"id": scan["id"], "digest": asset["digest"]}]
        self.assertEqual(biometry("pages", documents=selection)["page_count"], 2)
        self.assertTrue(biometry("preview", documents=selection, page=1)["png"])
        job = biometry("start", mode="all", category="biometry")

        def completed():
            value = biometry("status", job_id=job["job_id"])
            return value if value["state"] not in {"queued", "running"} else None

        result = wait_until(completed, label="offline scan extraction")
        self.assertEqual(result["state"], "completed", result)
        self.assertEqual(result["result"]["documents"][0]["data"]["eyes"]["OD"]["al"]["candidate_value"], 23.62)

    def test_scan_index_reused_and_soap_links_preserved_without_extra_case_reads(self):
        scans = self.work.scans
        self.assertEqual(scans.index(MRN)["status"], "ready")
        scans.download(MRN, scan_id(EYE_SCAN))
        ScanSDK.calls.clear()
        task = self.batch(soap=True)
        self.assertEqual([row[2] for row in ScanSDK.calls if row[1] == "scan-pdf"], [scan_id(SCAN_LINKED)])
        self.assertFalse(any(row[1] in {"scan-history", "scan-case"} for row in ScanSDK.calls))
        work, patient = self.restored(task)
        self.assertEqual({row["id"] for row in patient["scans"]}, {scan_id(EYE_SCAN), scan_id(SCAN_LINKED)})
        linked, = [row for row in patient["scans"] if row["id"] == scan_id(SCAN_LINKED)]
        reference, = linked["cases"]
        row, = work.scans.case_data(MRN, reference)["scans"]
        self.assertEqual(row["id"], linked["id"])
        self.assertTrue(row["asset"])
        for change in ({"category_label": OTHER_CATEGORY}, {"source_mrn": "OTHER"}, {"cases": ["0" * 24]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                restore(work, {**patient, "scans": [{**linked, **change}]}, lambda _: self.fail("身分不符不可讀檔"))

    def test_scan_authorization_is_not_downgraded_to_a_cache_hit(self):
        with patch.object(self.work.gateway.connection.records, "get_upload_history",
                          side_effect=AuthorizationError("synthetic")):
            task = self.batch()
        self.assertEqual(self.work.review.db.item(task["id"], MRN)["status"], "forbidden")
        self.assertFalse(any(row[1] == "scan-pdf" for row in ScanSDK.calls))

    def test_corrupted_scan_is_repaired_and_other_categories_are_not_fetched(self):
        scans = self.work.scans
        self.assertEqual(scans.index(MRN)["status"], "ready")
        identifier = scan_id(EYE_SCAN)
        asset = scans.download(MRN, identifier)["asset"]
        path, _ = self.work.analysis.store.asset(asset["digest"])
        original = path.read_bytes()
        path.write_bytes(b"!" * len(original))
        ScanSDK.calls.clear()
        with patch.object(self.work.gateway.connection.orders, "download_pdf",
                          return_value=BinaryAsset(original, "application/pdf")) as download:
            task = self.batch()
        self.assertEqual(task["status"], "completed")
        download.assert_called_once_with(EYE_SCAN)
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(scans.download(MRN, identifier)["cached"])
