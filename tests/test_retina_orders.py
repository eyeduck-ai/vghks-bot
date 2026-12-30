"""Synthetic orders, no portal, filesystem cache or network."""
from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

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
    VisitCase,
)

from vghks_bot.retina_download.archive import filtered
from vghks_bot.retina_download.orders import (
    attachment_key,
    automatic,
    collect_orders,
    default_selected,
    scan_orders,
    selection_key,
)
from vghks_bot.sdk_orders import OrderIndex, parse_order_index

MRN = "TEST123"
VISIT = VisitCase(MRN, date(2026, 1, 2), "O", "OP1", "70", "眼科")
OTHER = VisitCase(MRN, date(2025, 4, 1), "A", "AD1", "20", "其他科")
ALIAS = VisitCase("TESTOLD", date(2005, 1, 2), "O", "OP2", "70", "眼科", lookup_mrn=MRN)
EXAM = "Microsonography"
DETAIL = OrderDetailRef(MRN, "OP1", "O", "1")
REPORT = OrderReportRef(MRN, "OP1", "O", "1", fee_code="EXAM01")
STUDY = PacsStudyRef(MRN, "REQ1")
PDF = PdfAttachmentRef(MRN, rf"\\hfs01_1A0\REPORT\{MRN}\synthetic.pdf")


def order(name=EXAM, *, case=VISIT, **kwargs):
    return ClinicalOrder(case.mrn, case.case_no, case.case_type, name, case.visit_date.isoformat(),
                         **kwargs)


def image(uid, req="REQ1"):
    return PacsImageRef(MRN, req, uid=uid)


def photo(ref):
    return BinaryAsset(b"\xff\xd8" + ref.uid.encode() + b"\xff\xd9", "image/jpeg")


class Context:
    mrn = MRN

    def __init__(self):
        self.sdk = SimpleNamespace(orders=Mock())
        self.sdk.orders.get_case_orders.return_value = []
        self.sdk.orders.get_order_history.return_value = []
        self.cache, self.issues = {}, []

    def read(self, kind, key, fetch):
        slot = kind, json.dumps(key, sort_keys=True)
        if slot not in self.cache:
            try:
                value = fetch()
            except ValueError:
                self.issue(kind, key, "FAILED")
                return None
            if value.get("issues"):
                return value
            self.cache[slot] = json.dumps(filtered(value, export=False), sort_keys=True)
        return json.loads(self.cache[slot])

    def asset(self, kind, key, fetch):
        def save():
            asset = fetch()
            return {"path": "files/" + asset.sha256, "size": asset.size,
                    "media_type": asset.media_type, "sha256": asset.sha256}
        return self.read(kind, key, save)

    def issue(self, kind, key, code):
        self.issues.append(code)


class RetinaOrdersTest(unittest.TestCase):
    def setUp(self):
        self.ctx = Context()
        self.sdk = self.ctx.sdk.orders

    def scan(self):
        return scan_orders(self.ctx, [VISIT, OTHER, ALIAS], [VISIT, ALIAS])

    def test_defaults_and_automatic_orders(self):
        for name in (EXAM, "micro sonography (both)", "F.A.G.", "ＦＡＧ",
                     "Fundus Color Photo Picture, eac", "Fundus Color Photo Picture, each"):
            self.assertTrue(default_selected(name), name)
        self.assertEqual(selection_key("FAG , each"), selection_key("fag each"))
        for name in ("FAGX", "Fundus surgery", "Other", "Visual field"):
            self.assertFalse(default_selected(name))
        for name in ("Intravitreous injection", "IVI-E8", "玻璃體內注射", "VABYSMO  6mg",
                     "8mg/0.07ml EYLEA inj_Aflibercept", "Ozurdex(dexasmethasone)",
                     "Lucentis Inj", "手術記錄", "手術紀錄", "Operative Note"):
            self.assertTrue(automatic(name), name)
        self.assertFalse(automatic("DIVISION"))

    def test_patient_scope_alias_merge_and_automatic_ivi(self):
        alias = order(case=ALIAS, detail_ref=OrderDetailRef(ALIAS.mrn, "OP2", "O", "2"))
        current = ClinicalOrder(MRN, "OP2", "O", "MICROSONOGRAPHY", alias.order_date,
                                execution_date="2005-01-05",
                                report_ref=OrderReportRef(MRN, "OP2", "O", "2"))
        injection = order("Intravitreous injection", case=OTHER,
                          report_ref=OrderReportRef(MRN, "AD1", "A", "3"))
        self.sdk.get_case_orders.side_effect = lambda case: [alias] if case == ALIAS else []
        self.sdk.get_order_history.side_effect = lambda mrn, flt, **kw: (
            [current, order("Unrelated", case=OTHER)] if flt.category == "*" else
            [current, injection, order("手術記錄", case=OTHER)])
        rows = self.scan()
        self.assertEqual([c.args[0] for c in self.sdk.get_case_orders.call_args_list], [VISIT, ALIAS])
        self.assertEqual([c.args[1].category for c in self.sdk.get_order_history.call_args_list],
                         ["*", "OR"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["sources"], ["case", "*", "OR"])
        self.assertEqual(rows[0]["execution_date"], "2005-01-05")
        self.assertEqual(rows[0]["name_variants"], [EXAM, "MICROSONOGRAPHY"])
        self.sdk.get_order_detail.assert_not_called()
        self.sdk.get_order_report.return_value = OrderReport(
            injection.report_ref, {"術式": "IVI"}, report_text="synthetic")
        first, second = collect_orders(self.ctx, rows, set())
        self.assertEqual(first["report_status"], "unselected")
        self.assertEqual(second["selection"], "automatic")
        self.assertEqual(second["reports"][0]["text"], "synthetic")
        self.sdk.get_order_report.assert_called_once_with(injection.report_ref)
        self.assertFalse(self.ctx.issues)

    def test_nested_links_pdf_and_images_keep_order_and_resume(self):
        self.sdk.get_case_orders.side_effect = lambda case: (
            [order(detail_ref=DETAIL, pdf_refs=(PDF,))] if case == VISIT else [])
        self.sdk.get_order_history.return_value = [order(report_ref=REPORT, pacs_ref=STUDY)]
        self.sdk.get_order_detail.return_value = OrderDetail(
            DETAIL, {"eye": "OS", "cookie": "secret-cookie"}, (REPORT,), (STUDY,))
        self.sdk.get_order_report.return_value = OrderReport(
            REPORT, {"醫囑": EXAM}, (PDF,), (STUDY,), "OD / OS", "TEXT_AVAILABLE")
        self.sdk.get_pacs_study.return_value = PacsStudy(
            STUDY, (image("2"), image("1"), image("2")), "IMAGES_AVAILABLE")
        self.sdk.download_pacs_image.side_effect = photo
        self.sdk.download_pdf.return_value = BinaryAsset(b"%PDF-1.2\n%%EOF", "application/pdf")
        first, = collect_orders(self.ctx, self.scan(), {EXAM.lower()})
        self.assertEqual(first["report_status"], "ready")
        self.assertEqual(first["details"][0]["fields"], {"eye": "OS"})
        self.assertEqual(first["reports"][0]["fee_code"], "EXAM01")
        self.assertEqual([item["ordinal"] for item in first["attachments"]], [1, 2, 3])
        self.assertEqual([item["sha256"] for item in first["attachments"][:2]],
                         [photo(image("2")).sha256, photo(image("1")).sha256])
        self.assertEqual(first["attachments"][0]["study_id"], first["studies"][0]["id"])
        self.assertEqual(first["attachments"][2]["id"], attachment_key(PDF))
        self.assertEqual(first["reports"][0]["links"]["study"], [first["studies"][0]["id"]])
        self.assertEqual(first["reports"][0]["links"]["pdf"], first["links"]["pdf"])
        self.assertEqual(first["studies"][0]["links"]["image"],
                         [item["id"] for item in first["attachments"][:2]])
        for forbidden in ("secret-cookie", "file_path", "img_url", "_links", "synthetic.pdf"):
            self.assertNotIn(forbidden, json.dumps(first))
        self.sdk.download_pdf.assert_called_once_with(PDF)
        self.assertEqual(self.sdk.download_pacs_image.call_count, 2)
        self.sdk.get_order_report.assert_called_once_with(REPORT)
        self.sdk.get_pacs_study.assert_called_once_with(STUDY)
        self.sdk.reset_mock()
        self.assertEqual(collect_orders(self.ctx, self.scan(), {EXAM}), [first])
        self.assertFalse(self.sdk.mock_calls)

    def test_bad_rows_do_not_leak_or_discard_valid_rows(self):
        foreign = VisitCase("OTHER", VISIT.visit_date, "O", "OP1", "70", "眼科")
        self.assertEqual(scan_orders(self.ctx, [foreign], [foreign]), [])
        self.assertFalse(self.sdk.mock_calls)
        self.sdk.get_case_orders.side_effect = lambda case: OrderIndex([
            order(case=foreign), order(case=OTHER), order(report_ref=OrderReportRef(MRN, "BAD", "O", "1")),
            order(pacs_ref=PacsStudyRef("OTHER", "REQ")), order("Available")],
            issues=[SimpleNamespace(code="PARTIAL_INDEX")]) if case == VISIT else []
        self.sdk.get_order_history.return_value = [order(case=foreign)]
        rows = self.scan()
        self.assertEqual([r["name"] for r in rows], ["Available"])
        self.assertTrue({"PARTIAL_INDEX", "ORDER_CASE_MISMATCH", "ORDER_REF_MRN_MISMATCH",
                         "ORDER_REF_CASE_MISMATCH", "ORDER_CASE_UNVERIFIED"} <= set(self.ctx.issues))
        self.assertEqual(collect_orders(self.ctx, [dict(rows[0], mrn="OTHER")], {"Available"}), [])

    def test_case_less_history_stays_independent_without_unique_attachment_proof(self):
        direct = order(detail_ref=DETAIL, pacs_ref=STUDY)
        history = replace(direct, detail_ref=None, case_no="", pdf_refs=(PDF,))
        no_proof = replace(history, pacs_ref=PacsStudyRef(MRN, "NO_PROOF"), pdf_refs=())
        self.sdk.get_case_orders.side_effect = lambda c: [direct] if c == VISIT else []
        self.sdk.get_order_history.return_value = [history, no_proof]
        row, standalone = self.scan()
        self.assertEqual(row["case_no"], "OP1")
        self.assertEqual(row["sources"], ["case", "*", "OR"])
        self.assertEqual(len(row["_links"]["pdf"]), 1)
        self.assertEqual(len(row["_links"]["study"]), 1)
        self.assertEqual((standalone["case_no"], standalone["visit_date"], standalone["section_code"]), ("", "", ""))
        self.assertEqual(standalone["sources"], ["*", "OR"])
        self.assertFalse(self.ctx.issues)
        self.ctx.cache.clear()
        second = replace(direct, detail_ref=replace(DETAIL, sequence_no="2"))
        self.sdk.get_case_orders.side_effect = lambda c: [direct, second] if c == VISIT else []
        duplicates = self.scan()
        self.assertEqual(len(duplicates), 4)
        self.assertTrue(all(r["sources"] == ["case"] for r in duplicates[:2]))
        self.assertTrue(all(not r["case_no"] for r in duplicates[2:]))

    def test_unlinked_history_accepts_only_patient_owned_exams_with_consistent_references(self):
        row = order(case=OTHER, report_ref=OrderReportRef(MRN, "AD1", "A", "1"))
        self.sdk.get_order_history.return_value = [
            row, replace(row, name="Unrelated"), replace(row, case_no="BAD"), replace(row, case_type="E"),
            replace(row, pdf_refs=(replace(PDF, mrn="OTHER", file_path=r"\\hfs01_1A0\REPORT\OTHER\synthetic.pdf"),)),
            order(case=ALIAS), order(case=replace(OTHER, mrn="OTHER"))]
        self.sdk.get_order_report.return_value = OrderReport(row.report_ref, {}, report_text="synthetic")
        result, = collect_orders(self.ctx, scan_orders(self.ctx, [], []), {EXAM})
        self.assertEqual((result["case_type"], result["case_no"], result["visit_date"]), ("A", "AD1", ""))
        self.assertEqual(result["report_status"], "ready")
        self.sdk.get_case_orders.assert_not_called()
        self.sdk.get_order_report.assert_called_once_with(row.report_ref)
        self.assertEqual(set(self.ctx.issues), {"ORDER_REF_CASE_MISMATCH", "ORDER_REF_MRN_MISMATCH", "ORDER_CASE_UNVERIFIED"})

    def test_cached_sdk_index_preserves_pdf_navigation_but_export_drops_it(self):
        path = rf"\\hfs01_1A0\SECTORD\lightrep\{MRN}_O_TESTPDF.pdf"
        page = f"""<script>
        var filepath = {json.dumps(path)};
        var orderStr = '<a href="/PRQWeb/QueryOrderDetail.do?caseNo=OP1&caseType=O&hhisnum={MRN}&seqNo=1">FAG</a>';
        var qrcodeStr = '<button class="attachBtn" path="' + filepath + '">PDF</button>';
        new KSCase('', orderStr, '2026-01-02', '2026-01-03', '', '已執行', qrcodeStr);
        </script>"""
        parsed = parse_order_index(page, mrn=MRN, case=VISIT)
        self.sdk.get_case_orders.side_effect = lambda c: parsed if c == VISIT else []
        self.scan()
        self.sdk.reset_mock()
        self.sdk.get_order_detail.return_value = OrderDetail(DETAIL, {"laterality": "OD"})
        self.sdk.download_pdf.return_value = BinaryAsset(b"%PDF-1.2\n%%EOF", "application/pdf")
        row, = collect_orders(self.ctx, self.scan(), {"FAG"})
        self.sdk.get_case_orders.assert_not_called()
        self.sdk.get_order_history.assert_not_called()
        self.sdk.download_pdf.assert_called_once_with(parsed[0].pdf_refs[0])
        self.assertEqual(row["report_status"], "ready")
        self.assertNotIn("lightrep", json.dumps(row))
        self.assertEqual(row["attachments"][0]["kind"], "pdf")

    def test_no_unverified_children_or_forged_reports(self):
        self.sdk.get_order_history.return_value = [order(detail_ref=DETAIL, pacs_ref=STUDY)]
        self.sdk.get_order_detail.return_value = OrderDetail(
            DETAIL, {"項目": EXAM}, (OrderReportRef(MRN, "WRONG", "O", "4"), REPORT),
            (PacsStudyRef("OTHER", "REQ1"),))
        self.sdk.get_order_report.return_value = OrderReport(
            OrderReportRef("OTHER", "OP1", "O", "1"), {}, (PDF,), report_text="wrong patient")
        self.sdk.get_pacs_study.return_value = PacsStudy(
            STUDY, (image("wrong", "BAD"), image("3")), "IMAGES_AVAILABLE")
        self.sdk.download_pacs_image.side_effect = photo
        row, = collect_orders(self.ctx, self.scan(), {EXAM})
        self.assertEqual(row["report_status"], "partial")
        self.assertNotIn("wrong patient", json.dumps(row))
        self.assertEqual(row["attachments"][0]["study_position"], 2)
        self.sdk.get_order_report.assert_called_once_with(REPORT)
        self.sdk.get_pacs_study.assert_called_once_with(STUDY)
        self.sdk.download_pacs_image.assert_called_once_with(image("3"))
        self.sdk.download_pdf.assert_not_called()
        self.assertFalse(any(k[0] in {"detail", "report", "study"} for k in self.ctx.cache))

    def test_distinct_studies_and_absent_reports(self):
        empty = PacsStudyRef(MRN, "EMPTY")
        self.sdk.get_order_history.return_value = [
            order(pacs_ref=empty), order(pacs_ref=STUDY), order("FAG", status="未執行"),
            order("手術記錄", report_ref=REPORT)]
        self.sdk.get_order_report.return_value = OrderReport(REPORT, {}, report_data_status="EMPTY")
        self.sdk.get_pacs_study.side_effect = [
            PacsStudy(empty, (), "EMPTY", "NO_IMAGES"), ValueError("offline")]
        result = collect_orders(self.ctx, self.scan(), {"FAG", EXAM})
        self.assertEqual([row["report_status"] for row in result],
                         ["no_data", "failed", "not_executed", "no_data"])
        self.sdk.download_pacs_image.assert_not_called()

    def test_failed_attachment_has_a_slot_and_only_it_retries(self):
        self.sdk.get_order_history.return_value = [order(pacs_ref=STUDY)]
        self.sdk.get_pacs_study.return_value = PacsStudy(
            STUDY, (image("1"), image("2")), "IMAGES_AVAILABLE")
        self.sdk.download_pacs_image.side_effect = [ValueError("offline"), photo(image("2")),
                                                    photo(image("1"))]
        rows = self.scan()
        first, = collect_orders(self.ctx, rows, {EXAM})
        self.assertEqual(first["report_status"], "partial")
        self.assertEqual(first["attachments"][0]["status"], "failed")
        self.assertEqual(first["attachments"][1]["ordinal"], 2)
        second, = collect_orders(self.ctx, rows, {EXAM})
        self.assertEqual(second["report_status"], "ready")
        self.assertEqual(self.sdk.download_pacs_image.call_count, 3)
        self.assertEqual(self.sdk.download_pacs_image.call_args.args[0], image("1"))
