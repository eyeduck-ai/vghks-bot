"""Synthetic SDK responses for the standalone downloader. No hospital connection."""
from base64 import b64decode
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

from vghks_sdk import models as m

_FIRST = date(2025, 1, 14)
_FOLLOWUP = date(2025, 2, 25)
_EXAMS = ("Microsonography", "FAG", "Fundus Color Photo Picture, eac", "OCT")
_INJECTION = "Intravitreous injection"
_DRUG = "Vabysmo Inj 6mg/0.05mL"
# One grayscale JPEG block. The sample byte varies per order and eye so the
# content-addressed cache sees distinct files even without an imaging library.
_JPEG = b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQ"
    "EBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBD/wAALCAAIAAgBAREA/8QAJgABAAAAAAAAAAAAAAAAAAAABRAB"
    "AAAAAAAAAAAAAAAAAAAAAP/aAAgBAQAAPwA="
)


def _visits(mrn):
    return [m.VisitCase(mrn, _FIRST, "O", "1", "70", "眼科"),
            m.VisitCase(mrn, _FOLLOWUP, "O", "2", "70", "眼科"),
            m.VisitCase(mrn, _FIRST, "O", "3", "10", "內科")]


def _soap(case):
    text = f"合成示範 s/p IVI-V OD {_FIRST:%Y%m%d}"
    orders = (m.SoapOrder(_INJECTION, "1", _INJECTION),) if case.visit_date == _FIRST else ()
    return m.SoapRecord(case, (text,), subjective=text, orders=orders)


def _tables(*days):
    return tuple(m.NumericTable(name, ("日期", "OD", "OS"),
                                tuple((d.isoformat(), values[d == _FOLLOWUP], "0.9") for d in days))
                 for name, values in (("Va", ("0.3", "0.5")), ("VAcC", ("0.5", "0.7"))))


def _orders(case):
    day = case.visit_date.isoformat()
    names = (*_EXAMS, _INJECTION) if case.visit_date == _FIRST else _EXAMS
    return [m.ClinicalOrder(case.mrn, case.case_no, "O", name, day, day, status="完成",
                            report_ref=m.OrderReportRef(case.mrn, case.case_no, "O", str(i)))
            for i, name in enumerate(names, 1)]


def _report(ref):
    exam = int(ref.sequence_no)
    number = (int(ref.case_no) - 1) * len(_EXAMS) + exam
    studies = (m.PacsStudyRef(ref.mrn, str(number)),) if exam <= len(_EXAMS) else ()
    eye = "OU" if studies else "OD"
    return m.OrderReport(ref, {"眼別": eye}, pacs_refs=studies,
                         report_text="合成示範報告", report_data_status="AVAILABLE")


def _study(ref):
    images = tuple(m.PacsImageRef(ref.mrn, ref.request_no, "1", "2", uid) for uid in ("1", "2"))
    return m.PacsStudy(ref, images, data_status="AVAILABLE")


def _image(ref):
    index = int(ref.request_no) - 1 + (16 if ref.uid == "2" else 0)
    return m.BinaryAsset(_JPEG + bytes([index * 4 + 1]) + b"\xff\xd9", "image/jpeg")


def _retina_reviews(mrns):
    cases = {mrn: m.ReviewCase(m.ReviewCaseRef(str(i)), "20250110", mrn, "合成示範",
                               "DEMO", "70", "1", "sent", "done", {"OrderName": _DRUG})
             for i, mrn in enumerate(mrns, 1)}
    return SimpleNamespace(
        get_cases=lambda query: [cases[query.mrn]],
        get_case=lambda ref: next(c for c in cases.values() if c.reference == ref),
        get_orders=lambda ref: m.ReviewCasePart(
            ref, "orders", ({"ApplySeq": ref.apply_seq, "OrderName": _DRUG},), 1),
    )


def connect(login, controller):
    records = SimpleNamespace(
        get_visit_cases=_visits, get_soap=_soap,
        get_numeric_report=lambda case: m.NumericReport(case, _tables(case.visit_date)),
        get_numeric_history=lambda mrn, query: m.NumericHistoryReport(
            mrn, _tables(_FIRST, _FOLLOWUP)),
        get_surgery_history=lambda mrn, query: [
            m.PatientSurgeryRecord(mrn, _FIRST.isoformat(), "IVI VABYSMO 6mg/0.05ml OD")],
    )
    orders = SimpleNamespace(
        get_case_orders=_orders, get_order_report=_report,
        get_pacs_study=_study,
        download_pacs_image=_image,
        get_order_history=lambda mrn, query, *, verified_cases: [
            order for case in verified_cases if case.section_code == "70"
            for order in _orders(case) if query.category == "*" or order.name == _INJECTION],
    )
    auth = SimpleNamespace(check=lambda only: m.AuthCheckReport(1, "demo", "", "OK", ()))
    sdk = SimpleNamespace(auth=auth, records=records, orders=orders, reviews=_retina_reviews(controller.mrns))
    return nullcontext(sdk)
