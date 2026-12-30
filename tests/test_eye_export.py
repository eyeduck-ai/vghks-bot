"""Synthetic batch, reuse, interruption and ZIP scope tests. Never contact a hospital."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from async_helpers import wait_event
from async_helpers import wait_workspace_task as wait_task
from bot_http import serve_bot
from test_review_history import ALIAS, MRN, HistorySDK
from vghks_sdk.core.errors import AccessReviewRequiredError, RequestError
from vghks_sdk.models import (
    BinaryAsset,
    ClinicalOrder,
    OrderReport,
    PacsImageRef,
    PacsStudy,
    PatientSurgeryRecord,
    PdfAttachmentRef,
    UploadHistory,
)
from vghks_sdk.models.documents import HtmlDocument

from vghks_bot import eye_archive
from vghks_bot.bot import BotApplication
from vghks_bot.encoding import _report_attachment_scope
from vghks_bot.eye_archive import SCHEMA
from vghks_bot.eye_patient import OPTIONS, ORDER_OPTIONS, options
from vghks_bot.settings import Settings
from vghks_bot.tool_policy import FAMILIES, OWNER

SECOND = "000002"
THIRD = "000003"
NOTE = PdfAttachmentRef(MRN, f"//HFS01_1A0/OPG/{MRN}/REQ/note.pdf")
BODY = b"%PDF-1.4\nsynthetic note\n%%EOF"


class EyeSDK(HistorySDK):
    calls = []
    cataract_order_name = "OCT"

    def __init__(self, settings):
        super().__init__(settings)
        self.records.get_surgery_history = self.surgery_history
        self.records.download_surgery_record = self.surgery_note

    def soap(self, case):
        return replace(super().soap(case), scanned_pdf_refs=())

    def upload_history(self, mrn):
        self.calls.append((self.card, "scan-history", mrn))
        return UploadHistory(mrn, HtmlDocument((), "", ""), (), ())

    def surgery_history(self, mrn, options):
        self.calls.append((self.card, "surgery-index", mrn, options.lookback_days))
        if mrn != MRN:
            return []
        return [
            PatientSurgeryRecord(mrn, "2025-01-01", "Trabeculectomy OS", True, surgery_record_refs=(NOTE,)),
            PatientSurgeryRecord(mrn, "2025-01-02", "白內障手術"),
            PatientSurgeryRecord(mrn, "2025-01-03", "appendectomy"),
        ]

    def surgery_note(self, reference):
        if reference != NOTE:
            raise AssertionError("Unexpected surgery note")
        self.calls.append((self.card, "surgery-pdf", reference.mrn))
        return BinaryAsset(BODY, "application/pdf")

    def order_history(self, mrn, options, *, verified_cases=()):
        orders = super().order_history(mrn, options, verified_cases=verified_cases)
        if mrn == MRN:
            orders.extend([
                ClinicalOrder(mrn, "OTHER", "O", "Visual Field", "2025-01-02"),
                ClinicalOrder(mrn, "ONE", "O", "Gastric Fundus", "2025-01-02"),
                ClinicalOrder(mrn, "TWO", "O", "HbA1c", "2025-01-02"),
            ])
        return orders

    def order_report(self, reference):
        result = super().order_report(reference)
        return OrderReport(reference, {**result.fields, "cookie": "test-cookie", "來源": "https://private.invalid/data",
                                       "病歷號": ALIAS, "就診號": reference.case_no},
                           result.pdf_refs, result.pacs_refs, result.report_text)


class EyeExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        EyeSDK.calls = []
        EyeSDK.logins = 0
        self.app = BotApplication(Settings(), Path(self.temp.name), EyeSDK)
        self.addCleanup(self.app.close)
        self.work = self.login("TEST")
        self.review = self.work.review
        self.service = self.work.eye_export
        self.choose(MRN)

    def login(self, username):
        key = self.app.login({"username": username, "password": "memory-only", "remember": False})["account"]["id"]
        return self.app.workspace(key)

    def choose(self, *mrns):
        self.mrns = list(mrns)
        joined = "\n".join(mrns)
        self.assertEqual(self.task(kind="resolve", identifiers=joined)["status"], "completed")
        self.group = self.review.save_set({"mrns": joined})
        self.cohort = self.review.cohort({"set_id": self.group["id"], "module": "eyeExport"})
        self.args = {"cohort_id": self.cohort["id"]}
        EyeSDK.calls.clear()

    def task(self, **values):
        return wait_task(self.work, self.review.start(values)["task_id"])

    def batch(self, **options):
        return self.task(kind="eye_export", **self.args, **options)

    def download(self, **values):
        before = EyeSDK.calls.copy()
        with self.service.download({**self.args, "mrns": self.mrns, **values}) as (path, name, missing):
            self.assertRegex(name, r"^VGHKS-eye-\d{4}-\d\d-\d\d\.zip$")
            with ZipFile(path) as output:
                self.assertIsNone(output.testzip())
                index = json.loads(output.read("manifest.json"))
                self.assertEqual(index["schema"], SCHEMA)
                self.assertEqual(index["incomplete_count"], missing)
                self.assertEqual(index["patient_count"], len(index["patients"]))
                self.assertEqual(len(output.namelist()), len(set(output.namelist())))
                self.assertIn("未加密", output.read("README.txt").decode("utf-8-sig"))
                patients = []
                for row in index["patients"]:
                    raw = output.read(row["path"])
                    self.assertEqual((row["size"], row["sha256"]), (len(raw), hashlib.sha256(raw).hexdigest()))
                    patient = json.loads(raw)
                    self.assertEqual(patient["mrn"], row["mrn"])
                    for item in patient["orders"] + patient["surgeries"] + patient["scans"]:
                        for ref in item["attachments"]:
                            body = output.read(ref["path"])
                            self.assertEqual(len(body), ref["size"])
                            self.assertEqual(hashlib.sha256(body).hexdigest(), ref["sha256"])
                            self.assertTrue(ref["path"].startswith(row["path"].rsplit("/", 1)[0] + "/files/"))
                    patients.append(patient)
        self.assertFalse(path.exists())
        self.assertEqual(EyeSDK.calls, before)
        return index, patients

    def test_all_eye_visits_classification_surgery_and_zip_contents(self):
        self.choose(MRN, SECOND)
        task = self.batch()
        status = self.service.status(self.args)
        self.assertEqual(task["status"], "completed", status)
        self.assertEqual(status["task"]["progress"]["done"], 2)
        self.assertNotIn("members", status)
        self.assertEqual((status["stats"]["ready"], status["stats"]["total"]), (2, 2))
        self.assertEqual(self.service.status(dict(self.args, revision=status["revision"])), {"unchanged": True})
        index, (patient, second) = self.download()
        self.assertEqual(second["mrn"], SECOND)
        self.assertEqual(index["incomplete_count"], 0)
        self.assertEqual(index["patients"][0]["files"], 3)
        self.assertEqual(index["patients"][1]["files"], 0)
        self.assertEqual(patient["profile"]["name"], "合成病人 " + MRN)
        self.assertEqual(patient["numeric_history"]["tables"][0]["title"], "Va")
        visits = {v["case_no"]: v for v in patient["visits"]}
        self.assertEqual(set(visits), {"ONE", "TWO", "OLD", "EMPTY", "LEGACY"})
        self.assertEqual(visits["LEGACY"]["mrn"], ALIAS)
        self.assertEqual(visits["EMPTY"]["soap_status"], "empty")
        self.assertNotEqual(visits["ONE"]["soap"], visits["TWO"]["soap"])
        self.assertTrue(all(v["numeric"]["tables"] for v in visits.values()))
        self.assertEqual({s["procedure"] for s in patient["surgeries"]}, {"Trabeculectomy OS", "白內障手術"})
        orders = {row["name"]: row for row in patient["orders"]}
        self.assertEqual(set(orders), {"OCT", "Visual Field"})
        self.assertEqual(orders["Visual Field"]["report_status"], "no_links")
        self.assertEqual(orders["OCT"]["texts"][0]["text"], "合成文字報告")
        self.assertEqual(len(orders["OCT"]["attachments"]), 2)
        self.assertCountEqual([call[-1] for call in EyeSDK.calls if call[1] == "case-orders"],
                              ["LEGACY", *(["ONE", "TWO", "OLD", "EMPTY"] * 2)])
        self.assertTrue({"mobile_phone", "home_phone", "phone", "contact", "national_id"}.isdisjoint(patient["profile"]))
        # Telephone numbers in the actual narrative are part of the original SOAP.
        self.assertIn("TEL: 0900000000", visits["ONE"]["soap"])
        for secret in ("test-cookie", "private.invalid", "memory-only", "HFS01", "A123456789",
                       "07-1234567", "合成聯絡人", self.work.account_id):
            self.assertFalse(secret in json.dumps([index, patient], ensure_ascii=False))
        index, (single,) = self.download(mrns=[MRN], contacts=True)
        self.assertEqual(single["profile"]["national_id"], "A123456789")
        self.assertEqual(single["profile"]["phone"], "07-1234567")
        self.assertTrue(index["options"]["contacts"])
        self.assertEqual(self.review.start(dict(self.args, kind="eye_export", auto=True))["task_id"], task["id"])

    def test_choose_categories_before_fetch_and_narrow_after_fetch(self):
        none = dict.fromkeys(OPTIONS, False)
        profile = dict(none, profile=True)
        incomplete = dict(profile)
        del incomplete["order_oct_text"]
        for scope in (none, incomplete, dict(profile, order_oct_files=1), dict(profile, orders=True),
                      dict(profile, surgery_files=True), dict(profile, order_files=True)):
            with self.assertRaises(ValueError):
                self.batch(**scope)
        self.assertEqual(self.batch(**profile)["status"], "completed")
        self.assertFalse({c[1] for c in EyeSDK.calls} - {"basic-info"})
        self.assertEqual(self.service.status(self.args)["options"], profile)
        for scope in (none, dict(profile, soap=True), {"profile": True}, dict(profile, order_oct_files="false")):
            with self.assertRaises(ValueError):
                self.download(categories=scope)
        self.assertEqual(self.batch()["status"], "completed")
        self.assertEqual(self.service.status(self.args)["options"], OPTIONS)
        with self.assertRaises(ValueError):
            self.download(categories=dict(none, soap=True), contacts=True)
        index, (patient,) = self.download(categories=profile)
        self.assertEqual(index["options"], dict(profile, contacts=False))
        self.assertEqual(patient["counts"], {"profile": 1})
        self.assertIn("profile", patient)
        self.assertEqual(index["patients"][0]["files"], 0)
        self.assertFalse(any(patient[k] for k in ("orders", "surgeries", "visits", "scans")))
        self.assertNotIn("numeric_history", patient)
        index, (patient,) = self.download(categories=dict(none, numeric=True))
        self.assertNotIn("profile", patient)
        self.assertTrue(patient["visits"])
        self.assertTrue(all("numeric" in v and "soap" not in v for v in patient["visits"]))
        self.assertEqual(index["patients"][0]["files"], 0)
        index, (patient,) = self.download(categories=dict(none, order_oct_text=True, order_visual_field_files=True))
        self.assertEqual(index["patients"][0]["files"], 0, "OCT excluded even though its attachments are cached")
        self.assertTrue(any(o["name"] == "OCT" and o["texts"] for o in patient["orders"]))

    def test_text_first_then_attachments_reuses_prior_reads(self):
        result = self.batch(surgery_files=False, scans=False, **{key: key.endswith("_text") for key in ORDER_OPTIONS})
        self.assertEqual(result["status"], "completed", result["items"])
        index, (patient,) = self.download()
        self.assertEqual(index["patients"][0]["files"], 0)
        self.assertEqual(patient["counts"]["reports"], 1)
        self.assertFalse(any(call[1] in {"pdf", "image", "surgery-pdf", "pacs-study"} for call in EyeSDK.calls))
        EyeSDK.calls.clear()
        self.assertEqual(self.batch()["status"], "completed")
        methods = [call[1] for call in EyeSDK.calls]
        self.assertFalse(set(methods) & {"basic-info", "order-detail", "order-report", "orders-history", "surgery-index"})
        self.assertCountEqual([key for key in methods if key != "index" and key != "soap"],
                              ["surgery-pdf", "pacs-study", "pdf", "image", "scan-history"])
        self.assertEqual(self.download()[0]["patients"][0]["files"], 3)

    def test_pre_matrix_options_preserve_the_original_text_and_binary_boundaries(self):
        old = {"kind": "eye_export", "id": "old", "order_files": False}
        v1 = options(old)
        self.assertFalse(v1["approvals"] or v1["scans"])
        self.assertTrue(all(v1[key] == key.endswith("_text") for key in ORDER_OPTIONS))
        v2 = options(dict(old, oct=True, orders=False))
        self.assertEqual([key for key in ORDER_OPTIONS if v2[key]], ["order_oct_files"])
        v2 = options(dict(old, oct=False, order_files=True, orders=True))
        self.assertEqual([key for key in ORDER_OPTIONS if not v2[key]], ["order_oct_files"])

    def test_all_surgeries_is_explicit_and_shares_only_eye_records_with_other_tools(self):
        other = PdfAttachmentRef(MRN, f"//HFS01_1A0/OPG/{MRN}/REQ/other.pdf")
        records = self.work.gateway.connection.records
        surgeries = [
            PatientSurgeryRecord(MRN, "2025-01-01", "Trabeculectomy OS", True, surgery_record_refs=(NOTE,)),
            PatientSurgeryRecord(MRN, "2025-01-03", "appendectomy", True, surgery_record_refs=(other,)),
        ]
        def pdf(reference):
            return BinaryAsset(BODY if reference == NOTE else BODY.replace(b"note", b"other"), "application/pdf")

        with patch.object(records, "get_surgery_history", return_value=surgeries) as history, \
                patch.object(records, "download_surgery_record", side_effect=pdf) as notes:
            with self.assertRaises(ValueError):
                self.batch(all_surgeries="true")
            first = self.batch(all_surgeries=True)
            self.assertEqual(first["status"], "completed", first["items"])
            index, (patient,) = self.download()
            self.assertTrue(index["options"]["all_surgeries"])
            self.assertEqual(patient["counts"]["surgery_files"], 2)
            self.assertEqual([s["category"] for s in patient["surgeries"]], ["ophthalmology", "other"])
            for all_surgeries, count in ((False, 1), (True, 2)):
                saved = self.work.resources.surgery_index(MRN, all_surgeries=all_surgeries)
                self.assertEqual(saved.source, "cache")
                self.assertEqual(len(saved.value["records"]), count)
            self.assertEqual(self.batch()["status"], "completed")
            index, (patient,) = self.download(all_surgeries=True)
            self.assertFalse(index["options"]["all_surgeries"])
            self.assertEqual([s["procedure"] for s in patient["surgeries"]], ["Trabeculectomy OS"])
            self.assertEqual(patient["counts"]["surgery_files"], 1)
            self.assertEqual(self.download(task_id=first["id"])[1][0]["counts"]["surgery_files"], 2)
            history.assert_called_once()
            self.assertCountEqual([call.args[0] for call in notes.call_args_list], [NOTE, other])
            # A later eye-only refresh does not erase the verified full snapshot for offline use.
            self.work.resources.surgery_index(MRN, force=True)
            self.assertEqual(self.download(task_id=first["id"])[1][0]["counts"]["surgery_files"], 2)

    def test_invalid_surgery_pdf_is_a_gap_and_does_not_remove_other_attachments(self):
        records = self.work.gateway.connection.records
        invalid = BinaryAsset(BODY + b"\ntrailing data", "application/pdf")
        with patch.object(records, "download_surgery_record", return_value=invalid):
            task = self.batch()
        self.assertEqual(task["status"], "partial")
        index, (patient,) = self.download()
        self.assertEqual(index["incomplete_count"], 1)
        self.assertEqual(patient["counts"]["order_files"], 2)
        self.assertFalse(patient["surgeries"][0]["attachments"])
        self.assertIn({"part": "surgery_files", "code": "PDF_BINARY_INVALID", "position": 1}, patient["issues"])
        self.assertEqual(self.task(resume=task["id"])["status"], "completed")
        self.assertEqual(self.download()[0]["patients"][0]["files"], 3)

    def test_broadening_surgery_coverage_reuses_verified_pdfs(self):
        self.assertEqual(self.batch()["status"], "completed")
        self.assertIsNone(self.work.resources.cached_surgery_index(MRN, all_surgeries=True))
        self.assertEqual(self.batch(all_surgeries=True)["status"], "completed")
        self.assertEqual(len(self.download()[1][0]["surgeries"]), 3)
        methods = [c[1] for c in EyeSDK.calls]
        self.assertEqual(methods.count("surgery-index"), 2)
        self.assertEqual(methods.count("surgery-pdf"), 1)

    def test_resume_failed_file_preserves_successful_siblings(self):
        orders = self.work.gateway.connection.orders
        with patch.object(orders, "download_pacs_image", side_effect=ValueError("temporary")):
            result = self.batch()
        self.assertEqual(result["status"], "partial")
        index, (patient,) = self.download()
        self.assertEqual(index["incomplete_count"], 1)
        self.assertEqual(patient["counts"]["order_files"], 1)
        EyeSDK.calls.clear()
        self.assertEqual(self.task(resume=result["id"])["status"], "completed")
        self.assertEqual([c[1] for c in EyeSDK.calls if c[1] != "index"], ["image"])
        self.assertEqual(self.download()[0]["incomplete_count"], 0)

    def test_verified_history_reused_in_both_directions(self):
        review = self.task(kind="review", set_id=self.group["id"])
        self.assertEqual(review["status"], "completed")
        def methods():
            return [row[1] for row in EyeSDK.calls]

        latest = next(c[-1] for c in EyeSDK.calls if c[1] == "soap" and c[-1] != "EMPTY")
        context = {"review_task_id": review["id"], "mrn": MRN}
        self.assertEqual(self.task(kind="history", resource="orders", **context)["status"], "completed")
        order = next(row for row in self.review.history.read(dict(context, resource="orders"))["data"]
                     if row["name"] == "OCT")
        report = dict(context, resource="order_report", reference=order["id"])
        self.assertEqual(self.task(kind="history", **report)["status"], "completed")
        EyeSDK.calls.clear()
        self.assertEqual(self.batch()["status"], "completed")
        self.assertFalse(set(methods()) & {"order-report", "order-detail", "pacs-study", "pdf", "image",
                                          "orders-history"})
        self.assertCountEqual([c[-1] for c in EyeSDK.calls if c[1] == "case-orders"], ["ONE", "TWO", "OLD", "EMPTY"])
        self.assertNotIn(latest, [c[-1] for c in EyeSDK.calls if c[1] == "soap"])
        self.assertEqual(self.download()[0]["patients"][0]["files"], 3)
        EyeSDK.calls.clear()
        self.assertEqual(self.task(kind="profile", **context)["status"], "completed")
        self.assertEqual(self.task(kind="history", **report)["status"], "completed")
        self.assertEqual(self.task(kind="history", resource="numeric", **context)["status"], "completed")
        self.assertFalse(set(methods()) & {"basic-info", "numeric-history", "numeric", "pdf", "image"})

    def test_scope_handoff_account_and_offline_download(self):
        self.batch()
        task_id = self.service.status(self.args)["task"]["id"]
        other = self.login("OTHER")
        with self.assertRaises(ValueError):
            other.eye_export.status(self.args)
        with self.assertRaises(ValueError):
            other.review.start(dict(kind="eye_export", **self.args))
        with self.assertRaises(ValueError), other.eye_export.download(dict(self.args, mrns=[MRN])):
            self.fail("foreign account must be rejected")
        for invalid in ([], [SECOND], [MRN, MRN], MRN, [None], [{"mrn": MRN}]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                with self.service.download(dict(self.args, mrns=invalid)):
                    self.fail("invalid export scope")
        with self.assertRaises(ValueError):
            self.service.prioritize(dict(self.args, task_id=task_id, mrn=SECOND))
        with self.assertRaises(ValueError):
            self.review.start(dict(self.args, kind="eye_export", order_files="yes"))
        source = self.service.source({"task_id": task_id})
        self.assertEqual(source["source_set"], self.group["id"])
        with self.assertRaises(ValueError):
            self.review.handoff({"source_cohort_id": self.cohort["id"], "source_module": "eyeExport",
                                 "module": "glaucoma", "mrns": [MRN]})
        transfer = self.review.handoff({"source_cohort_id": self.cohort["id"], "source_module": "cataract",
                                        "module": "glaucoma", "mrns": [MRN]})
        self.assertEqual([m["mrn"] for m in transfer["worklist"]["members"]], [MRN])
        returned = self.review.handoff({"source_cohort_id": transfer["cohort"]["id"], "source_module": "glaucoma",
                                        "module": "eyeExport", "mrns": [MRN]})
        self.assertEqual(self.service.source({"cohort_id": returned["cohort"]["id"]})["source_set"],
                         returned["worklist"]["id"])
        self.app.logout(self.work.account_id)
        self.app.offline(self.work.account_id)
        self.assertFalse(self.service.status(self.args)["online"])
        self.assertEqual(self.download()[0]["incomplete_count"], 0)
        with self.assertRaises(ValueError):
            self.batch()

    def test_oversized_package_rejected_before_delivery(self):
        self.batch()
        for limit in ("MAX_FILES", "MAX_JSON", "MAX_ARCHIVE", "MAX_ASSET"):
            with self.subTest(limit=limit), patch("vghks_bot.eye_archive." + limit, 1):
                with self.assertRaisesRegex(ValueError, "離線匯入容量"):
                    self.download()

    def test_appended_patients_do_not_expand_pinned_batch_or_inherit_surgery_scope(self):
        self.choose(MRN, SECOND)
        source = {"source_cohort_id": self.cohort["id"], "source_module": "glaucoma", "module": "eyeExport"}
        handoff = self.review.handoff(dict(source, mrns=[MRN]))
        self.args = {"cohort_id": handoff["cohort"]["id"]}
        task = self.batch(all_surgeries=True)
        pinned = dict(self.args, task_id=task["id"])
        original = self.service.status(pinned)
        self.review.handoff(dict(source, mrns=[SECOND]))
        current = self.service.status(pinned)
        self.assertTrue(current["changed"])
        self.assertEqual((current["stats"]["total"], current["roster_count"]), (1, 2))
        with self.service.download(pinned) as (path, _, _), ZipFile(path) as z:
            index = json.loads(z.read("manifest.json"))
            self.assertEqual([row["mrn"] for row in index["patients"]], [MRN])
        with self.assertRaisesRegex(ValueError, "清單已變更"):
            self.batch(all_surgeries=True, roster_revision=original["roster_revision"])
        updated = self.batch(roster_revision=current["roster_revision"])
        status = self.service.status(dict(self.args, task_id=updated["id"]))
        self.assertFalse(status["task"]["all_surgeries"])
        self.assertEqual(status["stats"]["ready"], 2)

    def test_offline_handoff_removal_revokes_old_batch_and_preserves_remaining_data(self):
        self.choose(MRN, SECOND)
        handoff = self.review.handoff({"source_cohort_id": self.cohort["id"], "source_module": "glaucoma",
                                       "module": "eyeExport", "mrns": self.mrns})
        self.args = {"cohort_id": handoff["cohort"]["id"]}
        initial = self.batch()
        self.assertEqual(initial["status"], "completed")
        self.review.remove_handoff({"module": "eyeExport", "mrns": [SECOND]})
        self.app.logout(self.work.account_id)
        self.app.offline(self.work.account_id)
        status = self.service.status(self.args)
        self.assertIsNone(status["task"])
        self.assertEqual(status["stats"]["total"], 1)
        for request in ({"mrns": [SECOND]}, {"mrns": [MRN], "task_id": initial["id"]}):
            with self.assertRaises(ValueError):
                self.download(**request)
        self.assertEqual(self.service.local(dict(self.args, mrn=MRN))["counts"]["soap"], 4)
        _, (patient,) = self.download(mrns=[MRN])
        self.assertEqual(patient["mrn"], MRN)
        self.assertEqual(patient["counts"]["orders"], 2)

    def test_prioritizes_at_safe_boundary_and_coalesces_starts(self):
        self.choose(MRN, SECOND, THIRD)
        arrived, release = threading.Event(), threading.Event()

        def block_first(case):
            if case.patient_mrn == MRN and not arrived.is_set():
                arrived.set()
                wait_event(release, label="allow eye task to reach next boundary")

        with patch.object(EyeSDK, "on_soap", block_first):
            request = dict(kind="eye_export", **self.args)
            key = self.review.start(request)["task_id"]
            try:
                wait_event(arrived, label="first patient entered SDK")
                self.assertEqual(self.review.start(request)["task_id"], key)
                self.service.prioritize(dict(self.args, task_id=key, mrn=THIRD))
                with self.assertRaises(ValueError):
                    self.service.check_removal(set_id=self.group["id"])
                with self.assertRaises(ValueError):
                    self.service.check_removal(cohort_id=self.cohort["id"])
                self.assertFalse(any(row[1:] == ("index", THIRD) for row in EyeSDK.calls))
            finally:
                release.set()
            task = wait_task(self.work, key)
        self.assertEqual(task["status"], "completed", task["items"])
        self.assertEqual([c[2] for c in EyeSDK.calls if c[1] == "basic-info"], [MRN, THIRD, SECOND])
        self.assertEqual(self.download()[0]["incomplete_count"], 0)

    def test_bulk_resolution_is_queued_and_single_lookup_can_run_between_patients(self):
        arrived, release = threading.Event(), threading.Event()
        lookup, seen = self.review.profile, []

        def profile(mrn, **values):
            context = self.work.gateway.local
            seen.append((mrn, context.task["task_kind"], getattr(context, "foreground", False)))
            if mrn == SECOND:
                arrived.set()
                wait_event(release, label="resume queued patient lookup")
            return lookup(mrn, **values)

        self.assertEqual(OWNER["eye_resolve"], "eyeExport")
        self.assertEqual(FAMILIES["eye_resolve"], FAMILIES["eye_export"])
        with patch.object(self.review, "profile", side_effect=profile):
            task = self.review.start({"kind": "resolve", "identifiers": SECOND + "\n" + MRN,
                                      "batch_tool": "eyeExport"}, foreground=True)
            try:
                wait_event(arrived, label="queued resolution admitted")
                single = self.review.start({"kind": "resolve", "identifiers": THIRD})
                self.assertEqual(wait_task(self.work, single["task_id"], drain=False)["status"], "completed")
            finally:
                release.set()
            self.assertEqual(wait_task(self.work, task["task_id"])["status"], "completed")
        self.assertEqual(seen, [(SECOND, "eye_resolve", False), (THIRD, "resolve", True),
                                (MRN, "eye_resolve", False)])

    def test_pause_resume_and_logout(self):
        for logout in (False, True):
            with self.subTest(logout=logout):
                self.choose(SECOND if not logout else THIRD)
                arrived, release = threading.Event(), threading.Event()

                def hold(case, arrived=arrived, release=release):
                    arrived.set()
                    wait_event(release, label="release active synthetic read")

                with patch.object(EyeSDK, "on_soap", hold):
                    key = self.review.start(dict(kind="eye_export", **self.args))["task_id"]
                    try:
                        wait_event(arrived, label="SOAP read is running")
                        if logout:
                            self.app.logout(self.work.account_id)
                        else:
                            self.review.stop(key)
                    finally:
                        release.set()
                    self.assertEqual(wait_task(self.work, key)["status"], "paused")
                if logout:
                    self.login("TEST")
                self.assertEqual(self.service.status(self.args)["task"]["status"], "paused")
                self.assertEqual(self.download()[0]["incomplete_count"], 1)
                EyeSDK.calls.clear()
                self.assertEqual(self.task(resume=key)["status"], "completed")
                self.assertFalse(any(c[1] in {"numeric-history", "basic-info"} for c in EyeSDK.calls))

    def test_corrupt_and_wrong_patient_files_are_not_delivered(self):
        self.batch()
        index, (patient,) = self.download()
        asset = next(r for r in patient["orders"] if r["attachments"])["attachments"][0]
        target = self.work.analysis.store.assets / asset["sha256"]
        target.write_bytes(b"x" * asset["size"])
        index, (patient,) = self.download()
        self.assertEqual(index["incomplete_count"], 1)
        self.assertIn("FILE_UNAVAILABLE", [row["code"] for row in patient["issues"]])
        self.assertEqual(index["patients"][0]["files"], 2)
        EyeSDK.calls.clear()
        self.assertEqual(self.batch()["status"], "completed")
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), asset["sha256"])
        self.assertEqual([c[1] for c in EyeSDK.calls if c[1] in {"pdf", "image", "surgery-pdf"}], ["pdf"])
        with self.work.store.library.batch() as db:
            db.execute("DELETE FROM analysis_asset_refs WHERE mrn=? AND digest=?", (MRN, asset["sha256"]))
        index, (patient,) = self.download()
        self.assertEqual(index["incomplete_count"], 1)
        self.assertEqual(index["patients"][0]["files"], 2)

    def test_normal_sdk_pacing_and_background_context_cover_every_file(self):
        gateway = self.work.gateway
        invoke = gateway.invoke
        seen = []

        def observe(service, method, *args, **options):
            seen.append((method, gateway.local.task["task_kind"], getattr(gateway.local, "foreground", False),
                         _report_attachment_scope.get(), threading.get_ident()))
            return invoke(service, method, *args, **options)

        self.assertEqual(OWNER["eye_export"], "eyeExport")
        self.assertEqual(FAMILIES["eye_export"], FAMILIES["review"])
        with patch.object(gateway, "invoke", side_effect=observe):
            self.assertEqual(self.batch()["status"], "completed")
        self.assertTrue({"download_pdf", "download_pacs_image", "download_surgery_record"} <= {c[0] for c in seen})
        self.assertEqual({c[1:4] for c in seen}, {("eye_export", False, False)})
        self.assertEqual(len({c[-1] for c in seen if c[0].startswith("download_")}), 1)
        self.assertEqual(EyeSDK.logins, 1)
        EyeSDK.calls.clear()
        self.assertEqual(self.batch()["status"], "completed")
        self.assertEqual(EyeSDK.calls, [])

    def test_report_patient_and_pacs_request_must_match(self):
        orders = self.work.gateway.connection.orders

        def mismatch(reference):
            return OrderReport(reference, {"病歷號": SECOND}, report_text="foreign-report")

        def wrong_study(reference):
            image = PacsImageRef(reference.mrn, "OTHER", "SERIES1", "STUDY1", "IMAGE1")
            return PacsStudy(reference, (image,))

        with patch.object(orders, "get_order_report", side_effect=mismatch), \
                patch.object(orders, "get_pacs_study", side_effect=wrong_study):
            task = self.batch()
        self.assertEqual(task["status"], "partial")
        self.assertFalse(any(c[1] == "image" for c in EyeSDK.calls))
        index, (patient,) = self.download()
        self.assertEqual(index["incomplete_count"], 1)
        self.assertFalse("foreign-report" in json.dumps(patient))
        self.assertEqual(patient["counts"]["order_files"], 1)
        self.assertEqual(self.task(resume=task["id"])["status"], "completed")
        self.assertEqual(self.download()[0]["incomplete_count"], 0)

    def test_access_review_not_automated_and_no_other_patient_leak(self):
        self.choose(MRN, SECOND)
        records = self.work.gateway.connection.records
        original = records.get_soap

        def deny(case):
            if case.patient_mrn == MRN:
                raise AccessReviewRequiredError("no review")
            return original(case)

        with patch.object(records, "get_soap", side_effect=deny) as calls:
            result = self.batch()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(sum(call.args[0].patient_mrn == MRN for call in calls.call_args_list), 1)
        index, (first, second) = self.download()
        self.assertEqual(index["incomplete_count"], 1)
        self.assertEqual(first["status"], "forbidden")
        self.assertNotIn("profile", first)
        self.assertEqual(first["visits"] + first["surgeries"] + first["orders"], [])
        self.assertEqual(second["status"], "ready")
        EyeSDK.calls.clear()
        self.assertEqual(self.task(resume=result["id"])["status"], "completed")
        self.assertFalse(any(SECOND in c for c in EyeSDK.calls))

    def test_throttle_stops_batch_without_retrying_hospital(self):
        self.choose(MRN, SECOND)
        records = self.work.gateway.connection.records
        with patch.object(records, "get_numeric_history", side_effect=RequestError(
                "slow down", status_code=429, category="HTTP", retry_safe=True)) as limited:
            result = self.batch()
        self.assertEqual(result["status"], "paused")
        self.assertEqual(limited.call_count, 1)
        self.assertFalse(any(SECOND in call for call in EyeSDK.calls))
        self.assertEqual(self.download()[0]["incomplete_count"], 2)

    def test_clearing_prevents_stale_resume_and_rechecks_before_export(self):
        task = self.batch()
        args = {"mrns": [MRN], "categories": ["numeric"]}
        manager = self.work.library_data
        manager.delete({**args, "fingerprint": manager.preview(args)["fingerprint"]})
        EyeSDK.calls.clear()
        self.assertTrue(self.service.status(self.args)["cleared"])
        with self.assertRaisesRegex(ValueError, "清除"):
            self.task(resume=task["id"])
        index, (patient,) = self.download()
        self.assertEqual(index["incomplete_count"], 1)
        self.assertNotIn("numeric_history", patient)
        self.assertFalse(any(v["numeric"] for v in patient["visits"]))
        self.assertEqual(EyeSDK.calls, [])
        self.assertEqual(self.batch(auto=True)["status"], "completed")

    def test_local_summary_does_not_expose_records_and_http_requires_session_csrf_and_database(self):
        args = dict(self.args, mrn=MRN)
        self.assertEqual(self.service.local(args)["status"], "partial")
        self.assertFalse(EyeSDK.calls)
        self.batch()
        EyeSDK.calls.clear()
        base = "/api/accounts/" + self.work.account_id + "/eye-export/"
        with serve_bot(self.app, database_context=True) as client:
            client.server.database_manager = object()
            status, local = client.json(base + "local", args)
            self.assertEqual(status, 200)
            self.assertEqual(local["counts"]["soap"], 4)
            self.assertEqual(local["counts"]["order_files"], 2)
            self.assertEqual(set(local), {"issues", "counts", "mrn", "status", "task_id"})
            self.assertEqual(client.json(base + "local", dict(args, mrn=SECOND))[0], 400)
            request = dict(self.args, mrns=[MRN])
            path = base + "download"
            self.assertEqual(client.request(path, request, auth=False)[0], 401)
            self.assertEqual(client.request(path, request, csrf=False)[0], 403)
            self.assertEqual(client.request(path, request, headers={"X-Database-Context": "old"})[0], 400)
            self.assertEqual(client.request(path, dict(request, contacts="true"))[0], 400)
            self.assertEqual(client.request(path, dict(request, mrns=[SECOND]))[0], 400)
            status, headers, body = client.request(path, request)
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "application/zip")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["X-VGHKS-Archive-Missing"], "0")
            self.assertNotIn(MRN, headers["Content-Disposition"])
            with ZipFile(io.BytesIO(body)) as output:
                self.assertEqual(json.loads(output.read("manifest.json"))["patient_count"], 1)
        self.assertFalse(EyeSDK.calls)

    def test_removal_during_zip_creation_prevents_delivery(self):
        self.batch()
        write = eye_archive._write_patient
        changed = threading.Event()

        def revoke():
            self.review.db.delete("set", self.group["id"])
            changed.set()

        def after_patient(*args):
            result = write(*args)
            worker = threading.Thread(target=revoke)
            worker.start()
            wait_event(changed, label="revoke export source outside read snapshot")
            worker.join(5)
            self.assertFalse(worker.is_alive())
            return result

        with patch.object(eye_archive, "_write_patient", side_effect=after_patient), self.assertRaises(ValueError):
            with self.service.download(dict(self.args, mrns=[MRN])):
                self.fail("a ZIP cannot be delivered after source removal")
        with self.assertRaises(ValueError):
            self.service.status(self.args)
