"""Verified local glaucoma projections over synthetic shared clinical resources."""
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from async_helpers import HOLD_TIMEOUT, wait_event, wait_until
from bot_http import serve_bot
from vghks_sdk.models import (
    BinaryAsset,
    ClinicalOrder,
    NumericHistoryReport,
    NumericReport,
    NumericTable,
    SoapMedication,
    SoapRecord,
)

from vghks_bot.analysis_fetch import clean, order_identity
from vghks_bot.bot import BotApplication
from vghks_bot.glaucoma import asset, handle
from vghks_bot.report_cache import order_revision
from vghks_bot.review import case_key
from vghks_bot.selftest_biometry import synthetic_biometry_pdf
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings, timestamp

MRN, OTHER = "TEST001", "TEST002"
VF = "Visual field octopus (Hunphrey)"
OCT, COLOR = "Microsonography", "Fundus Color Photo Picture, eac"


class GlaucomaTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.app = BotApplication(Settings(), Path(temp), BotSyntheticSDK)
        self.addCleanup(self.app.close)
        self.work = self.login("TEST")
        self.store = self.work.analysis.store
        self.sdk = self.work.gateway.connection.records
        self.resources = self.work.resources
        cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.work.account_id,
                                                 "name": "合成青光眼清單", "mrns": f"{MRN} {OTHER}"})
        self.scope = {"cohort_id": cohort["id"], "mrn": MRN}
        self.cases = {case.case_no: case for case in self.work.review.cases(MRN)[0]}
        self.day = self.cases["ONE"].visit_date.isoformat()
        self.execution = self.cases["EMPTY"].visit_date.isoformat()
        self.orders = []

    def login(self, username):
        account = self.app.login({"username": username, "password": "synthetic"})["account"]
        return self.app.workspace(account["id"])

    def read(self):
        return handle(self.work, "read", self.scope)

    def soap(self, number, name, route):
        case = self.cases[number]
        row = SoapMedication(name, "1", "DROP", route, "BID", "28", "1", prescription_type="regular")
        record = SoapRecord(case, (f"合成病歷 {number} {name}",), medications=(row,), present_sections=("MEDICATIONS",))
        with patch.object(self.sdk, "get_soap", return_value=record):
            saved = self.resources.soap(MRN, case, force=True).value["record"]
        return {**self.scope, "visit_id": case_key(case), "updated_at": saved["updated_at"]}

    def order(self, name, **changes):
        order = clean(ClinicalOrder(MRN, "ONE", "O", name, self.day, self.execution + " 08:15", status="完成"))
        order.update(changes)
        self.orders.append(order)
        self.store.save_step(MRN, "orders-history:*", "order_index", self.orders, self.work.username)
        return order

    def image(self, label, mrn=MRN):
        data = BinaryAsset(b"\xff\xd8\xffsynthetic-" + label.encode(), "image/jpeg")
        return self.store.save_asset(mrn, "history-asset:" + label, data, self.work.username)

    def report(self, order, images, *, fields=None, text="", source="history-order:", status="complete"):
        key = order_identity(order)
        self.store.save_step(MRN, source + key, "history_order", {
            "status": status, "order_revision": order_revision([order]), "assets": images,
            "texts": [{"text": text, "fields": fields or {}}],
        }, self.work.username)
        return {**self.scope, "context": self.app.context_token, "report_id": key, "id": images[0]["digest"]}

    def test_same_day_visits_keep_their_soap_and_drugs_separate_and_require_current_version(self):
        morning = self.soap("ONE", "Azopt", "OD")
        afternoon = self.soap("TWO", "Cosopt", "OS")
        internal = self.soap("OTHER", "Azarga", "OU")
        view = self.read()
        day, = view["dates"]
        self.assertEqual(day["date"], self.day)
        self.assertEqual({v["id"] for v in day["visits"]}, {morning["visit_id"], afternoon["visit_id"]})
        self.assertNotIn("合成病歷", str(view))
        self.assertEqual([(m["visit_id"], m["drug"], m["eye"]) for m in view["medications"]],
                         [(morning["visit_id"], "Azopt", "OD"), (afternoon["visit_id"], "Cosopt", "OS")])
        self.assertIn("ONE Azopt", handle(self.work, "soap", morning)["soap"])
        self.assertIn("TWO Cosopt", handle(self.work, "soap", afternoon)["soap"])
        self.soap("ONE", "Combigan", "OU")
        for invalid in (morning, internal, {**afternoon, "mrn": OTHER}):
            with self.assertRaises(ValueError):
                handle(self.work, "soap", invalid)
        self.assertNotIn("Azopt", str(self.read()["medications"]))

    def save_event(self, view, change, **scope):
        return handle(self.work, "save", {**self.scope, **scope,
                                          "manual_version": view["manual_version"], "change": change})

    def test_manual_drugs_and_procedures_are_separate_from_source_rows(self):
        soap = self.soap("ONE", "Azopt", "OD")
        initial = self.read()
        self.assertTrue(initial["can_edit"])
        products = {m["drug"]: m for m in initial["manual_drugs"]}
        self.assertTrue(products["Acetazolamide"]["oral"])
        self.assertEqual(products["Azarga"]["mechanisms"], ["beta", "cai"])
        queue = self.work.analysis.glaucoma_queue
        before = queue.status(self.scope)["members"][0]
        self.app.offline(self.work.account_id)
        BotSyntheticSDK.calls.clear()
        request = {"type": "medication", "date": self.day, "drug": "azarga", "eye": "OS",
                   "frequency": "BID", "source": "order", "visit_id": soap["visit_id"], "mechanisms": ["alpha"]}
        changed = self.save_event(initial, request)
        self.assertNotEqual(before["data_revision"], queue.status(self.scope)["members"][0]["data_revision"])
        self.assertEqual(changed, self.read())
        manual, = [row for row in changed["medications"] if row.get("manual")]
        self.assertEqual((manual["drug"], manual["eye"], manual["source"], manual["visit_id"]),
                         ("Azarga", "OS", "manual", ""))
        self.assertEqual(manual["mechanisms"], ["beta", "cai"])
        self.assertEqual(manual["row_index"], manual["id"])
        with self.assertRaisesRegex(ValueError, "已變更"):
            self.save_event(initial, request)
        with self.assertRaisesRegex(ValueError, "找不到手動事件"):
            self.save_event(changed, {"type": "delete", "id": soap["visit_id"]})
        edited = self.save_event(changed, {**request, "id": manual["id"], "drug": "Isobide", "oral": True,
                                          "mechanisms": ["other"], "date": "2024-02-28", "end": "2024-02-29"})
        oral, = [row for row in edited["medications"] if row.get("manual")]
        self.assertEqual(oral["mechanisms"], ["hyperosmotic"])
        self.assertEqual((oral["drug"], oral["eye"], oral["id"], oral["end"]),
                         ("Isobide", "", manual["id"], "2024-02-29"))
        added = self.save_event(edited, {"type": "surgery", "kind": "other", "label": "合成手術",
                                         "date": oral["date"], "detail": "手動備註", "eye": "OD"})
        extra = next(day for day in added["dates"] if day["date"] == oral["date"])
        self.assertFalse(extra["visits"])
        event, = extra["events"]
        self.assertTrue(event["manual"])
        self.assertEqual((event["label"], event["detail"]), ("合成手術", "手動備註"))
        moved = self.save_event(added, {**event, "date": self.day, "kind": "trabeculectomy"})
        undone = self.save_event(moved, {"type": "delete", "id": oral["id"]})
        day, = undone["dates"]
        self.assertEqual(day["events"][0]["label"], "Trabeculectomy")
        restored = self.save_event(undone, {"type": "delete", "id": event["id"]})
        self.assertNotEqual(restored["manual_version"], initial["manual_version"])
        self.assertEqual(restored["medications"], initial["medications"])
        self.assertEqual(restored["dates"], initial["dates"])
        self.assertIn("Azopt", handle(self.work, "soap", soap)["soap"])
        self.assertEqual(BotSyntheticSDK.calls, [])

    def test_manual_event_revision_checks_patient_database_cohort_and_cache_clearing(self):
        initial = self.read()
        change = {"type": "medication", "date": self.day, "drug": "Mannitol"}
        with self.assertRaisesRegex(ValueError, "已變更"):
            self.save_event(initial, change, mrn=OTHER)
        self.app.context_token = "changed"
        with self.assertRaisesRegex(ValueError, "已變更"):
            self.save_event(initial, change)
        saved = self.save_event(self.read(), change)
        self.assertEqual(saved["medications"][0]["eye"], "")
        second = self.work.analysis.save_cohort({"source": "manual", "account_id": self.work.account_id,
                                                 "name": "另份清單", "mrns": MRN})
        same = handle(self.work, "read", {"cohort_id": second["id"], "mrn": MRN})
        self.assertEqual(same["medications"], saved["medications"])
        with self.assertRaisesRegex(ValueError, "已變更"):
            self.save_event(same, change)
        cohort = self.store.document("analysis_cohorts", self.scope["cohort_id"])
        # The queue rewrites the same cohort while the doctor is typing.
        self.store.save_document("analysis_cohorts", {**cohort, "glaucoma_queue": {"state": "completed"}})
        self.assertEqual(self.read()["manual_version"], saved["manual_version"])
        self.work.analysis.save_cohort({"id": cohort["id"], "name": "移除", "remove_mrns": [MRN]})
        with self.assertRaisesRegex(ValueError, "不在"):
            self.save_event(saved, change)
        self.store.save_document("analysis_cohorts", {**cohort, "updated_at": timestamp()})
        with self.assertRaisesRegex(ValueError, "已變更"):
            self.save_event(saved, change)
        current = self.read()
        service = self.work.library_data
        request = {"mrns": [MRN], "categories": ["analysis"]}
        service.delete({**request, "fingerprint": service.preview(request)["fingerprint"]})
        self.assertEqual(self.read()["medications"], saved["medications"])
        with self.assertRaisesRegex(ValueError, "已變更"):
            self.save_event(current, change)
        self.assertFalse(handle(self.work, "read", {**self.scope, "mrn": OTHER})["medications"])
        other = self.login("OTHER")
        group = other.analysis.save_cohort({"source": "manual", "account_id": other.account_id,
                                            "name": "同號異帳號", "mrns": MRN})
        scope = {"cohort_id": group["id"], "mrn": MRN}
        self.assertFalse(handle(other, "read", scope)["medications"])
        with self.assertRaisesRegex(ValueError, "已變更"):
            handle(other, "save", {**scope, "change": change, "manual_version": initial["manual_version"]})

    def test_manual_hyperosmotic_never_splits_by_eye(self):
        view = self.read()
        for label, drug in [("Anol Inj 20% 100ml(Mannitol)", "Mannitol"), ("自填", "自填")]:
            view = self.save_event(view, {"type": "medication", "drug": label, "eye": "OS", "date": self.day,
                                          "mechanisms": ["other" if label != drug else "hyperosmotic"]})
            item, = [m for m in view["medications"] if m["drug"] == drug]
            self.assertEqual((item["eye"], item["mechanisms"], item["oral"]), ("", ["hyperosmotic"], False))

    def test_manual_validation_and_read_only_do_not_write(self):
        original = self.read()
        drug = {"type": "medication", "date": self.day, "drug": "自填"}
        for invalid in (None, {"type": "delete"}, {"drug": ""}, {"eye": "R"}, {"date": "2025-02-29"},
                        {"end": "0001-01-01"}, {"mechanisms": ["beta", "beta"]}, {"mechanisms": ["test"]},
                        {"mechanisms": ["hyperosmotic", "other"]},
                        {"mechanisms": [{}]}, {"oral": 1}, {"frequency": "x" * 41}, {"detail": "a" * 501},
                        {"type": "surgery", "kind": "other", "label": " "}, {"type": "surgery", "kind": "bad"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.save_event(original, {**drug, **invalid} if invalid else invalid)
        self.assertEqual(self.read(), original)
        self.app.read_only = True
        self.assertFalse(self.read()["can_edit"])
        with self.assertRaisesRegex(ValueError, "無法編輯"):
            self.save_event(original, drug)
        self.app.read_only = False
        self.app.logout(self.work.account_id)
        with self.assertRaisesRegex(ValueError, "無法編輯"):
            self.save_event(original, drug)

    def test_changed_visit_selector_rejects_both_saved_soap_and_single_case_numeric(self):
        params = self.soap("ONE", "Azopt", "OD")
        self.resources.case_numeric(MRN, self.cases["ONE"])
        self.assertTrue(self.read()["dates"][0]["measurements"])
        case = replace(self.cases["ONE"], detail_params={"dbSource": "archive"})
        self.assertEqual(case_key(case), params["visit_id"])
        with patch.object(self.sdk, "get_visit_cases", return_value=[case]):
            self.resources.visits(MRN, force=True)
        self.assertEqual(self.read()["dates"], [])
        with self.assertRaises(ValueError):
            handle(self.work, "soap", params)

    def test_shared_history_reuses_old_case_keeps_rechecks_and_skips_undated_rows(self):
        case = self.cases["ONE"]
        self.soap("ONE", "Azopt", "OD")
        va = NumericTable("Va", ("日期", "OD", "OS"), ((self.day, "0.4", "HM"),))
        history = NumericHistoryReport(MRN, (va,
            NumericTable("IOP-pneumo", ("日期", "OD", "OS"), ((self.day, "18", "16"), ("", "99", "99"))),
            NumericTable("IOP", ("日期", "OD"), ((self.day, "21"),)),
            NumericTable("CCT", ("日期", "OD"), ((self.day, "567"),))))
        single = NumericReport(case, (va, NumericTable("IOP-recheck", ("OD",), (("16",), ("16",), ("15",)))))
        with patch.object(self.sdk, "get_numeric_history", return_value=history), \
                patch.object(self.sdk, "get_numeric_report", return_value=single):
            self.resources.numeric_history(MRN)
            self.resources.case_numeric(MRN, case)
        later = (datetime.fromisoformat(timestamp()) + timedelta(seconds=65)).isoformat()
        BotSyntheticSDK.calls.clear()
        with patch("vghks_bot.library.timestamp", return_value=later):
            self.assertEqual(self.resources.case_numeric(MRN, case).source, "cache")
            self.assertEqual(self.resources.soap(MRN, case, require_medications=True).source, "cache")
            view = self.read()
        self.assertEqual(BotSyntheticSDK.calls, [])
        self.assertTrue(any("缺日期" in message for message in view["issues"]))
        day, = view["dates"]
        self.assertCountEqual([(m["exam"], m["side"], m["raw"]) for m in day["measurements"]], [
            ("Va", "OD", "0.4"), ("Va", "OS", "HM"), ("IOP-pneumo", "OD", "18"),
            ("IOP-pneumo", "OS", "16"), ("IOP", "OD", "21"), ("IOP-recheck", "OD", "16"),
            ("IOP-recheck", "OD", "16"), ("IOP-recheck", "OD", "15"),
        ])

    def test_qualified_measurements_keep_raw_values_and_explicit_glasses_only(self):
        va = NumericTable("Va", ("日期", "OD", "OS"), (
            (self.day, "0.75 c glasses", "CF/30cm c glasses"),
            (self.day, "20/40 C GLASSES", "20/0"),
            (self.day, "HM", "<0.3"),
        ))
        pressure = NumericTable("IOP-pneumo", ("日期", "OD", "OS"), ((self.day, "16.5 mmHg", "19mm Hg"),))
        unrelated = NumericTable("KM", ("日期", "KM", "OD", "OS"), ((self.day, "a", "b"),),
                                 header_rows=(("日期", "KM"), ("OD", "OS")),
                                 column_paths=(("日期",), ("KM", "OD"), ("KM", "OS")),
                                 parsing_issues=("NUMERIC_HEADER_SPAN_MISMATCH",))
        case = self.cases["ONE"]
        history = NumericHistoryReport(MRN, (va, pressure, unrelated))
        single = NumericReport(case, (va, pressure, NumericTable("VAcC", ("OD",), (("6/12",),)),
                                      NumericTable("IOP", ("OD", "OS", "單位"), (("16 mmHg", "17", "kPa"),))))
        with patch.object(self.sdk, "get_numeric_history", return_value=history), \
                patch.object(self.sdk, "get_numeric_report", return_value=single):
            acquired = self.resources.numeric_history(MRN)
            self.resources.case_numeric(MRN, case)
        self.assertFalse(acquired.assessment["complete"])
        view = self.read()
        self.assertEqual(view["issues"], [])
        day, = view["dates"]
        self.assertCountEqual([(m["exam"], m["raw"], m["value"], m.get("correction"))
                               for m in day["measurements"]], [
            ("Va", "0.75 c glasses", 0.75, "glasses"), ("Va", "CF/30cm c glasses", None, "glasses"),
            ("Va", "20/40 C GLASSES", 0.5, "glasses"), ("Va", "20/0", None, None),
            ("Va", "HM", None, None), ("Va", "<0.3", None, None),
            ("IOP-pneumo", "16.5 mmHg", 16.5, None), ("IOP-pneumo", "19mm Hg", 19, None),
            ("VAcC", "6/12", 0.5, None), ("IOP", "16 mmHg", None, None), ("IOP", "17", None, None),
        ])
        self.assertFalse(self.store.step(MRN, "numeric-history")["assessment"]["complete"])

    def test_future_numeric_rows_are_not_relabelled_with_visit_date(self):
        history = NumericHistoryReport(MRN, (NumericTable("Va", ("日期", "OD"), (("2099-10-01", "0.5"),)),))
        with patch.object(self.sdk, "get_numeric_history", return_value=history):
            self.resources.numeric_history(MRN)
        view = self.read()
        self.assertEqual(view["dates"], [])
        self.assertTrue(any("晚於今天" in i for i in view["issues"]))

    def test_verified_eye_orders_by_execution_day_and_no_fallback_to_order_day(self):
        self.report(self.order(VF), [self.image("vf")], fields={"眼別": "OD"}, source="collected-order:")
        self.report(self.order(OCT), [self.image("oct")], fields={"眼別": "OD"})
        self.report(self.order(COLOR), [self.image("photo")], text="Eye: OS")
        self.order("Visual field octopus (Humphrey)")
        self.order(OCT, case_no="TWO", execution_date="")
        self.order(VF, case_no="TWO", execution_date="2099-01-01")
        self.order(COLOR, case_no="TWO", status="未執行")
        for case in ("OTHER", "UNKNOWN"):
            self.report(self.order(VF, case_no=case), [self.image(case)])
        for foreign in ({"mrn": OTHER},
                        {"case_no": "WARD", "detail_ref": {"mrn": MRN, "case_no": "WRONG", "case_type": "A"}},
                        {"case_no": "OLD", "detail_ref": {"mrn": OTHER, "case_no": "OLD", "case_type": "O"}}):
            self.order(VF, **foreign)
        self.order("FAG")
        view = self.read()
        day, = view["dates"]
        self.assertEqual(day["date"], self.execution)
        self.assertTrue(any("執行日" in message for message in view["issues"]))
        self.assertCountEqual([r["kind"] for r in day["reports"]], ["vf"] * 4 + ["oct", "color"])
        for row in day["reports"]:
            self.assertEqual(row["time"], "08:15")
            if row["name"].endswith("(Humphrey)"):
                self.assertFalse(row["complete"])
                continue
            self.assertTrue(row["complete"])
            self.assertEqual(set(row["images"][0]), {"digest", "mime"})

    def test_vf_keeps_all_unique_attachments_in_source_order_without_side_metadata(self):
        first = {**self.image("1"), "eye": "OD"}
        second = {**self.image("2"), "laterality": "OS"}
        self.report(self.order(VF + " OD"), [first, second, first], fields={"眼別": "OD"},
                    text="合成檢查\nLaterality: OS", source="collected-order:")
        report, = self.read()["dates"][0]["reports"]
        self.assertEqual(report["kind"], "vf")
        self.assertEqual(report["images"], [{"digest": row["digest"], "mime": row["mime"]} for row in (first, second)])
        self.assertIn("Laterality: OS", report["text"])
        self.assertIn("眼別　OD", report["text"])

    def test_vf_partial_study_preserves_available_image(self):
        image = self.image("1")
        self.report(self.order(VF + " OD"), [image], source="collected-order:", status="partial")
        report, = self.read()["dates"][0]["reports"]
        self.assertFalse(report["complete"])
        self.assertEqual(report["images"], [{"digest": image["digest"], "mime": image["mime"]}])

    def test_changed_execution_cannot_reuse_a_previous_composition_or_its_attachment(self):
        order = self.order(VF)
        params = self.report(order, [self.image("old")], text="先前報告")
        self.assertTrue(asset(self.work, params)[0].is_file())
        order["execution_date"] = self.execution + " 14:30"
        self.store.save_step(MRN, "orders-history:*", "order_index", self.orders, self.work.username)
        row, = self.read()["dates"][0]["reports"]
        self.assertEqual((row["time"], row["complete"], row["text"], row["images"]),
                         ("14:30", False, "", []))
        with self.assertRaises(ValueError):
            asset(self.work, params)

    def test_pdf_preview_leaves_the_complete_attachment_unchanged(self):
        content = synthetic_biometry_pdf("23.01", "24.02")
        saved = self.store.save_asset(MRN, "history-asset:pdf", BinaryAsset(content, "application/pdf"),
                                      self.work.username)
        params = self.report(self.order(VF), [saved])
        endpoint = f"/api/accounts/{self.work.account_id}/analysis/asset?glaucoma=1&"
        url = endpoint + urlencode(params)
        with serve_bot(self.app, database_context=True) as client:
            self.assertEqual(client.request(url + "&preview=1", auth=False)[0], 401)
            foreign = endpoint + urlencode({**params, "mrn": OTHER, "preview": "1"})
            self.assertEqual(client.request(foreign)[0], 404)
            status, headers, preview = client.request(url + "&preview=1")
            self.assertEqual((status, headers["Content-Type"]), (200, "image/png"))
            self.assertTrue(preview.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(client.read(url + "&page=1"), (200, preview))
            self.assertEqual(client.request(url + "&page=3")[0], 400)
            status, headers, original = client.request(url)
            self.assertEqual((status, headers["Content-Type"]), (200, "application/pdf"))
            self.assertEqual(original, content)

    def test_attachment_requires_current_database_patient_report_and_content(self):
        valid = self.report(self.order(VF), [self.image("one")])
        oct_file = self.report(self.order(OCT), [self.image("two")])
        foreign = self.report(self.order(COLOR), [self.image("other", OTHER)])
        path, mime = asset(self.work, valid)
        self.assertEqual(mime, "image/jpeg")
        self.assertTrue(path.read_bytes().endswith(b"synthetic-one"))
        for invalid in (foreign, {**valid, "context": "expired"}, {**valid, "mrn": OTHER},
                        {**valid, "id": oct_file["id"]}, {**valid, "report_id": oct_file["report_id"]}):
            with self.assertRaises(ValueError):
                asset(self.work, invalid)
        path.write_bytes(path.read_bytes()[:-1] + b"!")
        with self.assertRaises(ValueError):
            asset(self.work, valid)

    def test_capture_validated_reused_reviewed_and_cleared(self):
        params = self.report(self.order(VF), [self.image("field")])
        self.assertTrue(self.read()["ocr"]["auto"])
        candidate = {"name": "MD", "value": -2.65, "eye": "OD", "unit": "dB",
                     "bbox": {"x0": .1, "y0": .2, "x1": .2, "y1": .3}}
        with patch("vghks_bot.glaucoma_vision.analyze", return_value={"status": "ok", "metrics": [candidate]}) as reader:
            before = handle(self.work, "extract", params)["capture"]
            self.assertFalse(before["metrics"][0]["verified"])
            save = dict(params, version=before["version"], page=1)
            updated = {**candidate, "value": -2.56, "bbox": {}, "unit": "wrong"}
            for row in ({"eye": "OU"}, {"name": "RNFL"}, {"value": True}, {"value": float("nan")},
                        {"value": 5.001}, {"page": 2}, {"name": "PSD", "value": -1}, {"name": "VFI", "value": 101}):
                with self.subTest(row=row), self.assertRaises(ValueError):
                    handle(self.work, "verify", dict(save, metrics=[{**updated, **row}]))
            verified = handle(self.work, "verify", dict(save, metrics=[updated]))["capture"]
            self.assertEqual(verified["metrics"], [{**candidate, "page": 1, "value": -2.56, "verified": True}])
            self.assertEqual(verified["original"], [{**candidate, "page": 1}])
            self.assertEqual(handle(self.work, "extract", params)["capture"], verified)
            reader.assert_called_once()
            with self.assertRaises(ValueError):
                handle(self.work, "verify", dict(save, metrics=[]))
            with patch("vghks_bot.glaucoma_capture.supports_cst", return_value=False):
                course = self.read()
                self.assertFalse(course["ocr"]["auto"])
                self.assertEqual(course["dates"][0]["reports"][0]["images"][0]["capture"], verified)
                with self.assertRaises(ValueError):
                    handle(self.work, "extract", params)
            cleared = handle(self.work, "verify", dict(save, metrics=[], version=verified["version"]))["capture"]
            self.assertEqual(cleared["metrics"], [])
            self.assertEqual(cleared["original"], before["original"])
            self.work.library_data.delete({"mrns": [MRN], "categories": ["analysis"]}, compatibility=True)
            self.assertFalse(self.store.steps(MRN, "glaucoma_capture"))

    def capture(self, command="select", **changes):
        return handle(self.work, "capture", {**self.scope, "command": command, **changes})

    def wait_capture(self):
        worker = self.work.glaucoma_capture
        wait_until(lambda: worker.worker is None, label="glaucoma OCR idle", state=worker.background)
        return worker.background()

    def test_capture_selection_survives_switch_and_coalesces_late_images_offline(self):
        other = self.login("SECOND")
        self.app.offline(self.work.account_id)
        worker = self.work.glaucoma_capture
        BotSyntheticSDK.calls.clear()
        images = [self.image("first"), self.image("second")]
        report = self.order(VF)
        self.report(report, images[:1])
        worker.updated(MRN)
        self.assertEqual(self.wait_capture(), [])
        entered, release = threading.Event(), threading.Event()

        def recognize(*args, **kwargs):
            entered.set()
            wait_event(release, label="finish initial OCR", timeout=HOLD_TIMEOUT)
            return {"status": "unknown", "metrics": []}

        with patch("vghks_bot.glaucoma_vision.analyze", side_effect=recognize) as reader:
            self.capture()
            try:
                wait_event(entered, label="first attachment")
                first, = worker.background()
                self.assertEqual(set(first), {"id", "done", "total", "state", "finished_at"})
                self.assertEqual((first["done"], first["total"], first["state"]), (0, 1, "running"))
                self.capture(mrn=OTHER)
                self.assertEqual([row["state"] for row in worker.background()], ["running", "queued"])
                self.app.activate(other.account_id)
                self.assertEqual(other.glaucoma_capture.background(), [])
                self.report(report, images)
                worker.updated(MRN)
                worker.updated(MRN)
            finally:
                release.set()
            original, = self.wait_capture()
            self.assertEqual(original["id"], first["id"])
            self.assertEqual((original["done"], original["total"]), (2, 2))
            self.report(report, [*images, self.image("third")])
            worker.updated(MRN)
            _, later = self.wait_capture()
            self.assertNotEqual(original["id"], later["id"])
            for row in (original, later):
                self.assertEqual((row["state"], row["done"]), ("completed", row["total"]))
                self.assertGreater(row["finished_at"], 0)
            self.capture()
            self.assertEqual(self.wait_capture(), [original, later])
            self.assertEqual(reader.call_count, 3)
            self.assertEqual(BotSyntheticSDK.calls, [])
            with patch("vghks_bot.glaucoma_worker.time.time", return_value=later["finished_at"] + 301):
                self.assertEqual(worker.background(), [])

    def test_capture_waits_for_first_report_and_respects_both_pauses(self):
        worker = self.work.glaucoma_capture
        self.capture()
        self.assertEqual(self.wait_capture(), [])
        self.capture("pause")
        self.report(self.order(VF), [self.image("one"), self.image("two")])
        worker.updated(MRN)
        self.assertEqual(self.capture()["state"], "paused")
        self.assertEqual(self.wait_capture(), [])
        entered, release = threading.Event(), threading.Event()

        def recognize(*args, **kwargs):
            entered.set()
            wait_event(release, label="finish paused OCR", timeout=HOLD_TIMEOUT)
            return {"status": "unknown", "metrics": []}

        with patch("vghks_bot.glaucoma_vision.analyze", side_effect=recognize) as reader:
            self.capture("resume")
            try:
                wait_event(entered, label="paused attachment")
                worker.batch_pause(self.scope["cohort_id"], True)
            finally:
                release.set()
            paused, = self.wait_capture()
            self.assertEqual((paused["state"], paused["done"], paused["total"]), ("paused", 1, 2))
            self.assertEqual(reader.call_count, 1)
            worker.batch_pause(self.scope["cohort_id"], False)
            done, = self.wait_capture()
            self.assertEqual((done["id"], done["done"], done["state"]), (paused["id"], 2, "completed"))
            self.assertEqual(reader.call_count, 2)

    def test_capture_rechecks_review_version_and_invalidation_before_save(self):
        params = self.report(self.order(VF), [self.image("verified")])
        report = self.read()["dates"][0]["reports"][0]
        review = {**params, "version": report["capture_version"], "page": 1,
                  "metrics": [{"name": "MD", "value": -3, "eye": "OD"}]}
        worker = self.work.glaucoma_capture

        def verify(*args, **kwargs):
            handle(self.work, "verify", review)
            return {"status": "unknown", "metrics": []}

        with patch("vghks_bot.glaucoma_vision.analyze", side_effect=verify):
            self.capture()
            failed, = self.wait_capture()
            self.assertEqual(failed["state"], "failed")
            saved, = self.store.steps(MRN, "glaucoma_capture")
            self.assertEqual(saved["payload"]["reviewed"]["1"][0]["value"], -3)

        def revoke(*args, **kwargs):
            worker.invalidate(cohort=self.scope["cohort_id"], mrns={MRN})
            return {"status": "unknown", "metrics": []}

        with patch("vghks_bot.glaucoma_vision.analyze", side_effect=revoke) as reader:
            self.capture("resume")
            self.assertEqual(self.wait_capture(), [failed])
            worker.updated(MRN)
            self.assertEqual(self.wait_capture(), [failed])
            reader.assert_called_once()
            self.assertEqual(self.store.steps(MRN, "glaucoma_capture"), [saved])

    def test_fovea_states_and_upgrade_preserve_old_manual_review(self):
        from vghks_bot.image_analysis import Processor

        params = self.report(self.order(VF), [self.image("field")])
        current = {"eye": "OD", "unit": "dB", "page": 1}
        md = {**current, "name": "MD", "value": -2.15}
        candidate = {**current, "name": "Fovea", "value": "Off"}
        with patch("vghks_bot.glaucoma_vision.analyze", return_value={"status": "ok", "metrics": [md, candidate]}) as read:
            capture = handle(self.work, "extract", params)["capture"]
            step, = self.store.steps(MRN, "glaucoma_capture")
            old = {**step["payload"], "original": [md], "reviewed": {"1": [{**md, "value": -2.51}]},
                   "processor": Processor("glaucoma", "glaucoma-1").identity(params["id"], "image/jpeg", "vf")}
            old.pop("review_fields", None)
            self.store.save_step(MRN, step["key"], step["kind"], old, self.work.username)
            self.assertTrue(self.read()["dates"][0]["reports"][0]["images"][0]["capture"]["stale"])
            upgraded = handle(self.work, "extract", params)["capture"]
            self.assertNotEqual(capture["version"], upgraded["version"])
            self.assertEqual(read.call_count, 2)
            self.assertEqual([(m["name"], m["value"], m["verified"]) for m in upgraded["metrics"]],
                             [("Fovea", "Off", False), ("MD", -2.51, True)])

        def save(state, rows):
            return handle(self.work, "verify", dict(params, version=state["version"], page=1, metrics=rows))["capture"]

        for invalid in (-1, 100, False, 4.5, "--", "<1", "0", "OS"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                save(upgraded, [{**candidate, "value": invalid}])
        for value in (0, 32, "Off", "<0"):
            upgraded = save(upgraded, [{**candidate, "value": value}])
            self.assertEqual(upgraded["metrics"], [{**candidate, "value": value, "verified": True}])
        cleared = save(upgraded, [])
        self.assertEqual(cleared["metrics"], [])
        self.assertEqual(cleared["original"], [md, candidate])

    def test_rnfl_upgrade_preserves_edited_and_cleared_averages_and_adds_pending_sectors(self):
        from vghks_bot.image_analysis import Processor

        params = self.report(self.order(OCT), [self.image("rnfl")])
        rows = [{"name": name, "eye": eye, "unit": "µm", "value": value + index}
                for name, value in (("RNFL", 80), ("RNFL Superior", 90), ("RNFL Inferior", 70))
                for index, eye in enumerate(("OD", "OS"))]

        def save(state, metrics):
            return handle(self.work, "verify", dict(params, version=state["version"], page=1, metrics=metrics))["capture"]

        with patch("vghks_bot.glaucoma_vision.analyze", return_value={"status": "ok", "metrics": rows}) as read:
            before = handle(self.work, "extract", params)["capture"]
            step, = self.store.steps(MRN, "glaucoma_capture")
            edited = {**rows[0], "page": 1, "value": 83}
            old = {**step["payload"], "original": before["original"][:2],
                   "processor": Processor("glaucoma", "glaucoma-1").identity(params["id"], "image/jpeg", "oct")}
            for reviewed, fields in (([], {}), ([edited], {"1": ["RNFL"]})):
                with self.subTest(covered=fields):
                    prior = {**old, "reviewed": {"1": reviewed}, "review_fields": fields}
                    self.store.save_step(MRN, step["key"], step["kind"], prior, self.work.username)
                    self.assertTrue(self.read()["dates"][0]["reports"][0]["images"][0]["capture"]["stale"])
                    current = handle(self.work, "extract", params)["capture"]
                    self.assertFalse(current["stale"])
                    self.assertEqual(current["original"], before["original"])
                    self.assertEqual(current["metrics"], before["metrics"][2:] +
                                     [{**item, "verified": True} for item in reviewed])
                    self.assertEqual(handle(self.work, "extract", params)["capture"], current)
                    with self.assertRaises(ValueError):
                        save(before, [])
            self.assertEqual(read.call_count, 3)

        for invalid in ({"eye": "OU"}, {"name": "RNFL OD-OS"}, {"value": 0}, {"value": 1000},
                        {"value": -4}, {"value": 70.5}, {"value": "Off"}, {"page": 2}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                save(current, [{**rows[2], **invalid}])
        with self.assertRaises(ValueError):
            save(current, [rows[3], rows[3]])
        saved = save(current, rows)
        self.assertEqual(saved["metrics"], [{**row, "page": 1, "verified": True} for row in rows])
        cleared = save(saved, [])
        self.assertEqual(cleared["metrics"], [])
        self.assertEqual(cleared["original"], before["original"])

    def test_capture_checks_kind_digest_and_membership_after_inference(self):
        params = self.report(self.order(OCT), [self.image("oct")])
        photo = self.report(self.order(COLOR), [self.image("color")])
        with patch("vghks_bot.glaucoma_vision.analyze") as reader:
            for invalid in (photo, dict(params, id=photo["id"]), dict(params, mrn=OTHER)):
                with self.assertRaises(ValueError):
                    handle(self.work, "extract", invalid)
            reader.assert_not_called()

            def revoke(*args, **kwargs):
                self.work.analysis.save_cohort({"id": self.scope["cohort_id"], "name": "合成", "remove_mrns": [MRN]})
                return {"status": "unsupported", "metrics": []}

            reader.side_effect = revoke
            with self.assertRaises(ValueError):
                handle(self.work, "extract", params)
            reader.assert_called_once()
            self.assertFalse(self.store.steps(MRN, "glaucoma_capture"))

    def test_pdf_capture_keeps_page_and_rejects_wrong_version(self):
        pdf = BinaryAsset(synthetic_biometry_pdf("23.50", "24.80"), "application/pdf")
        params = self.report(self.order(OCT), [self.store.save_asset(MRN, "history-asset:pdf", pdf, self.work.username)])

        def analyze(data, mime, kind, *, page):
            self.assertTrue(data.startswith(b"\x89PNG"))
            self.assertEqual((mime, kind), ("image/png", "oct"))
            return {"status": "ok", "metrics": [{"name": "RNFL", "eye": "OS", "value": 75+page, "unit": "µm"}]}

        with patch("vghks_bot.glaucoma_vision.analyze", side_effect=analyze):
            before = handle(self.work, "extract", params)["capture"]
        self.assertEqual(before["page_count"], 2)
        save = dict(params, page=2, metrics=[{"name": "RNFL", "value": 80, "eye": "OS"}], version=before["version"])
        after = handle(self.work, "verify", save)["capture"]
        self.assertEqual([(m["page"], m["value"], m["verified"]) for m in after["metrics"]],
                         [(1, 76, False), (2, 80, True)])
        self.app.read_only = True
        self.assertFalse(self.read()["ocr"]["editable"])
        with self.assertRaises(ValueError):
            handle(self.work, "verify", dict(save, version=after["version"]))

    def test_account_assignment_and_removed_members_rechecked_for_all_actions(self):
        soap = self.soap("ONE", "Azopt", "OD")
        params = self.report(self.order(VF), [self.image("vf")])
        other = self.login("OTHER")

        def denied(work):
            for action, values in (("read", self.scope), ("soap", soap), ("extract", params), ("verify", params),
                                   ("capture", dict(params, command="select"))):
                with self.assertRaises(ValueError):
                    handle(work, action, values)
            with self.assertRaises(ValueError):
                asset(work, params)

        denied(other)
        key = self.scope["cohort_id"]
        group = self.store.document("analysis_cohorts", key)
        for row in group["members"]:
            if row["mrn"] == MRN:
                row["account_id"] = other.account_id
        self.store.save_document("analysis_cohorts", group)
        denied(self.work)
        self.work.analysis.save_cohort({"id": key, "name": "修改清單", "remove_mrns": [MRN]})
        denied(self.work)

    def test_offline_readonly_keeps_originals_and_cannot_save_or_download(self):
        soap = self.soap("ONE", "Azopt", "OD")
        params = self.report(self.order(VF), [self.image("vf")])
        self.resources.numeric_history(MRN)
        self.app.offline(self.work.account_id)
        self.app.read_only = True
        before = self.store.patient_revision(MRN)
        BotSyntheticSDK.calls.clear()
        self.assertTrue(self.read()["medications"])
        self.assertIn("Azopt", handle(self.work, "soap", soap)["soap"])
        self.assertTrue(asset(self.work, params)[0].is_file())
        with self.assertRaises(ValueError):
            self.work.analysis.glaucoma_queue.handle(self.scope)
        with self.assertRaises(ValueError):
            self.capture()
        self.assertEqual(before, self.store.patient_revision(MRN))
        self.assertEqual(BotSyntheticSDK.calls, [])
