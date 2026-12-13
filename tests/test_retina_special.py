"""Offline checks for the patient-specific surgical and preauthorization reads."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import quote

from vghks_sdk import SDKError
from vghks_sdk.adapters.prq import PrqAdapter
from vghks_sdk.models import (
    BinaryAsset,
    PatientSurgeryRecord,
    PdfAttachmentRef,
    SurgeryHistoryFilter,
)
from vghks_sdk.models.review import ReviewCase, ReviewCasePart, ReviewCaseRef
from vghks_sdk.services.records import RecordsService

from vghks_bot.retina_download.orders import attachment_key
from vghks_bot.retina_download.special import collect_reviews, collect_surgery

MRN = "TEST001"
PDF = BinaryAsset(b"%PDF-1.4\nsynthetic\n%%EOF", "application/pdf")


def note(name, mrn=MRN):
    return PdfAttachmentRef(mrn, f"//HFS01_1A0/OPG/{mrn}/REQ/{name}.pdf")


def review(seq, *, mrn=MRN, department="70", text=""):
    return ReviewCase(ReviewCaseRef(seq), "20260401", mrn, "合成", "A", department,
                      "3", "sent", "done", {"PatNo": mrn, "ApplySeq": seq, "Decision": text})


def orders(ref, name, **extra):
    row = {"ApplySeq": ref.apply_seq, "OrderName": name, **extra}
    return ReviewCasePart(ref, "orders", (row,), 1)


class Context:
    mrn = MRN

    def __init__(self):
        self.sdk = SimpleNamespace(reviews=Mock(), records=Mock())
        self.ensure = Mock(return_value=True)
        self.issue = Mock()
        self.cache = {}
        self.failures = []

    def read(self, kind, key, fetch):
        token = kind, json.dumps(key, sort_keys=True)
        if token not in self.cache:
            try:
                data = fetch()
            except (SDKError, ValueError):
                self.failures.append(kind)
                return None
            if not data.get("issues"):
                self.cache[token] = json.loads(json.dumps(data))
            return data
        return self.cache[token]

    def asset(self, kind, key, fetch):
        def download():
            asset = fetch()
            return {"path": asset.sha256, "sha256": asset.sha256,
                    "size": asset.size, "media_type": asset.media_type}
        return self.read(kind, key, download)


class SurgeryTests(unittest.TestCase):
    def test_preserves_same_day_button_titles_and_configured_patient_context(self):
        ctx = Context()
        visited, requests = [], []

        class Configured(PrqAdapter):
            def _history_context_raw(self, mrn):
                visited.append(mrn)

            def download_pdf(self, ref):
                requests.append(ref)
                return PDF

        def row(name, title):
            button = "/PRQWeb/Page/JSP/showPDF.jsp?fileName=" + quote(note(name).file_path)
            return (f'<tr><td>2026-03-16</td><td>Procedure</td><td><a title="{title}" '
                    f'href="{button}">手術記錄</a></td><td title="眼科">麻醉</td></tr>')

        html = ("<table><tr>" + "<th>欄</th>" * 8 + "</tr>" + row("first", "腹部手術")
                + row("second", "  VABYSMO   6mg/0.05ml OD ") + row("third", "Lucentis OS")
                + "</table>")
        runtime = SimpleNamespace(
            settings=SimpleNamespace(prq_base_url="https://synthetic.test"),
            auth=SimpleNamespace(hid_for=lambda _: "FAKE"),
            execute=lambda spec, operation, **kwargs: operation(),
            request_text=Mock(side_effect=["", "", html]),
        )
        ctx.sdk.records = RecordsService(Configured(runtime))
        result = collect_surgery(ctx)
        self.assertEqual(visited, [MRN])
        self.assertEqual(runtime.request_text.call_count, 3)
        self.assertEqual(requests, [note("second"), note("third")])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["source_count"], 3)
        self.assertEqual([r["titles"] for r in result["records"]],
                         [["VABYSMO 6mg/0.05ml OD"], ["Lucentis OS"]])
        self.assertNotIn("file_path", json.dumps(result))
        self.assertEqual(ctx.sdk.records._adapter.runtime, runtime)
        self.assertEqual(result, collect_surgery(ctx))
        self.assertEqual(len(requests), 2)

    def test_surgery_reuses_order_pdf_and_retries_failed_file_only(self):
        ctx = Context()
        record = PatientSurgeryRecord(MRN, "2026-01-01", "Intravitreous injection", True,
                                      surgery_record_refs=(note("a"), note("b")))
        ctx.sdk.records.get_surgery_history.return_value = [
            record, PatientSurgeryRecord(MRN, "2026-01-02", "白內障手術"),
            PatientSurgeryRecord(MRN, "2026-01-03", "appendectomy"),
        ]
        ctx.asset("pdf", attachment_key(note("a")), lambda: PDF)
        download = ctx.sdk.records.download_surgery_record
        download.side_effect = [BinaryAsset(b"bad", "application/pdf"), PDF]
        self.assertEqual(collect_surgery(ctx)["status"], "partial")
        result = collect_surgery(ctx)
        self.assertEqual(result["status"], "complete")
        self.assertEqual([r["category"] for r in result["records"]],
                         ["ivi_candidate", "ophthalmology"])
        self.assertEqual(len(result["records"][0]["attachments"]), 2)
        self.assertEqual([c.args[0] for c in download.call_args_list], [note("b"), note("b")])
        ctx.sdk.records.get_surgery_history.assert_called_once_with(
            MRN, SurgeryHistoryFilter(lookback_days="all"))

    def test_wrong_patient_or_unsupported_button_never_downloads(self):
        for record, expected in [
            (PatientSurgeryRecord("OTHER", procedure="IVI"), "unavailable"),
            (PatientSurgeryRecord(MRN, procedure="IVI", surgery_record_refs=(note("x", "OTHER"),)),
             "unavailable"),
            (PatientSurgeryRecord(MRN, procedure="IVI", surgery_record_available=True), "partial"),
        ]:
            with self.subTest(expected=expected):
                ctx = Context()
                ctx.sdk.records.get_surgery_history.return_value = [record]
                self.assertEqual(collect_surgery(ctx)["status"], expected)
                ctx.sdk.records.download_surgery_record.assert_not_called()
                if expected == "partial":
                    ctx.issue.assert_called_once_with("surgery_index", "all", "SURGERY_NOTE_REF_MISSING")


class ReviewTests(unittest.TestCase):
    def test_exact_patient_filter_includes_drug_matches_and_uncertain_eye_cases(self):
        ctx = Context()
        service = ctx.sdk.reviews
        cases = [review("1"), review("2", department="X"), review("3", department="Y")]
        service.get_cases.return_value = cases
        names = {"1": "待核對", "2": "8mg/0.07ml_EYLEA inj_Aflibercept", "3": "其他藥品"}
        service.get_orders.side_effect = lambda ref: orders(ref, names[ref.apply_seq])
        service.get_case.side_effect = lambda ref: review(ref.apply_seq, text="合成決議")
        result = collect_reviews(ctx)
        ctx.ensure.assert_called_once_with("review")
        self.assertEqual(service.get_cases.call_args.args[0].to_form(), {"PatNo": MRN})
        self.assertEqual(result["status"], "complete")
        self.assertEqual([r["category"] for r in result["records"]],
                         ["ophthalmology", "ivi_candidate"])
        self.assertEqual(service.get_case.call_count, 2)
        drug = result["records"][1]
        self.assertEqual(drug["orders"]["rows"][0]["OrderName"], names["2"])
        self.assertEqual(drug["case"]["review_label"], "部分同意")
        self.assertEqual(drug["detail"]["fields"]["Decision"], "合成決議")
        self.assertNotIn(names["3"], json.dumps(list(ctx.cache.values()), ensure_ascii=False))
        self.assertEqual(collect_reviews(ctx), result)
        self.assertEqual(service.get_orders.call_count, 3)

    def test_unavailable_auth_or_foreign_case_stops_followup_requests(self):
        ctx = Context()
        ctx.ensure.return_value = False
        self.assertEqual(collect_reviews(ctx)["status"], "unavailable")
        ctx.sdk.reviews.get_cases.assert_not_called()
        ctx.ensure.return_value = True
        ctx.sdk.reviews.get_cases.return_value = [review("1", mrn="OTHER")]
        self.assertEqual(collect_reviews(ctx)["status"], "unavailable")
        ctx.sdk.reviews.get_orders.assert_not_called()
        ctx.sdk.reviews.get_case.assert_not_called()
        self.assertFalse(ctx.cache)

    def test_mismatched_application_or_patient_rejected_before_caching(self):
        ctx = Context()
        service = ctx.sdk.reviews
        service.get_cases.return_value = [review("1")]
        service.get_orders.return_value = orders(ReviewCaseRef("1"), "Vabysmo", PatNo="OTHER")
        service.get_case.return_value = review("99")
        result = collect_reviews(ctx)
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["records"][0]["detail"])
        self.assertIsNone(result["records"][0]["orders"])
        self.assertEqual(ctx.failures, ["review_orders", "review_detail"])
        service.get_orders.return_value = orders(ReviewCaseRef("1"), "Ozurdex Intravitreal Implant")
        service.get_case.return_value = review("1")
        self.assertEqual(collect_reviews(ctx)["status"], "complete")
        service.get_cases.assert_called_once()
