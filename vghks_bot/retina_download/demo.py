"""Synthetic SDK responses for the standalone downloader. No hospital connection."""
from base64 import b64decode
from contextlib import nullcontext
from datetime import date, timedelta
from functools import partial
from types import SimpleNamespace

from vghks_sdk import models as m

_FIRST = date(2025, 1, 14)
_FOLLOWUP = date(2025, 2, 25)
_EXAMS = ("Microsonography", "FAG", "Fundus Color Photo Picture, eac", "OCT")
_VF = "Visual field octopus (Hunphrey)"
_GLAUCOMA_EXAMS = ("Microsonography", _VF, _VF, "Fundus Color Photo Picture, eac", "FAG")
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


def _glaucoma_soap(case):
    lines = ["合成示範，僅供介面測試"]
    rows, periods = [], []

    def add(name, route, frequency="", *, days=28, cycles=1, liquid=False):
        period = None
        if cycles > 1:
            end = case.visit_date + timedelta(days=days * cycles - 1)
            notice = f"慢性病連續處方箋 服藥期限 {case.visit_date} 至 {end}"
            period = len(periods)
            periods.append(m.SoapChronicPrescriptionPeriod(
                case.visit_date, end, 0, raw_text=notice, printed_period_count=cycles))
            lines.append(notice)
        dose, unit, quantity = ("", "TAB", "") if route == "PO" else ("1", "DROP", "1")
        if liquid:
            dose, unit, quantity = "", "ML", ""
        text = " ".join(filter(None, (name, dose, unit if dose else "", route, frequency, f"{days} 天")))
        lines.append(text)
        rows.append(m.SoapMedication(name, dose, unit, route, frequency, str(days), quantity, raw_text=text,
                                     prescription_type="chronic" if period is not None else "regular",
                                     chronic_period_index=period))

    if case.visit_date == _FOLLOWUP:
        if case.mrn == "DEMO1":
            add("Eybelis", "OS", "QD")
        if case.mrn == "DEMO2":
            add("Anol Inj 20% 100ml(Mannitol)", "IV", days=1, liquid=True)
        add("Cosopt", "OU", "BID", cycles=3)
    else:
        add("Xalatan", "OU", "HS")
        if case.mrn == "DEMO1":
            add("Acetazolamide 250mg Tab", "PO", days=7)
            add("Alphagan P", "OD", "BID", cycles=2)
        if case.mrn == "DEMO2":
            add("Isosorbide Solution 70% 1ml", "PO", days=7, liquid=True)
    return m.SoapRecord(case, ("\n".join(lines),), medications=tuple(rows), present_sections=("MEDICATIONS",),
                        chronic_prescription_periods=tuple(periods))


def _tables(*days, glaucoma=False):
    if glaucoma:
        values = {"Va": (("0.6", "0.8"), ("0.7", "0.9")),
                  "VAcC": (("0.8", "0.9"), ("0.9", "1.0")),
                  "IOP": (("21", "19"), ("17", "16"))}
        return tuple(m.NumericTable(name, ("日期", "OD", "OS"),
                                    tuple((d.isoformat(), *rows[d == _FOLLOWUP]) for d in days))
                     for name, rows in values.items())
    return tuple(m.NumericTable(name, ("日期", "OD", "OS"),
                                tuple((d.isoformat(), values[d == _FOLLOWUP], "0.9") for d in days))
                 for name, values in (("Va", ("0.3", "0.5")), ("VAcC", ("0.5", "0.7"))))


def glaucoma_labels(mrn, day):
    if mrn == "DEMO2" and day == _FIRST:
        return (*_GLAUCOMA_EXAMS[:-1], "Pachometry", "Laser Iridotomy OD")
    return (*_GLAUCOMA_EXAMS, "眼科檢查文字說明")


def _orders(case, *, glaucoma=False):
    day = case.visit_date.isoformat()
    names = (*_EXAMS, _INJECTION) if case.visit_date == _FIRST else _EXAMS
    if glaucoma:
        names = glaucoma_labels(case.mrn, case.visit_date)
    return [m.ClinicalOrder(case.mrn, case.case_no, "O", name, day, day, status="完成",
                            report_ref=m.OrderReportRef(case.mrn, case.case_no, "O", str(i)))
            for i, name in enumerate(names, 1)]


def _report(ref, *, glaucoma=False):
    exam = int(ref.sequence_no)
    exams = _GLAUCOMA_EXAMS if glaucoma else _EXAMS
    number = (int(ref.case_no) - 1) * len(exams) + exam
    studies = (m.PacsStudyRef(ref.mrn, str(number)),) if exam <= len(exams) else ()
    eye = {2: "OD", 3: "OS"}.get(exam, "OU") if glaucoma else ("OU" if studies else "OD")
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
    glaucoma = getattr(controller, "glaucoma", False)
    procedure = "眼科青光眼手術 合成示範" if glaucoma else "IVI VABYSMO 6mg/0.05ml OD"
    events = partial(_orders, glaucoma=True) if glaucoma else _orders
    records = SimpleNamespace(
        get_visit_cases=_visits, get_soap=_glaucoma_soap if glaucoma else _soap,
        get_numeric_report=lambda case: m.NumericReport(case, _tables(case.visit_date, glaucoma=glaucoma)),
        get_numeric_history=lambda mrn, query: m.NumericHistoryReport(
            mrn, _tables(_FIRST, _FOLLOWUP, glaucoma=glaucoma)),
        get_surgery_history=lambda mrn, query: [
            m.PatientSurgeryRecord(mrn, _FOLLOWUP.isoformat(), "Trabeculectomy OS")
            if glaucoma and mrn == "DEMO2" else m.PatientSurgeryRecord(mrn, _FIRST.isoformat(), procedure)],
    )
    orders = SimpleNamespace(
        get_case_orders=events, get_order_report=partial(_report, glaucoma=True) if glaucoma else _report,
        get_pacs_study=_study,
        download_pacs_image=_image,
        get_order_history=lambda mrn, query, *, verified_cases: [
            order for case in verified_cases if case.section_code == "70"
            for order in events(case) if query.category == "*" or order.name == _INJECTION],
    )
    auth = SimpleNamespace(check=lambda only: m.AuthCheckReport(1, "demo", "", "OK", ()))
    sdk = SimpleNamespace(auth=auth, records=records, orders=orders)
    if not glaucoma:
        sdk.reviews = _retina_reviews(controller.mrns)
    return nullcontext(sdk)
