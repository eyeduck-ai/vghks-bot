"""Other departments and admissions in an otherwise ophthalmic portable chart."""
import hashlib
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from async_helpers import wait_workspace_task
from test_eye_order_scope import MRN, OrderScopeSDK, image, pdf
from vghks_sdk.core.errors import AccessReviewRequiredError
from vghks_sdk.models import ClinicalOrder, NumericReport, NumericTable, OrderReportRef, VisitCase

from vghks_bot.bot import BotApplication
from vghks_bot.eye_import import build_offline_database
from vghks_bot.eye_patient import OPTIONS, linked_file
from vghks_bot.glaucoma import _course
from vghks_bot.settings import Settings, today

TEXT, FILES = "order_non_eye_text", "order_non_eye_files"
NUMERIC, WARDS = "non_eye_numeric", "inpatient_visits"
EXTENDED = (TEXT, FILES, NUMERIC, WARDS)
VALUES = {"ONE": "0.71", "MED": "0.83", "CARD": "0.92"}
NON_EYE = {"711", "712", "713", "714"}


def only(*keys):
    return {**dict.fromkeys(OPTIONS, False), **dict.fromkeys(keys, True)}


def order(number, name, seq, kind="O"):
    return ClinicalOrder(MRN, number, kind, name, "2025-01-01", "2025-01-02", status="已執行",
                         report_ref=OrderReportRef(MRN, number, kind, seq))


class ExtendedSDK(OrderScopeSDK):
    calls, branches = [], []

    def visits(self, mrn):
        self.context = mrn
        self.calls.append((self.card, "index", mrn))
        # Same-day eye and medical clinics. Even an eye admission isn't an outpatient encounter.
        return [VisitCase(mrn, today() - timedelta(days=days), kind, number, department, name)
                for days, kind, number, department, name in (
                    (2, "O", "ONE", "70", "眼科"), (2, "O", "MED", "20", "內科"),
                    (4, "O", "CARD", "21", "心臟科"), (6, "A", "ADMIT", "20", "內科"),
                    (7, "A", "WARD", "70", "眼科"), (9, "E", "ER", "30", "急診"))]

    def numeric(self, case):
        self.calls.append((self.card, "numeric", case.case_no))
        row = (case.visit_date.isoformat(), VALUES[case.case_no], "HM")
        return NumericReport(case, (NumericTable("Va", ("日期", "OD", "OS"), (row,)),))

    def order_history(self, mrn, options, *, verified_cases=()):
        self.calls.append((self.card, "history", options.category))
        return [order("ADMIT", "CBC", "714", "A")]

    def case_orders(self, case):
        self.calls.append((self.card, "case", case.case_no))
        # The first row is not ophthalmic despite being ordered in the eye clinic.
        return {"ONE": [order("ONE", "HbA1c", "711"), order("ONE", "Microsonography", "101")],
                "MED": [order("MED", "Operation Report", "712")],
                "CARD": [order("CARD", "Electrocardiogram", "713")]}[case.case_no]


class ExtendedEyeTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = BotApplication(Settings(), self.folder / "source", ExtendedSDK)
        self.addCleanup(app.close)
        key = app.login({"username": "TEST", "password": "synthetic", "remember": False})["account"]["id"]
        self.work = app.workspace(key)
        self.sdk = self.work.gateway.connection
        review = self.work.review
        resolved = review.start({"kind": "resolve", "identifiers": MRN})
        self.assertEqual(wait_workspace_task(self.work, resolved["task_id"])["status"], "completed")
        group = review.save_set({"mrns": MRN})
        self.cohort = review.cohort({"set_id": group["id"], "module": "eyeExport"})["id"]

    def calls(self, method):
        return [args[-1] for _, kind, *args in self.sdk.calls if kind == method]

    def batch(self, *keys, status="completed"):
        self.sdk.calls.clear()
        self.sdk.branches.clear()
        scope = only(*keys) if keys else {}
        result = self.work.review.start({"kind": "eye_export", "cohort_id": self.cohort, **scope})
        task = wait_workspace_task(self.work, result["task_id"])
        self.assertEqual(task["status"], status, task["items"])
        self.request = {"cohort_id": self.cohort, "task_id": task["id"]}

    def download(self, *subset):
        args = dict(self.request, categories=only(*subset)) if subset else self.request
        before = self.sdk.calls.copy(), self.sdk.branches.copy()
        with self.work.eye_export.download(args) as (path, _, _), ZipFile(path) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        self.assertEqual((self.sdk.calls, self.sdk.branches), before)
        manifest = json.loads(files["manifest.json"])
        if subset:
            self.assertEqual(manifest["options"], {**only(*subset), "contacts": False})
        return files, json.loads(files[manifest["patients"][0]["path"]])

    def restore(self, files, name="offline"):
        path = self.folder / (name + ".zip")
        with ZipFile(path, "w") as archive:
            for filename, content in files.items():
                archive.writestr(filename, content)
        folder = self.folder / name
        build_offline_database(path, folder, Settings())
        return folder

    def offline(self, files, name="offline"):
        sdk = Mock(side_effect=AssertionError("unexpected offline SDK request"))
        app = BotApplication(Settings(), self.restore(files, name), sdk)
        self.addCleanup(sdk.assert_not_called)
        self.addCleanup(app.close)
        account = app.registry.preference("last_account")
        app.offline(account)
        work = app.workspace(account)
        task, = work.review.db.task_summaries()

        def read(resource, reference=""):
            return work.review.history.read({"review_task_id": task["id"], "mrn": MRN,
                                             "resource": resource, "reference": reference})["data"]

        return work, read

    def test_default_ignores_previously_cached_extensions(self):
        for key in (*EXTENDED, "inpatient_scans", "discharge_scans", "progress_scans"):
            self.assertIs(OPTIONS[key], False)
        self.batch(*EXTENDED)
        self.batch()
        files, patient = self.download()
        self.assertEqual([v["case_no"] for v in patient["visits"]], ["ONE"])
        self.assertEqual([o["name"] for o in patient["orders"]], ["Microsonography"])
        self.assertEqual(self.calls("numeric"), ["ONE"])
        self.assertEqual(self.calls("soap"), ["ONE"])
        self.assertFalse(any(seq in NON_EYE for _, seq in self.sdk.branches))
        self.assertFalse({pdf(seq) for seq in NON_EYE}.intersection(files.values()))
        for key in EXTENDED:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.download("soap", key)

    def test_independent_numeric_and_admission_scopes_never_fetch_soap(self):
        self.batch(WARDS)
        files, patient = self.download()
        self.assertFalse(self.calls("numeric") or self.calls("soap") or self.calls("case") or self.calls("history"))
        self.assertCountEqual([v["case_no"] for v in patient["visits"]], ["ADMIT", "WARD"])
        for visit in patient["visits"]:
            self.assertEqual(visit["case_type"], "A")
            self.assertTrue({"soap", "soap_structure", "soap_status", "numeric"}.isdisjoint(visit))
        _, read = self.offline(files, "admissions")
        visits = read("visits")
        self.assertCountEqual([v["case_no"] for v in visits], ["ADMIT", "WARD"])
        self.assertFalse(any(v["soap_available"] for v in visits))
        self.batch(NUMERIC)
        self.assertCountEqual(self.calls("numeric"), ["MED", "CARD"])
        self.assertFalse(self.calls("soap") or self.calls("case") or self.calls("history"))
        files, patient = self.download()
        self.assertCountEqual([v["case_no"] for v in patient["visits"]], ["MED", "CARD"])
        _, read = self.offline(files, "numeric")
        for visit in read("visits"):
            self.assertTrue(visit["numeric_available"])
            self.assertFalse(visit["soap_available"] or visit["orders_available"] or visit["scans_available"])
            value = read("case_numeric", visit["id"])["tables"][0]["rows"][0][1]
            self.assertEqual(value, VALUES[visit["case_no"]])

    def test_checked_empty_admissions_are_distinct_from_an_unqueried_patient(self):
        visits = [v for v in self.sdk.visits(MRN) if v.case_type != "A"]
        with patch.object(self.sdk.records, "get_visit_cases", return_value=visits):
            self.batch(WARDS)
        files, patient = self.download()
        self.assertTrue(patient["visits_checked_at"])
        self.assertEqual(patient["counts"]["inpatient_visits"], 0)
        _, read = self.offline(files, "empty-admissions")
        self.assertEqual(read("visits"), [])

    def test_report_only_then_files_only_with_inpatient_history_and_all_outpatient_indexes(self):
        self.batch(TEXT)
        self.assertCountEqual(self.calls("case"), ["ONE", "MED", "CARD"])
        self.assertCountEqual(self.calls("history"), ["*", "OR"])
        self.assertCountEqual(self.sdk.branches, [("report", seq) for seq in NON_EYE])
        self.assertFalse(self.calls("soap") or self.calls("numeric"))
        files, patient = self.download()
        self.assertFalse(patient["visits"] or any("/files/" in name for name in files))
        self.assertEqual({o["sequence_no"] for o in patient["orders"]}, NON_EYE)
        for row in patient["orders"]:
            self.assertEqual(row["order_type"], "non_eye")
            self.assertFalse(row["ophthalmic"] or row["attachments"])
            self.assertEqual(row["texts"][0]["text"], "report-" + row["sequence_no"])
        self.batch(FILES)
        self.assertCountEqual(self.sdk.branches, [(k, seq) for k in ("study", "pdf", "image") for seq in NON_EYE])
        self.assertFalse(self.calls("case") or self.calls("history") or self.calls("soap") or self.calls("numeric"))
        files, patient = self.download()
        self.assertEqual({o["sequence_no"] for o in patient["orders"]}, NON_EYE)
        for row in patient["orders"]:
            seq = row["sequence_no"]
            self.assertFalse(row.get("texts") or row.get("details"))
            self.assertCountEqual([files[a["path"]] for a in row["attachments"]], [pdf(seq), image(seq)])
        with self.assertRaises(ValueError):
            self.download(TEXT, FILES)

    def test_narrow_zip_and_offline_chart_separate_extended_sources_from_eye_tools(self):
        # Deliberately seed a non-eye SOAP in the shared cache.
        self.work.resources.soap(MRN, next(v for v in self.sdk.visits(MRN) if v.case_no == "MED"))
        history = [order("ADMIT", "CBC", "714", "A"), order("WARD", "DBR, free charge", "301", "A")]
        with patch.object(self.sdk.orders, "get_order_history", return_value=history):
            self.batch("soap", "numeric", "numeric_history", "order_oct_text", "order_oct_files", "order_other_text",
                       "order_other_files", *EXTENDED)
        self.assertEqual(self.calls("soap"), ["ONE"])
        subset, narrowed = self.download(NUMERIC, TEXT)
        self.assertFalse(any("/files/" in name for name in subset))
        self.assertCountEqual([v["case_no"] for v in narrowed["visits"]], ["MED", "CARD"])
        self.assertEqual({o["sequence_no"] for o in narrowed["orders"]}, NON_EYE)
        self.assertFalse(any(o["attachments"] for o in narrowed["orders"]))
        _, read = self.offline(subset, "narrowed")
        self.assertCountEqual([v["case_no"] for v in read("visits") if v["case_type"] == "O" and
                               read("case_numeric", v["id"])], ["MED", "CARD"])
        files, patient = self.download()
        self.assertEqual([v["case_no"] for v in patient["visits"] if "soap" in v], ["ONE"])
        work, read = self.offline(files)
        visits = read("visits")
        self.assertCountEqual([v["case_no"] for v in visits], ["ONE", "MED", "CARD", "ADMIT", "WARD"])
        self.assertEqual([v["case_no"] for v in work.analysis.store.records(MRN)], ["ONE"])
        expected = {row["id"]: row["sequence_no"] for row in patient["orders"]}
        self.assertCountEqual(expected.values(), NON_EYE | {"101", "301"})
        orders = read("orders")
        self.assertCountEqual([o["id"] for o in orders], expected.keys())
        for entry in orders:
            seq = expected[entry["id"]]
            report = read("order_report", entry["id"])
            self.assertEqual(report["texts"][0]["text"], "report-" + seq)
            self.assertCountEqual([linked_file(work.analysis.store, MRN, a).read_bytes() for a in report["assets"]],
                                  [image(seq), pdf(seq)])
        with work.retina.library.db() as db:
            raw = json.loads(db.execute("SELECT raw FROM subjects WHERE mrn=?", (MRN,)).fetchone()[0])
        self.assertEqual([v["visit"]["case_no"] for v in raw["visits"]], ["ONE"])
        self.assertEqual([o["name"] for o in raw["orders"]], ["Microsonography"])
        cataract = work.analysis.results({"cohort_id": work.review.tool_state()["modules"]["cataract"]["cohort_id"],
                                          "module": "cataract", "mrn": MRN})
        self.assertEqual(cataract["orders"], [])
        for view in (work.retina.library.read(MRN), _course(work, MRN), cataract):
            text = json.dumps(view)
            self.assertIn('"0.4"', text)  # The separate all-department numeric history is still available.
            self.assertIn(VALUES["ONE"], text)
            self.assertNotIn(VALUES["MED"], text)
            self.assertNotIn(VALUES["CARD"], text)
            self.assertNotIn("Operation Report", text)

    def test_shared_cataract_orders_keep_online_and_portable_scopes_separate(self):
        history = [order("ONE", "DBR, free charge", "601"), order("MED", "DBR, free charge", "602"),
                   order("WARD", "DBR, free charge", "603", "A")]
        with patch.object(self.sdk.orders, "get_order_history", return_value=history):
            self.batch("order_other_text", "order_other_files", NUMERIC, WARDS)
        before = self.sdk.calls.copy(), self.sdk.branches.copy()
        online = self.work.analysis.cataract_orders(MRN)
        self.assertCountEqual([row["case_no"] for row in online], ["ONE", "MED", "WARD"])
        self.assertTrue(all(row["report_complete"] for row in online))
        self.assertEqual((self.sdk.calls, self.sdk.branches), before)

        files, _ = self.download()
        work, read = self.offline(files)
        self.assertCountEqual([row["case_no"] for row in read("orders")], ["ONE", "MED", "WARD"])
        portable, = work.analysis.cataract_orders(MRN)
        self.assertEqual(portable["case_no"], "ONE")
        self.assertTrue(portable["report_complete"])
        for row in online:
            if row["case_no"] != "ONE":
                with self.assertRaises(ValueError):
                    work.review.history.order(MRN, row["id"], cataract=True)

    def test_access_denied_excludes_even_cached_patient_content(self):
        self.batch(NUMERIC, WARDS)
        with patch.object(self.sdk.orders, "get_order_report", side_effect=AccessReviewRequiredError("denied")) as denied:
            self.batch(*EXTENDED, status="partial")
            denied.assert_called_once()
        files, patient = self.download()
        self.assertEqual(patient["status"], "forbidden")
        self.assertFalse(patient["orders"] or patient["visits"] or any("/files/" in k for k in files))

    def test_unverified_admission_report_is_not_requested(self):
        history = [order("BAD", "CBC", "719", "A"), order("ADMIT", " ", "720", "A")]
        with patch.object(self.sdk.orders, "get_order_history", return_value=history):
            self.batch(TEXT, FILES, status="partial")
        self.assertFalse({"719", "720"}.intersection(seq for _, seq in self.sdk.branches))
        _, patient = self.download()
        self.assertNotIn("BAD", [o["case_no"] for o in patient["orders"]])

    def test_import_rejects_hidden_scope_and_forged_visit_data(self):
        self.batch("soap", "numeric", *EXTENDED)
        files, _ = self.download()
        for key in EXTENDED:
            with self.subTest(key=key):
                manifest = json.loads(files["manifest.json"])
                manifest["options"][key] = False
                with self.assertRaises(ValueError):
                    self.restore({**files, "manifest.json": json.dumps(manifest).encode()}, key)
        for case, change in (("MED", {"soap": "extra", "soap_status": "ready"}),
                             ("ADMIT", {"numeric": {"status": "empty", "tables": []}}),
                             ("WARD", {"case_type": "E"})):
            with self.subTest(case=case):
                manifest = json.loads(files["manifest.json"])
                row, = manifest["patients"]
                patient = json.loads(files[row["path"]])
                next(v for v in patient["visits"] if v["case_no"] == case).update(change)
                body = json.dumps(patient).encode()
                row.update(size=len(body), sha256=hashlib.sha256(body).hexdigest())
                with self.assertRaises(ValueError):
                    self.restore({**files, row["path"]: body, "manifest.json": json.dumps(manifest).encode()}, case)
