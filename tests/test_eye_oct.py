"""Synthetic OCT-only batches, shared IVI resources and offline image projection."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from async_helpers import wait_workspace_task
from test_eye_export import MRN, EyeSDK
from vghks_sdk.core.errors import RequestError
from vghks_sdk.models import BinaryAsset, ClinicalOrder, PacsImageRef, PacsStudy, PacsStudyRef

from vghks_bot.bot import BotApplication
from vghks_bot.encoding import _report_attachment_scope
from vghks_bot.eye_import import build_offline_database
from vghks_bot.eye_oct import is_oct
from vghks_bot.eye_patient import OPTIONS
from vghks_bot.order_display import display_group
from vghks_bot.retina_case import exam_name
from vghks_bot.retina_download.archive import checkpoints
from vghks_bot.retina_download.collect import Patient
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_download.orders import collect_orders, scan_orders
from vghks_bot.settings import Settings

OCT_ONLY = {**dict.fromkeys(OPTIONS, False), "order_oct_files": True}
EXAM = ClinicalOrder(MRN, "ONE", "O", "Micro sonography (both)", "2026-01-01", "2026-01-04", status="已執行")
STUDY = PacsStudyRef(MRN, "EYE1")


class OctSDK(EyeSDK):
    calls = []

    def order_history(self, mrn, options, *, verified_cases=()):
        self.calls.append(("history", options.category))
        return [EXAM]  # The history row has no PACS link.

    def case_orders(self, case):
        self.calls.append(("case", case.case_no))
        if case.case_no == "ONE":
            return [replace(EXAM, pacs_ref=STUDY),
                    replace(EXAM, name="Visual field octopus (Hunphrey)", pacs_ref=PacsStudyRef(MRN, "FIELD1"))]
        return []

    def pacs_study(self, reference):
        self.calls.append(("study", reference.request_no))
        images = tuple(PacsImageRef(reference.mrn, reference.request_no, uid=str(i)) for i in (1, 2))
        return PacsStudy(reference, images, "IMAGES_AVAILABLE")

    def download_image(self, reference):
        self.calls.append(("image", reference.uid))
        return BinaryAsset(b"\xff\xd8\xffsynthetic" + reference.uid.encode() + b"\xff\xd9", "image/jpeg")


class EyeOctTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = BotApplication(Settings(), self.folder / "source", OctSDK)
        self.addCleanup(app.close)
        account = app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = app.workspace(account)
        review = self.work.review
        self.assertEqual(self.task(kind="resolve", identifiers=MRN)["status"], "completed")
        group = review.save_set({"mrns": MRN})
        self.cohort = review.cohort({"set_id": group["id"], "module": "eyeExport"})["id"]
        OctSDK.calls.clear()

    def task(self, **values):
        return wait_workspace_task(self.work, self.work.review.start(values)["task_id"])

    def batch(self):
        return self.task(kind="eye_export", cohort_id=self.cohort, **OCT_ONLY)

    def ivi(self):
        job = Job(self.folder / "ivi", [MRN])
        sdk = self.work.gateway.connection
        scope = self.work.resources.dedicated(MRN, sdk, job.stopping)
        visits = sdk.records.get_visit_cases(MRN)
        first = next(v for v in visits if v.case_no == "ONE")
        with checkpoints(job.folder, self.work.username) as cache:
            ctx = Patient(job, sdk, cache, 1, MRN, resources=self.work.resources, dedicated=scope)
            ctx.verified_cases = scope.prepare_cases(visits)
            rows = scan_orders(ctx, visits, [first], history=False)
            result = collect_orders(ctx, rows, {EXAM.name})
            self.assertEqual(ctx.issues, [])
            self.assertEqual(sum(len(o["attachments"]) for o in result), 2)

    def test_visit_only_images_round_trip_without_other_patient_data(self):
        observed = []
        gateway, invoke = self.work.gateway, self.work.gateway.invoke

        def check(service, method, *args, **kwargs):
            if method in ("get_case_orders", "get_pacs_study", "download_pacs_image"):
                observed.append((gateway.local.task["task_kind"], getattr(gateway.local, "foreground", False),
                                 _report_attachment_scope.get()))
            return invoke(service, method, *args, **kwargs)

        with patch.object(gateway, "invoke", side_effect=check):
            task = self.batch()
        self.assertEqual(task["status"], "completed", task["items"])
        self.assertEqual(set(observed), {("eye_export", False, False)})
        self.assertCountEqual([v for k, v, *_ in OctSDK.calls if k == "case"], ["LEGACY", "ONE", "TWO", "OLD", "EMPTY"])
        self.assertEqual([v for k, v, *_ in OctSDK.calls if k == "study"], ["EYE1"])
        self.assertEqual([v for k, v, *_ in OctSDK.calls if k == "image"], ["1", "2"])
        self.assertFalse(any(v in {"soap", "numeric", "numeric-history", "basic-info", "surgery-index"}
                             for _, v, *_ in OctSDK.calls))
        OctSDK.calls.clear()
        with self.work.eye_export.download({"cohort_id": self.cohort, "task_id": task["id"]}) as (path, _, missing):
            self.assertEqual(missing, 0)
            with ZipFile(path) as source:
                patient = json.loads(source.read("patients/0001/patient.json"))
                self.assertEqual(patient["counts"]["oct_files"], 2)
                self.assertNotIn("profile", patient)
                self.assertEqual(patient["visits"], [])
                order, = patient["orders"]
                self.assertEqual(order["name"], EXAM.name)
                self.assertEqual(len(order["attachments"]), 2)
                binaries = [source.read(a["path"]) for a in order["attachments"]]
            database = self.folder / "offline"
            build_offline_database(path, database, Settings())
        self.assertFalse(OctSDK.calls)
        offline = BotApplication(Settings(), database, lambda *_: self.fail("離線不能開啟 SDK"))
        self.addCleanup(offline.close)
        key = offline.registry.preference("last_account")
        offline.offline(key)
        library = offline.workspace(key).retina.library
        day, = library.read(MRN)["dates"]
        self.assertEqual(day["date"], EXAM.execution_date)
        report, = day["reports"]
        self.assertEqual(report["name"], "Microsonography")
        self.assertEqual([library.blob(MRN, i["asset"])[0] for i in report["images"]], binaries)

    def test_ivi_first_reuses_case_and_both_images(self):
        self.ivi()
        OctSDK.calls.clear()
        self.assertEqual(self.batch()["status"], "completed")
        self.assertNotIn(("case", "ONE"), OctSDK.calls)
        self.assertFalse(any(call[0] in {"study", "image"} for call in OctSDK.calls))

    def test_batch_first_ivi_reuses_case_and_both_images(self):
        self.assertEqual(self.batch()["status"], "completed")
        OctSDK.calls.clear()
        self.ivi()
        self.assertFalse(any(call[0] in {"case", "study", "image"} for call in OctSDK.calls))

    def test_mismatched_case_and_patient_are_never_followed(self):
        sdk = self.work.gateway.connection
        original = sdk.orders.get_case_orders

        def mismatched(case):
            if case.case_no == "ONE":
                return [replace(EXAM, case_no="TWO", pacs_ref=STUDY),
                        replace(EXAM, mrn="000009", pacs_ref=PacsStudyRef("000009", "EYE9"))]
            return original(case)

        with patch.object(sdk.orders, "get_case_orders", side_effect=mismatched):
            task = self.batch()
        self.assertEqual(task["status"], "partial")
        self.assertFalse(any(call[0] in {"study", "image"} for call in OctSDK.calls))
        with self.work.eye_export.download({"cohort_id": self.cohort, "task_id": task["id"]}) as (path, _, missing):
            self.assertEqual(missing, 1)
            with ZipFile(path) as source:
                patient = json.loads(source.read("patients/0001/patient.json"))
                self.assertIn({"part": "order_index", "code": "PARTIAL", "position": 5}, patient["issues"])
                order, = patient["orders"]
                self.assertEqual(order["case_no"], "ONE")
                self.assertFalse(order["attachments"])

    def test_throttled_case_pauses_and_resume_skips_earlier_cases(self):
        sdk = self.work.gateway.connection
        original = sdk.orders.get_case_orders

        def limited(case):
            if case.case_no == "ONE":
                raise RequestError("synthetic", category="HTTP", status_code=429, retry_safe=True)
            return original(case)

        with patch.object(sdk.orders, "get_case_orders", side_effect=limited) as queries:
            task = self.batch()
        self.assertEqual(task["status"], "paused")
        self.assertEqual([q.args[0].case_no for q in queries.call_args_list], ["LEGACY", "EMPTY", "ONE"])
        OctSDK.calls.clear()
        self.assertEqual(self.task(resume=task["id"])["status"], "completed")
        self.assertEqual([v for k, v, *_ in OctSDK.calls if k == "case"], ["ONE", "TWO", "OLD"])


class OctNameTests(unittest.TestCase):
    def test_aliases_use_ivi_column_without_matching_other_exams_or_medications(self):
        for name in ("Microsonography", EXAM.name, "ＭＩＣＲＯ－ＳＯＮＯＧＲＡＰＨＹ", "ＯＣＴ (OU)",
                     "Optical Coherence Tomography", "光學同調斷層檢查"):
            with self.subTest(name=name):
                self.assertTrue(is_oct(name))
                self.assertTrue(display_group(name)["ophthalmic"])
                self.assertEqual(exam_name(name), "Microsonography")
        for name in ("Visual field octopus (Hunphrey)", "Octreotide", "preOCTsample", "FAG", "胃部攝影"):
            self.assertFalse(is_oct(name))
            self.assertNotEqual(exam_name(name), "Microsonography")
        self.assertFalse(display_group(None)["ophthalmic"])
