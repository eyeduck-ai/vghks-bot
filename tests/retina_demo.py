"""Synthetic SDK and patient rows shared by the IVI integration tests."""
import hashlib
from base64 import b64decode
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

from vghks_sdk import models as m

from vghks_bot.retina_case import EXAMS
from vghks_bot.retina_download.archive import checkpoints, encoded, filtered
from vghks_bot.retina_download.collect import Patient, _case_payload, _eye_cases, _history
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_download.orders import collect_orders, scan_orders
from vghks_bot.retina_download.special import (
    collect_surgery,
    project_reviews,
    validate_review_detail,
    validate_review_index,
    validate_review_orders,
)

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


def patient(job, sdk, cache, slot, mrn, *, selected=True, skipped=False):
    """Build a v1 row from the same synthetic SDK records as the live queue tests."""
    if skipped:
        return {"mrn": mrn, "status": "skipped", "issues": [], "date_range": [],
                "counts": {}, "files": []}
    ctx = Patient(job, sdk, cache, slot, mrn)
    visits = ctx.verify()
    ctx.cases = _eye_cases(visits)
    ctx.payload["visits"] = [
        {"visit": m.to_jsonable(case), "soap": _case_payload(ctx, case, "soap"),
         "numeric": _case_payload(ctx, case, "numeric")} for case in ctx.cases
    ]
    ctx.payload["numeric_history"] = _history(ctx)
    ctx.payload["surgery"] = collect_surgery(ctx)
    orders = scan_orders(ctx, visits, ctx.cases)
    ctx.payload["orders"] = collect_orders(ctx, orders, set(EXAMS) if selected else set())
    reviews = sdk.reviews
    index = validate_review_index(reviews.get_cases(m.ReviewCaseFilter(mrn=mrn)), mrn)
    ctx.payload["reviews"] = project_reviews(
        index, lambda ref, eye: validate_review_orders(reviews.get_orders(ref), mrn, ref, eye),
        lambda ref: validate_review_detail(reviews.get_case(ref), mrn, ref))
    return filtered(ctx.result(), export=True)


SUBJECTS = ("DEMO1", "DEMO2", "DEMO3", "DEMO4")


def legacy_bundle(folder):
    """Construct the historical four-slot ZIP layout solely from test records."""
    job = Job(folder, SUBJECTS)
    path = folder / "legacy.zip"
    files, patients = {}, []
    with (connect(None, job) as sdk, checkpoints(folder, "synthetic") as cache,
          ZipFile(path, "w") as archive):
        for slot, mrn in enumerate(SUBJECTS, 1):
            row = patient(job, sdk, cache, slot, mrn, selected=slot == 1, skipped=slot > 2)
            name = f"patients/{slot:02}/patient.json"
            payload = encoded(row)
            archive.writestr(name, payload, compress_type=ZIP_DEFLATED)
            files[name] = {"sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload)}
            summary = {k: row[k] for k in ("mrn", "status", "counts", "date_range", "issues")}
            patients.append({"path": name, **summary})
            for item in row["files"]:
                archive.write(cache.root / item["path"], item["path"])
                files[item["path"]] = {"size": item["size"], "sha256": item["sha256"]}
        manifest = {"format": "retina-offline-v1", "demo": True, "selected": list(EXAMS),
                    "patients": patients, "files": files}
        archive.writestr("manifest.json", encoded(manifest), compress_type=ZIP_DEFLATED)
    return path
