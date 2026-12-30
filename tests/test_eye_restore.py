"""Synthetic chart identities, report ownership and offline tool projections."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from vghks_bot.analysis_fetch import order_identity
from vghks_bot.bot import BotApplication
from vghks_bot.bot_store import Registry
from vghks_bot.database_format import manifest
from vghks_bot.eye_patient import OPTIONS, linked_file
from vghks_bot.eye_restore import restore_patient
from vghks_bot.glaucoma import _course
from vghks_bot.settings import Settings

MRN, SOURCE = "000001", "OLD001"
DAY, AT = "2024-01-28", "2024-02-07T10:11:00+08:00"
PDF = b"%PDF-1.4\nsynthetic\n%%EOF"
SHA = hashlib.sha256(PDF).hexdigest()
FILE = {"sha256": SHA, "size": len(PDF), "mime": "application/pdf", "path": "patients/0001/files/" + SHA + ".pdf"}


def patient():
    case = {"lookup_mrn": MRN, "mrn": SOURCE, "case_type": "O", "case_no": "ONE", "visit_date": DAY,
            "section_code": "70", "section_name": "眼科", "doctor_name": "測試", "index": 1}
    tables = [{"title": "Va", "headers": ["日期", "OD", "OS"], "rows": [[DAY, "0.5", "0.7"]]}]
    visit = {**case, "soap": "合成門診 https://private.invalid/test", "soap_status": "ready", "soap_saved_at": AT,
             "soap_structure": {"orders": [], "medications": [], "scanned_pdf_refs": [{"url": "secret"}]},
             "numeric": {"tables": tables, "status": "ready", "saved_at": AT}}
    orders = []
    for index, name in enumerate(("DBR, free charge", "Microsonography"), 1):
        order = {"mrn": SOURCE, "case_type": "O", "case_no": "ONE", "name": name, "ophthalmic": True,
                 "sequence_no": str(index), "case": dict(case), "order_date": DAY, "execution_date": DAY,
                 "status": "", "report_status": "ready", "report_saved_at": AT, "attachments": [FILE],
                 "texts": [{"fields": {"病歷號": SOURCE, "就診號": "ONE"}, "text": "合成文字"}]}
        order["id"] = order_identity({**order, "report_ref": {"sequence_no": str(index)}})
        orders.append(order)
    return {"mrn": MRN, "status": "ready", "profile": {"mrn": MRN, "name": "合成姓名", "mobile_phone": "隱私"},
            "visits": [visit], "visits_checked_at": AT, "numeric_history": {"saved_at": AT, "tables": tables},
            "orders": orders, "orders_checked_at": AT, "counts": {"order_queries": 2, "order_queries_done": 2},
            "surgeries": [{"procedure": "Trabeculectomy OD", "surgery_date": DAY, "category": "ophthalmology",
                           "titles": [], "surgery_record_available": True, "attachments": [FILE]}],
            "surgery_checked_at": AT, "issues": []}


class EyeRestoreTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        manifest(Path(directory), create=True)
        registry = Registry(Path(directory) / "accounts.sqlite3")
        registry.preference("eye_offline", True)
        key = registry.save("offline", "合成", "高榮", "", False)["id"]
        app = BotApplication(Settings(), Path(directory), lambda *_: self.fail("離線不得開啟 SDK"))
        self.addCleanup(app.close)
        app.offline(key)
        self.work = app.workspace(key)
        self.store = self.work.analysis.store

    def restore(self, data, **options):
        return restore_patient(self.work, data, lambda ref: PDF, options={**OPTIONS, **options})

    def test_same_patient_sources_across_all_views(self):
        data = patient()
        key, = self.restore(data)
        review = self.work.review
        self.assertNotIn("mobile_phone", review.db.get("profile", MRN))
        record = self.store.library.get_record(key, include_versions=False)
        self.assertEqual((record["mrn"], record["source_mrn"], record["updated_at"]), (MRN, SOURCE, AT))
        self.assertNotIn("private.invalid", record["soap"])
        self.assertNotIn("scanned_pdf_refs", record["soap_structure"])
        self.assertEqual(review.read_numeric({"mrn": MRN, "record_id": key})["updated_at"], AT)
        self.assertEqual(self.work.analysis.cataract_soap(MRN)["record"]["id"], key)
        order, = self.work.analysis.cataract_orders(MRN)
        self.assertTrue(order["report_complete"])
        self.assertEqual(order["id"], data["orders"][0]["id"])
        for item in data["orders"]:
            report, saved = review.history._stored(MRN, "order_report", item["id"])
            self.assertEqual(saved, AT)
            asset, = report["assets"]
            self.assertEqual(linked_file(self.store, MRN, asset).read_bytes(), PDF)
            self.assertIsNone(linked_file(self.store, SOURCE, asset))
        self.assertNotIn("report_ref", json.dumps(self.store.step(MRN, "orders-history:*")))
        self.assertFalse(self.store.step(MRN, "orders-history:*")["assessment"]["complete"])
        self.assertIsNone(self.work.resources.cached_surgery_index(MRN, all_surgeries=True))
        day, = _course(self.work, MRN)["dates"]
        self.assertEqual(day["reports"][0]["images"][0]["digest"], SHA)
        self.assertEqual(day["events"][0]["kind"], "trabeculectomy")
        retina = self.work.retina.library
        view = retina.read(MRN)
        self.assertTrue(view["dates"][0]["acuity"])
        self.assertEqual([r["name"] for r in view["dates"][0]["reports"]], ["Microsonography"])
        self.assertTrue(any(record["attachments"] for record in view["records"] if record["type"] == "手術紀錄"))
        self.assertEqual(retina.blob(MRN, SHA)[0], PDF)
        with self.assertRaises(ValueError):
            retina.blob(SOURCE, SHA)

    def test_original_v1_and_text_only_are_not_full_report_coverage(self):
        data = patient()
        data["visits"][0].pop("lookup_mrn")
        for order in data["orders"]:
            del order["case"]
            order["attachments"] = []
        self.restore(data, **{key: False for key in OPTIONS if key.startswith("order_") and key.endswith("_files")})
        order, = self.work.analysis.cataract_orders(MRN)
        self.assertTrue(order["report_loaded"])
        self.assertFalse(order["report_complete"])
        self.assertEqual(order["status"], "partial")
        self.assertTrue(self.work.retina.library.read(MRN)["partial"])

    def test_legacy_mrn_needs_each_encounter_even_when_an_eye_visit_is_already_known(self):
        data = patient()
        # The same old MRN appears in the outpatient list and on two other
        # orders. Only the orders provide the corresponding encounter proofs.
        for number, kind in (("TWO", "A"), ("THREE", "E")):
            original = data["orders"][0]
            case = dict(original["case"], case_type=kind, case_no=number, section_code="20", section_name="內科")
            order = dict(original, case=case, case_type=kind, case_no=number, texts=[])
            order["id"] = order_identity({**order, "report_ref": {"sequence_no": order["sequence_no"]}})
            data["orders"].append(order)
        self.restore(data)
        for row in data["orders"]:
            saved, = self.work.review.history.order(MRN, row["id"])
            self.assertEqual((saved["mrn"], saved["case_no"]), (SOURCE, row["case_no"]))
        self.assertEqual([row["case_no"] for row in self.work.analysis.cataract_orders(MRN)], ["ONE"])

    def test_reject_unverified_contexts_and_nested_identifiers(self):
        for change in (
            lambda p: p.update(status="forbidden"),
            lambda p: p["profile"].update(mrn=SOURCE),
            lambda p: p["visits"][0].update(lookup_mrn=SOURCE),
            lambda p: p["orders"][0]["case"].update(visit_date="2024-02-01"),
            lambda p: p["orders"][0].update(sequence_no="2"),
            lambda p: p["orders"][0]["texts"][0]["fields"].update(病歷號="000002"),
            lambda p: p["orders"][0]["texts"][0]["fields"].update(就診號="TWO"),
            lambda p: p["surgeries"][0].update(category="other"),
            lambda p: p["orders"][0].update(attachments=[{**FILE, "mime": "image/png"}]),
        ):
            data = patient()
            change(data)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.restore(data)
            self.assertFalse(self.store.records(MRN))
            self.assertFalse(self.work.retina.library.contains(MRN))
