"""Exercise order selection through the real background queue, ZIP and offline chart reader."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from async_helpers import wait_workspace_task
from test_eye_export import MRN, EyeSDK
from vghks_sdk.models import (
    BinaryAsset,
    ClinicalOrder,
    OrderDetail,
    OrderDetailRef,
    OrderReport,
    OrderReportRef,
    PacsImageRef,
    PacsStudy,
    PacsStudyRef,
    PdfAttachmentRef,
)

from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.eye_import import build_offline_database
from vghks_bot.eye_patient import OPTIONS, linked_file
from vghks_bot.ophthalmic_orders import SCOPE_KEY
from vghks_bot.settings import Settings

# Keep expectations independent of the application's classifier. All rows have
# the same patient, encounter and date, but distinct sequences and file bytes.
EXAMS = {
    "101": ("oct", "Microsonography"),
    "102": ("oct", "OCT (OU)"),
    "201": ("visual_field", "Visual field octopus (Hunphrey)"),
    "202": ("visual_field", "Perimetry"),
    "203": ("visual_field", "視野"),
    "301": ("fundus", "Fundus Color Photo Picture, eac"),
    "302": ("fundus", "眼底攝影"),
    "401": ("fag", "FAG"),
    "501": ("cornea", "Photokeratoscopy (color)"),
    "502": ("cornea", "Keratomery"),
    "503": ("cornea", "Corneal Endothelial Microscopy"),
    "601": ("other", "DBR, free charge"),
    "602": ("other", "FUNCTIONAL VISUAL ANALYSIS"),
    "701": (None, "Gastric Fundus Photo"),
    "702": (None, "Octreotide"),
    "703": (None, "HbA1c"),
}
GROUPS = ("oct", "visual_field", "fundus", "fag", "cornea", "other")


def selected(*parts):
    return {**dict.fromkeys(OPTIONS, False), **{"order_" + part: True for part in parts}}


def pdf(seq):
    return b"%PDF-1.4\n%synthetic-" + seq.encode() + b"\n%%EOF"


def image(seq):
    return b"\x89PNG\r\n\x1a\nsynthetic-" + seq.encode()


class OrderScopeSDK(EyeSDK):
    calls = []
    branches = []

    def order_history(self, mrn, options, *, verified_cases=()):
        return [ClinicalOrder(mrn, "ONE", "O", name, "2025-01-01", "2025-01-02",
                              detail_ref=OrderDetailRef(mrn, "ONE", "O", seq))
                for seq, (_, name) in EXAMS.items()]

    def case_orders(self, case):
        return []

    # Even a files-only selection must discover links through the matching
    # detail and report. Neither intermediate text belongs in that ZIP.
    def order_detail(self, ref):
        seq = ref.sequence_no
        self.branches.append(("detail", seq))
        return OrderDetail(ref, {"項目": "detail-" + seq}, (OrderReportRef(MRN, "ONE", "O", seq),))

    def order_report(self, ref):
        seq = ref.sequence_no
        self.branches.append(("report", seq))
        attachment = PdfAttachmentRef(MRN, f"//HFS01_1A0/EMRU/{MRN}/{seq}.pdf")
        return OrderReport(ref, {}, (attachment,), (PacsStudyRef(MRN, seq),), "report-" + seq)

    def pacs_study(self, ref):
        self.branches.append(("study", ref.request_no))
        return PacsStudy(ref, (PacsImageRef(MRN, ref.request_no, uid=ref.request_no),), "IMAGES_AVAILABLE")

    def download_image(self, ref):
        self.branches.append(("image", ref.request_no))
        return BinaryAsset(image(ref.request_no), "image/png")

    def download_pdf(self, ref):
        seq = Path(ref.file_path).stem
        self.branches.append(("pdf", seq))
        return BinaryAsset(pdf(seq), "application/pdf")


class EyeOrderScopeTests(unittest.TestCase):
    def setUp(self):
        OrderScopeSDK.calls.clear()
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = BotApplication(Settings(), self.directory / "online", OrderScopeSDK)
        self.addCleanup(app.close)
        key = app.login({"username": "TEST", "password": "synthetic", "remember": False})["account"]["id"]
        self.work = app.workspace(key)
        self.task(kind="resolve", identifiers=MRN)
        group = self.work.review.save_set({"mrns": MRN})
        self.cohort = self.work.review.cohort({"set_id": group["id"], "module": "eyeExport"})["id"]

    def task(self, **values):
        task = wait_workspace_task(self.work, self.work.review.start(values)["task_id"])
        self.assertEqual(task["status"], "completed", task["items"])
        return task["id"]

    def batch(self, scope):
        OrderScopeSDK.branches.clear()
        job = self.task(kind="eye_export", cohort_id=self.cohort, **scope)
        self.request = {"cohort_id": self.cohort, "task_id": job}

    def check_report(self, row, seq, binaries, scope):
        group = EXAMS[seq][0]
        if scope[f"order_{group}_text"]:
            self.assertEqual([item["fields"]["項目"] for item in row["details"]], ["detail-" + seq])
            self.assertEqual([item["text"] for item in row["texts"]], ["report-" + seq])
        else:
            self.assertFalse(row.get("details") or row.get("texts"))
        expected = [image(seq), pdf(seq)] if scope[f"order_{group}_files"] else []
        self.assertCountEqual(binaries, expected)

    def download(self, scope, *, narrow=False):
        request = dict(self.request, categories=scope) if narrow else self.request
        before = OrderScopeSDK.calls.copy(), OrderScopeSDK.branches.copy()
        with self.work.eye_export.download(request) as (path, _, missing):
            self.assertEqual(missing, 0)
            with ZipFile(path) as source:
                files = {name: source.read(name) for name in source.namelist()}
        self.assertEqual((OrderScopeSDK.calls, OrderScopeSDK.branches), before)
        index = json.loads(files["manifest.json"])
        self.assertEqual(index["schema"], "vghks-eye-export-v4")
        self.assertEqual(index["options"], {**scope, "contacts": False})
        patient = json.loads(files[index["patients"][0]["path"]])
        expected = [seq for seq, (group, _) in EXAMS.items() if group and
                    (scope[f"order_{group}_text"] or scope[f"order_{group}_files"])]
        self.assertCountEqual([row["sequence_no"] for row in patient["orders"]], expected)
        self.assertFalse(any(patient.get(k) for k in ("visits", "surgeries", "profile", "numeric_history",
                                                     "scans", "approvals")))
        counts = patient["counts"]
        for group in GROUPS:
            n = sum(EXAMS[seq][0] == group for seq in expected)
            self.assertEqual(counts.get(group + "_orders", 0), n)
            self.assertEqual(counts.get(group + "_reports", 0), n if scope[f"order_{group}_text"] else 0)
            self.assertEqual(counts.get(group + "_files", 0), 2 * n if scope[f"order_{group}_files"] else 0)
        paths = []
        for row in patient["orders"]:
            seq = row["sequence_no"]
            self.assertEqual((row["order_type"], row["name"]), EXAMS[seq])
            paths.extend(a["path"] for a in row["attachments"])
            self.check_report(row, seq, [files[a["path"]] for a in row["attachments"]], scope)
        self.assertCountEqual([path for path in files if "/files/" in path], paths)
        return files, patient["orders"]

    def restore(self, files, name):
        path = self.directory / (name + ".zip")
        with ZipFile(path, "w") as archive:
            for key, body in files.items():
                archive.writestr(key, body)
        directory = self.directory / name
        build_offline_database(path, directory, Settings())
        return directory

    def test_independent_switches_do_not_read_unselected_orders_or_files(self):
        for group in GROUPS:
            sequences = [seq for seq, (category, _) in EXAMS.items() if category == group]
            for part in ("text", "files"):
                with self.subTest(group=group, part=part):
                    scope = selected(group + "_" + part)
                    self.batch(scope)
                    # The second pass reuses the detail and report discovered in the first.
                    branches = ("detail", "report") if part == "text" else ("study", "pdf", "image")
                    self.assertCountEqual(OrderScopeSDK.branches, [(k, seq) for k in branches for seq in sequences])
                    self.download(scope)

    def test_mixed_scope_round_trip_through_offline_chart(self):
        scope = selected("oct_files", "visual_field_text", "fag_files", "fag_text")
        self.batch(scope)
        self.assertCountEqual(OrderScopeSDK.branches, [
            (method, seq) for seq, (group, _) in EXAMS.items() if group in {"oct", "visual_field", "fag"}
            for method in (("detail", "report") if group == "visual_field" else
                           ("detail", "report", "study", "image", "pdf"))])
        files, rows = self.download(scope)
        sdk = Mock(side_effect=AssertionError("offline attempted a hospital connection"))
        app = BotApplication(Settings(), self.restore(files, "offline"), sdk)
        self.addCleanup(app.close)
        key = app.registry.preference("last_account")
        app.offline(key)
        work = app.workspace(key)
        coverage = work.analysis.store.step(MRN, SCOPE_KEY)
        self.assertFalse(coverage["assessment"]["complete"] or coverage["payload"]["complete"])
        task, = work.review.db.task_summaries()
        context = {"review_task_id": task["id"], "mrn": MRN}
        history = work.review.history
        orders = history.read(dict(context, resource="orders"))
        self.assertFalse(orders["complete"])
        self.assertCountEqual([o["id"] for o in orders["data"]], [r["id"] for r in rows])
        for row in rows:
            result = history.read(dict(context, resource="order_report", reference=row["id"]))
            report = result["data"]
            binaries = [linked_file(work.analysis.store, MRN, a).read_bytes() for a in report["assets"]]
            self.check_report(report, row["sequence_no"], binaries, scope)
            self.assertEqual(result["complete"], row["name"] == "FAG")
        sdk.assert_not_called()

    def test_download_may_narrow_but_cannot_reenable_cached_content(self):
        self.batch(selected(*(group + "_" + part for group in GROUPS for part in ("text", "files"))))
        scope = selected("cornea_files", "fundus_text", "other_files", "other_text")
        self.batch(scope)
        self.assertEqual(OrderScopeSDK.branches, [])
        self.download(scope)
        self.download(selected("cornea_files", "other_text"), narrow=True)
        for extra in ("order_fundus_files", "order_cornea_text", "order_oct_text"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.download({**scope, extra: True}, narrow=True)

    def test_history_only_and_distinct_direct_orders_round_trip_without_navigation_refs(self):
        sdk = self.work.gateway.connection
        day, exam = "2025-01-01", "Microsonography"
        refs = [PdfAttachmentRef(MRN, f"//HFS01_1A0/EMRU/{MRN}/{seq}.pdf") for seq in ("41", "42")]
        orders = [ClinicalOrder(MRN, "", "O", exam, day, day, pdf_refs=(ref,)) for ref in refs]
        orders.extend(ClinicalOrder(MRN, "", "O", exam, day, day, pacs_ref=PacsStudyRef(MRN, code))
                      for code in ("PACS43", "PACS44"))
        orders.append(ClinicalOrder(MRN, "ABSENT", "E", exam, day, day,
                                    report_ref=OrderReportRef(MRN, "ABSENT", "E", "45")))
        with (patch.object(sdk.records, "get_visit_cases", return_value=[]),
              patch.object(sdk.orders, "get_order_history", return_value=orders)):
            self.batch(selected("oct_files", "oct_text"))
        with self.work.eye_export.download(self.request) as (path, _, missing), ZipFile(path) as source:
            self.assertEqual(missing, 0)
            files = {name: source.read(name) for name in source.namelist()}
        manifest = json.loads(files["manifest.json"])
        member, = manifest["patients"]
        patient = json.loads(files[member["path"]])
        self.assertEqual(patient["visits"], [])
        self.assertEqual(len(patient["orders"]), 5)
        direct = [o for o in patient["orders"] if not o["case_no"]]
        prefix = [MRN, "O", "", None, exam, day]
        # Existing online IDs and their stored attachment manifests remain usable.
        expected = {digest([*prefix, "", [r.file_path]]): pdf(Path(r.file_path).stem) for r in refs}
        expected.update({digest([*prefix, code, []]): image(code) for code in ("PACS43", "PACS44")})
        self.assertCountEqual([o["direct_digest"] for o in direct], expected)
        self.assertEqual(len({o["id"] for o in direct}), 4)
        for field in ("HFS01", "PACS43", "PACS44", "report_ref", "pacs_ref", "pdf_refs"):
            self.assertNotIn(field, json.dumps(patient))
        emergency, = [o for o in patient["orders"] if o["case_no"]]
        self.assertTrue(emergency["history_only"])
        self.assertNotIn("case", emergency)
        offline = Mock(side_effect=AssertionError("offline attempted a hospital connection"))
        app = BotApplication(Settings(), self.restore(files, "offline-direct"), offline)
        self.addCleanup(app.close)
        key = app.registry.preference("last_account")
        app.offline(key)
        work = app.workspace(key)
        self.assertEqual(work.analysis.store.step(MRN, "visits")["payload"], [])
        self.assertEqual(len(work.review.history._order_sources(MRN)), 5)
        for row in direct:
            report, _ = work.review.history._stored(MRN, "order_report", row["id"])
            asset, = report["assets"]
            self.assertEqual(linked_file(work.analysis.store, MRN, asset).read_bytes(), expected[row["direct_digest"]])
        offline.assert_not_called()

        direct[0]["direct_digest"] = direct[1]["direct_digest"]
        body = json.dumps(patient).encode()
        member.update(size=len(body), sha256=hashlib.sha256(body).hexdigest())
        with self.assertRaises(ValueError):
            self.restore({**files, member["path"]: body, "manifest.json": json.dumps(manifest).encode()}, "replaced")

    def test_import_rejects_report_or_files_outside_manifest(self):
        scope = selected("fag_text", "fag_files")
        self.batch(scope)
        files, _ = self.download(scope)
        for part in ("text", "files"):
            with self.subTest(part=part):
                # The patient data and every digest remain intact. Only the
                # manifest disagrees with what was included for this exam.
                manifest = json.loads(files["manifest.json"])
                manifest["options"]["order_fag_" + part] = False
                modified = {**files, "manifest.json": json.dumps(manifest).encode()}
                with self.assertRaises(ValueError):
                    self.restore(modified, "unauthorized-" + part)

        # A relabeled order must still match its verified name, even if the
        # patient JSON was repacked with a valid size and content checksum.
        manifest = json.loads(files["manifest.json"])
        row, = manifest["patients"]
        patient = json.loads(files[row["path"]])
        patient["orders"][0]["order_type"] = "other"
        body = json.dumps(patient).encode()
        row.update(size=len(body), sha256=hashlib.sha256(body).hexdigest())
        with self.assertRaises(ValueError):
            self.restore({**files, row["path"]: body, "manifest.json": json.dumps(manifest).encode()}, "relabeled")
