"""Portable IVI preauthorization records, using the same PCK cache as the workbench."""
from __future__ import annotations

from datetime import datetime

from vghks_sdk.core.errors import SDKError
from vghks_sdk.models.review import ReviewCasePart, ReviewCaseRef

from .retina_approval_cache import load_approvals
from .retina_download.special import _verify_fields, project_reviews, validate_review_orders
from .retina_ivi import review_summaries
from .retina_reviews import review_source

_CASE = ("application_date", "verify_code", "application_status", "processing_status")
_FIELDS = ("ApplyText", "OrderName", "VerifyCode", "ApplyStatus", "ApplyFinishFlag")
_ORDERS = ("OrderName", "NHINameE", "NewOrderName", "VerifyCode", "VerifyQty", "VerifyQtyUnit", "ApplyQtyUnit")
_INVALID = "事審資料與病人或申請案件不符。"


def _fields(source, allowed):
    values = {k: source[k] for k in allowed if k in source}
    if any(isinstance(value, (list, dict)) for value in values.values()):
        raise ValueError(_INVALID)
    return values


def _case(source, mrn, ref):
    if source["mrn"] != mrn or source["reference"]["apply_seq"] != ref.apply_seq:
        raise ValueError(_INVALID)
    keys = {k: source[k] for k in _CASE}
    if not all(isinstance(v, str) for v in keys.values()):
        raise ValueError(_INVALID)
    fields = source.get("fields", {})
    _verify_fields(fields, mrn, ref)
    return {**keys, "mrn": mrn, "reference": {"apply_seq": ref.apply_seq}, "fields": _fields(fields, _FIELDS)}


def _orders(source, mrn, ref):
    if source.get("mrn", mrn) != mrn or not isinstance(source["rows"], list) or type(source["total"]) is not int:
        raise ValueError(_INVALID)
    part = ReviewCasePart(ReviewCaseRef(source["reference"]["apply_seq"]), source["kind"],
                          tuple(source["rows"]), source["total"])
    validate_review_orders(part, mrn, ref, True)
    return {"mrn": mrn, "reference": {"apply_seq": ref.apply_seq}, "kind": "orders", "total": part.total,
            "rows": [_fields(row, _ORDERS) for row in part.rows]}


def _project(mrn, source):
    """Allow only the clinical fields used by review_summaries, never raw PCK links or unrelated cases."""
    records, seen = [], set()
    for row in source["records"]:
        seq = row["apply_seq"]
        ref = ReviewCaseRef(seq)
        if seq in seen or row["category"] not in {"ophthalmology", "ivi_candidate"}:
            raise ValueError(_INVALID)
        seen.add(seq)
        case = _case(row["case"], mrn, ref)
        detail = row["detail"]
        if detail is not None and detail != {}:
            detail = _case(detail, mrn, ref)
            if any(case[k] != detail[k] for k in _CASE):
                raise ValueError(_INVALID)
        orders = _orders(row["orders"], mrn, ref) if row["orders"] is not None else None
        if source["status"] == "complete" and (orders is None or detail is None):
            raise ValueError(_INVALID)
        item = {"apply_seq": seq, "category": row["category"], "case": case, "detail": detail, "orders": orders}
        if review_summaries({"reviews": {"records": [item]}}):
            records.append(item)
    return {"mrn": mrn, "status": source["status"], "observed_at": source["observed_at"], "records": records}


def collect(patient):
    """Run inside the existing eye_export queue, yielding between fully saved applications."""
    mrn = patient.mrn
    if not mrn.isdigit():
        patient.counts["approvals_skipped"] += 1
        return
    yield "核對 IVI 事審清單"
    patient.check()
    with patient.attempt("approvals"):
        yield from _collect(patient)


def _collect(patient):
    mrn = patient.mrn
    cache = load_approvals(patient.app, mrn)
    preview = cache.preview()
    if patient.online and (not preview or preview["status"] != "complete"):
        with review_source(patient.app, cache, patient.readiness, lambda **_: patient.check()) as (index, part):
            total = index["source_count"]
            for position, row in enumerate(index["records"], 1):
                yield f"核對事審 {position} / {total}"
                patient.check()
                project_reviews({"source_count": 1, "records": [row]}, part, part)
        # Re-read the stored decision and matching parts exactly as the ZIP writer will.
        patient.check()
        cache = load_approvals(patient.app, mrn)
        preview = cache.preview()
    if not preview:
        patient.issue("approvals", "MISSING")
        return
    if preview["status"] != "complete":
        patient.issue("approvals", "PARTIAL")
    result = _project(mrn, dict(preview, observed_at=cache.latest_at))
    patient.counts["approvals"] = len(result["records"])
    if not patient.online:
        patient.data["approvals"] = result


def restore(mrn, source):
    """Rebind each application, decision and order grid before exposing it to the local IVI reader."""
    try:
        status, records = source["status"], source["records"]
        if source["mrn"] != mrn or not mrn.isdigit() or not isinstance(records, list):
            raise ValueError(_INVALID)
        if status not in {"partial", "complete"} or datetime.fromisoformat(source["observed_at"]).tzinfo is None:
            raise ValueError(_INVALID)
        if any(row["orders"] is not None and row["orders"]["mrn"] != mrn for row in records):
            raise ValueError(_INVALID)
        result = _project(mrn, source)
        if len(result["records"]) != len(records):
            raise ValueError(_INVALID)
        return result
    except (SDKError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError(_INVALID) from exc
