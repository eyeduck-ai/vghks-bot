"""Verified order selection and serial, resumable PRQ attachment retrieval.

Navigation references live in the local read cache only. The clinical result
contains the source visit, text, ordered attachment manifest and coverage.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
from datetime import date
from functools import partial

from vghks_sdk import ConfigurationError
from vghks_sdk.models import (
    BinaryAsset,
    ClinicalOrder,
    OrderDetail,
    OrderDetailRef,
    OrderHistoryFilter,
    OrderReport,
    OrderReportRef,
    PacsImageRef,
    PacsStudy,
    PacsStudyRef,
    VisitCase,
    to_jsonable,
)
from vghks_sdk.order_status import classify_order_execution
from vghks_sdk.parsing.assets import parse_binary_asset

from ..analysis_numeric import iso_day
from ..sdk_orders import pdf_reference
from ..settings import today
from ..tool_policy import ORDER_SCOPE
from . import shared_orders
from .archive import digest, visit_key

_DEFAULT = re.compile(
    r"(?<![a-z0-9])(?:micro\s*sonography|f\s*a\s*g|fundus colou?r photo picture)(?![a-z0-9])"
)
_IVI = re.compile(
    r"(?<![a-z])(?:ivi(?:e[28]|[vlo])?|intra\s*vit(?:reous|real)\s*(?:inj(?:ection)?s?|implant)"
    r"|vabysmo|faricimab|eylea|aflibercept|lucentis|ranibizumab|ozurdex)(?![a-z])"
    r"|玻璃體腔?內?(?:藥物)?(?:注射|植入)"
)
_EYE_SURGERY = re.compile(
    r"眼科手術|玻璃體切除|鞏膜扣壓|\b(?:vitrectomy|phacoemulsification|scleral buckling)\b"
)
_SURGERY = re.compile(
    r"手術(?:紀錄|記錄|報告)|\b(?:op|operative|operation|surgical|surgery) (?:notes?|records?|reports?)\b"
)
_TECHNICAL = re.compile(
    r"^(?:password|passwd|username|user_id|cookie|authorization|hid|ssid|keyone|keytwo|"
    r"keythree|session(?:_?id)?|(?:access_?)?token|href|(?:img_?)?url|file_?path)$", re.I
)


def selection_key(name: str) -> str:
    """Group cosmetic variations without discarding the hospital's label."""
    text = unicodedata.normalize("NFKC", name).casefold()
    return re.sub(r"[\s_,.()/-]+", " ", text).strip()


def default_selected(name: str) -> bool:
    return bool(_DEFAULT.search(selection_key(name)))


def automatic(name: str) -> bool:
    label = selection_key(name)
    return bool(_IVI.search(label) or _EYE_SURGERY.search(label) or _SURGERY.search(label))


def _patient_exam(name):
    # A generic surgical report still requires eye provenance. Retinal exams
    # and IVI orders identify their own specialty in a patient history.
    label = selection_key(name)
    return bool(_DEFAULT.search(label) or _IVI.search(label) or _EYE_SURGERY.search(label))


def attachment_key(ref) -> str:
    """Shared per-patient cache key for PDF references from orders or surgery."""
    return digest(to_jsonable(ref))


def _context(item):
    return item.mrn, item.case_type, item.case_no


def _links(item):
    """Whitelist just the SDK references needed by later reads."""
    if isinstance(item, ClinicalOrder):
        refs = {"detail": [item.detail_ref], "report": [item.report_ref],
                "study": [item.pacs_ref], "pdf": item.pdf_refs}
    elif isinstance(item, PacsStudy):
        refs = {"image": item.images}
    else:
        refs = {"report": getattr(item, "report_refs", ()),
                "study": item.pacs_refs, "pdf": item.pdf_refs}
    return {kind: [to_jsonable(ref) for ref in values if ref is not None]
            for kind, values in refs.items()}


def _attachment_owners(groups):
    """An independent case-level attachment can identify a history row with no case number."""
    owners = {}
    for row in groups.values():
        if row["case_type"] != "O" or not row["case_no"]:
            continue
        owner = (row["id"], row["case_no"], selection_key(row["name"]), row["order_date"])
        for kind in ("pdf", "study"):
            for ref in row["_links"][kind]:
                key = digest(ref)
                if owners.setdefault(key, owner) != owner:
                    owners[key] = None  # Shared between orders: no unambiguous match.
    return owners


def _match_attachment(item, owners):
    keys = [attachment_key(ref) for ref in (item.pacs_ref, *item.pdf_refs) if ref]
    matches = {owners[key] for key in keys if key in owners}
    if len(matches) != 1 or None in matches or item.case_type != "O":
        return None
    key, case_no, name, day = matches.pop()
    if name == selection_key(item.name) and (not day or not item.order_date or day == item.order_date):
        return key, replace(item, case_no=case_no)
    return None


def _index(fetch, source, contexts, eye_ids, case=None, owners=None, *, mrn):
    result = fetch()
    if not isinstance(result, list):
        raise ValueError("ORDER_INDEX_INVALID")
    issues = [issue.code for issue in getattr(result, "issues", ())]
    rows = []
    for item in result:
        if not isinstance(item, ClinicalOrder) or not item.name.strip():
            issues.append("ORDER_ROW_INVALID")
            continue
        # A history row may use the current MRN for a visit under an older MRN.
        # Resolve it only through one unambiguous entry in the patient's index.
        matched_id = None
        if case:
            if _context(case) != _context(item):
                issues.append("ORDER_CASE_MISMATCH")
                continue
            visit = case
        else:
            if not item.case_no and owners:
                match = _match_attachment(item, owners)
                if match:
                    matched_id, item = match
            matches = contexts.get(_context(item), {})
            visit = next(iter(matches.values())) if len(matches) == 1 else None
            if visit is None and item.mrn != mrn:
                if automatic(item.name) or default_selected(item.name):
                    issues.append("ORDER_CASE_UNVERIFIED")
                continue
            if (not visit or visit.identity not in eye_ids) and not _patient_exam(item.name):
                continue
        if any(ref and _context(ref) != _context(item)
               for ref in (item.detail_ref, item.report_ref)):
            issues.append("ORDER_REF_CASE_MISMATCH")
            continue
        if any(ref and ref.mrn != item.mrn for ref in (item.pacs_ref, *item.pdf_refs)):
            issues.append("ORDER_REF_MRN_MISMATCH")
            continue
        links = _links(item)
        nav = item.detail_ref or item.report_ref
        sequence = nav.sequence_no if nav else ""
        # Without a sequence number, distinct PACS studies on the same day
        # must not collapse into one order.
        # A patient-scoped history row need not have a corresponding visit.
        # Preserve the SDK's own identifiers and never fabricate a visit date.
        identity = visit.identity if visit else (*_context(item), "", "")
        key = matched_id or digest([identity, sequence or links,
                                    selection_key(item.name), item.order_date])
        rows.append({
            "id": key, "mrn": mrn, "source_mrn": identity[0],
            "case_type": identity[1], "case_no": identity[2],
            "visit_date": identity[3], "section_code": identity[4], "sequence_no": sequence,
            "name": item.name, "order_date": item.order_date, "execution_date": item.execution_date,
            "status": item.status, "fee_code": item.report_ref.fee_code if item.report_ref else "",
            "sources": [source], "_links": links,
        })
    return {"rows": rows, "issues": list(dict.fromkeys(issues))}


def _merge(groups, row, *, keep_status=False):
    current = groups.get(row["id"])
    if not current:
        groups[row["id"]] = row
        return
    for source in row["sources"]:
        if source not in current["sources"]:
            current["sources"].append(source)
    for kind, refs in row["_links"].items():
        for ref in refs:
            if ref not in current["_links"][kind]:
                current["_links"][kind].append(ref)
    for field in ("execution_date", "fee_code", "status"):
        if not current[field]:
            current[field] = row[field]
    if current["name"] != row["name"]:
        aliases = current.setdefault("name_variants", [current["name"]])
        if row["name"] not in aliases:
            aliases.append(row["name"])
    if not keep_status and classify_order_execution(current["status"]) == "NOT_EXECUTED" and row["status"]:
        current["status"] = row["status"]


def _order_day(row):
    return iso_day(row.get("execution_date")) or iso_day(row.get("order_date")) or row.get("visit_date")


def _row_identity(row):
    return tuple(row.get(field) for field in ("source_mrn", "case_type", "case_no", "visit_date", "section_code"))


def scan_orders(ctx, visits, eye_cases, *, in_range=lambda day: True, history=True,
                refresh_day="", refresh_end="", visit_day="", prior=(), refresh_history=False) -> list[dict]:
    """Read case indexes in stages. A live refresh bypasses index caches.

    Supply all eye cases for cross-visit execution matching. A final history pass
    can seed its attachment owners from earlier rows without re-reading cases.
    The execution window can begin before the prescribing visit selected by
    visit_day, for example to include exams performed between clinic visits.
    """
    contexts = defaultdict(dict)
    verified = []
    for case in visits:
        if not isinstance(case, VisitCase) or case.patient_mrn != ctx.mrn:
            ctx.issue("order_index", "visits", "ORDER_PATIENT_MISMATCH")
            return []
        if not case.case_no or not case.mrn:
            continue
        verified.append(case)
        for source_mrn in {case.mrn, ctx.mrn}:
            contexts[source_mrn, case.case_type, case.case_no][case.identity] = case
    eyes = {}
    for case in eye_cases:
        if (not isinstance(case, VisitCase) or case.case_type != "O"
                or contexts.get(_context(case), {}).get(case.identity) != case):
            ctx.issue("order_index", "eyes", "ORDER_CASE_UNVERIFIED")
            continue
        eyes[case.identity] = case
    groups = {}
    for row in prior:
        if row.get("mrn") != ctx.mrn:
            ctx.issue("order_index", "prior", "ORDER_PATIENT_MISMATCH")
            continue
        identity = _row_identity(row)
        history_only = (identity[0] == ctx.mrn and identity[3:] == ("", "")
                        and set(row["sources"]) <= {"*", "OR"})
        if ((identity not in contexts.get(identity[:3], {}) and not history_only)
                or identity not in eyes and not _patient_exam(row["name"])):
            ctx.issue("order_index", "prior", "ORDER_CASE_UNVERIFIED")
            continue
        _merge(groups, deepcopy(row), keep_status=True)
    # Protect today's live result from a stale full-history cache. Earlier
    # case indexes may still need history to resolve an unexecuted status.
    current_day = today().isoformat()
    refreshed_ids = {key for key, row in groups.items() if _order_day(row) == current_day}
    shared_scope = None
    if shared_orders.enabled(ctx):
        from .shared_index import OrderScope, shared_index

        shared_scope = OrderScope(ctx, verified)
    else:
        refresh_day = ""
    refresh_end = refresh_end or refresh_day

    def read(kind, key, source, operation, case=None, owners=None):
        options = {}
        if shared_scope is not None:
            operation = partial(shared_index, shared_scope, operation, source, case,
                                refresh_day=refresh_day, refresh_end=refresh_end, refresh_history=refresh_history)
            options["shared"] = True
        index = partial(_index, operation, source, contexts, eyes, case, owners, mrn=ctx.mrn)
        data = ctx.read(kind, key, index, **options)
        if data is None:
            return
        for code in data["issues"]:
            ctx.issue(kind, key, code)
        for row in data["rows"]:
            if refresh_day and not refresh_day <= (_order_day(row) or "") <= refresh_end:
                continue
            _merge(groups, row, keep_status=row["id"] in refreshed_ids)

    for case in eyes.values():
        if not in_range(case.identity[3]) or (refresh_day and case.identity[3] != (visit_day or refresh_day)):
            continue
        read("case_orders", visit_key(case), "case",
             partial(ctx.sdk.orders.get_case_orders, case), case)
    if history and (not refresh_day or refresh_end == current_day):
        owners = _attachment_owners(groups)
        scope = digest([ORDER_SCOPE, sorted(c.identity for c in verified), sorted(eyes), owners])
        # The SDK's order_date is a local filter on the prescription date.
        # Bound the server request instead, retaining older orders executed since
        # the visit. Ask once for the inclusive period, within the SDK limit.
        lookback = "all"
        if refresh_day:
            days = (date.fromisoformat(refresh_end) - date.fromisoformat(refresh_day)).days + 1
            lookback = min(days, OrderHistoryFilter().lookback_days)
        for category in (("*",) if refresh_day else ("*", "OR")):
            query = OrderHistoryFilter(category=category, lookback_days=lookback)
            read("order_history", [category, scope], category, partial(
                ctx.sdk.orders.get_order_history, ctx.mrn, query,
                verified_cases=verified), owners=owners)
    return list(groups.values())


_REFS = {"detail": OrderDetailRef, "report": OrderReportRef, "study": PacsStudyRef,
         "image": PacsImageRef, "pdf": pdf_reference}
_READS = {"detail": ("get_order_detail", OrderDetail), "report": ("get_order_report", OrderReport),
          "study": ("get_pacs_study", PacsStudy)}


def _validated_fields(fields, ref):
    result = {}
    for label, value in fields.items():
        key = label.strip(" \t:：")
        if _TECHNICAL.fullmatch(key):
            continue
        if key.casefold() in {"mrn", "patient_mrn", "hhisnum", "病歷號", "病歷號碼"}:
            if value and str(value).strip() != ref.mrn:
                raise ValueError("ORDER_FIELD_PATIENT_MISMATCH")
        if key.casefold() in {"caseno", "case_no", "就診號"}:
            if value and str(value).strip() != ref.case_no:
                raise ValueError("ORDER_FIELD_CASE_MISMATCH")
        result[label] = value
    return result


def _read_branch(ctx, kind, ref, *, refresh=False):
    method, expected = _READS[kind]
    value = shared_orders.fetch(ctx, method, ref, refresh=refresh)
    if not isinstance(value, expected) or value.reference != ref:
        raise ValueError("ORDER_RESPONSE_REF_MISMATCH")
    result = {"_links": _links(value), "issues": []}
    if isinstance(value, PacsStudy):
        result.update(status=value.data_status, image_count=len(value.images),
                      empty_reason=value.empty_reason)
        if not value.images and value.data_status != "EMPTY":
            result["issues"].append("PACS_RESULT_UNKNOWN")
        if any(img.mrn != ref.mrn or img.request_no != ref.request_no for img in value.images):
            result["issues"].append("PACS_REF_REQUEST_MISMATCH")
    else:
        result["fields"] = _validated_fields(value.fields, ref)
        # Flag partial responses before the cache accepts the branch. Valid
        # siblings can still be read now; invalid links are rejected in discover.
        if any(r.mrn != ref.mrn for r in (*value.pdf_refs, *value.pacs_refs)):
            result["issues"].append("ORDER_REF_MRN_MISMATCH")
        if any(_context(r) != _context(ref) for r in getattr(value, "report_refs", ())):
            result["issues"].append("ORDER_REF_CASE_MISMATCH")
        if isinstance(value, OrderReport):
            result.update(text=value.report_text, status=value.report_data_status,
                          fee_code=ref.fee_code, notes=list(value.text_extraction_notes))
            if value.text_extraction_notes or value.report_data_status in {
                "PARTIAL", "UNPARSED", "TEXT_UNPARSED"
            }:
                result["issues"].append("ORDER_REPORT_TEXT_PARTIAL")
    return result


def _download(ctx, kind, ref):
    method, mime = (("download_pdf", "application/pdf") if kind == "pdf"
                    else ("download_pacs_image", "image/jpeg"))
    asset = shared_orders.fetch(ctx, method, ref, mime=mime)
    if not isinstance(asset, BinaryAsset) or asset.media_type != mime:
        raise ValueError("ORDER_ASSET_FORMAT_INVALID")
    return parse_binary_asset(asset.content, media_type=mime)


def collect_soap_scans(ctx, case, soap):
    """An old outpatient SOAP can contain only a scanned note."""
    attachments = soap["attachments"] = []
    for raw in soap["soap_structure"].get("scanned_pdf_refs", []):
        try:
            ref = pdf_reference(**raw)
            if ref.mrn != case.mrn:
                raise ValueError()
        except (ValueError, TypeError, KeyError, ConfigurationError):
            ctx.issue("soap", visit_key(case), "SOAP_PDF_REF_INVALID")
            soap["issues"].append("SOAP_PDF_REF_INVALID")
            continue
        asset = ctx.asset("pdf", attachment_key(ref), partial(_download, ctx, "pdf", ref))
        if asset is None:
            soap["issues"].append("SOAP_PDF_DOWNLOAD_FAILED")
        else:
            attachments.append(asset)
            soap["status"] = "available"


def _collect(ctx, order, selected, refreshed=None):
    row = {k: v for k, v in order.items() if k != "_links"}
    mandatory = automatic(row["name"])
    row.update(details=[], reports=[], studies=[], attachments=[], issues=[],
               selection="automatic" if mandatory else
               "selected" if selection_key(row["name"]) in selected else "unselected")
    if row["selection"] == "unselected":
        return dict(row, report_status="unselected")
    if classify_order_execution(row["status"]) == "NOT_EXECUTED":
        return dict(row, report_status="not_executed")

    # Insertion order is the original discovery order. Repeated references in
    # case/history/detail/report point to a single read and one attachment slot.
    pending = {kind: {} for kind in _REFS}

    def discover(links, parent=None):
        # The IVI record keeps opaque child IDs, never the PRQ links.
        children = {}
        for kind, targets in links.items():
            for index, raw in enumerate(targets, 1):
                try:
                    ref = _REFS[kind](**raw)
                except (TypeError, KeyError, ValueError, ConfigurationError):
                    code = "ORDER_REF_INVALID"
                else:
                    if ref.mrn not in {row["mrn"], row["source_mrn"]} or (
                            parent and ref.mrn != parent.mrn):
                        code = "ORDER_REF_MRN_MISMATCH"
                    elif kind in {"detail", "report"} and (
                            ref.case_no != row["case_no"] or ref.case_type != row["case_type"]):
                        code = "ORDER_REF_CASE_MISMATCH"
                    elif kind == "image" and (not isinstance(parent, PacsStudyRef) or
                                              ref.request_no != parent.request_no):
                        code = "PACS_REF_REQUEST_MISMATCH"
                    else:
                        child = attachment_key(ref)
                        pending[kind].setdefault(child, (ref, index, parent))
                        children.setdefault(kind, {})[child] = None
                        continue
                if code not in row["issues"]:
                    row["issues"].append(code)
                    ctx.issue("order_link", row["id"], code)

        return {kind: list(keys) for kind, keys in children.items()}

    row["links"] = discover(order["_links"])
    has_content = False
    options = {"shared": True} if shared_orders.enabled(ctx) else {}
    for kind in _READS:
        for key, (ref, _, _) in pending[kind].items():
            refresh = refreshed is not None and (kind, key) not in refreshed
            data = ctx.read(kind, key, partial(_read_branch, ctx, kind, ref, refresh=refresh), **options)
            if data is None:
                row["issues"].append(f"ORDER_{kind.upper()}_FAILED")
                continue
            if refresh and not data["issues"]:
                refreshed.add((kind, key))
            for code in data["issues"]:
                row["issues"].append(code)
                ctx.issue(kind, key, code)
            part = {k: v for k, v in data.items() if k != "_links"}
            part["id"] = key
            part["links"] = discover(data["_links"], ref)
            row["studies" if kind == "study" else kind + "s"].append(part)
            has_content |= bool(data.get("text") or data.get("fields"))
    for kind in ("image", "pdf"):
        for key, (ref, index, parent) in pending[kind].items():
            item = {"id": key, "kind": kind, "ordinal": len(row["attachments"]) + 1}
            if kind == "image":
                item.update(study_id=attachment_key(parent), study_position=index)
            asset = ctx.asset(kind, key, partial(_download, ctx, kind, ref))
            if asset is None:
                item["status"] = "failed"
                row["issues"].append(f"ORDER_{kind.upper()}_FAILED")
            else:
                item.update(asset, status="ready")
                has_content = True
            row["attachments"].append(item)
            on_attachment = getattr(ctx, "on_attachment", None)
            if item["status"] == "ready" and callable(on_attachment):
                on_attachment(row)
    if row["issues"]:
        row["report_status"] = "partial" if has_content else "failed"
    else:
        row["report_status"] = "ready" if has_content else "no_data"
    # A missing link or a text-only response cannot establish that a previous
    # image has been withdrawn. Accept an explicitly empty PACS study instead.
    row["manifest_complete"] = not row["issues"] and bool(
        row["attachments"] or (row["studies"] and all(s["status"] == "EMPTY" for s in row["studies"])))
    return row


def collect_orders(ctx, orders, selected, *, refresh_day="", refresh_end="", unchanged=()) -> list[dict]:
    """Keep the whole scoped index. Fetch only chosen and mandatory reports."""
    names = {selection_key(label) for label in selected}
    output = []
    refreshed = set() if refresh_day and shared_orders.enabled(ctx) else None
    for order in orders:
        if order.get("mrn") != ctx.mrn:
            ctx.issue("order_index", "selection", "ORDER_PATIENT_MISMATCH")
            continue
        # An unchanged order still goes through the shared validators and
        # attachment checks, so missing or damaged resources can be repaired.
        refresh = (refreshed is not None and order["id"] not in unchanged
                   and refresh_day <= (_order_day(order) or "") <= (refresh_end or refresh_day))
        day_reads = refreshed if refresh else None
        if hasattr(ctx, "observe_read"):
            ctx.report_target = {"order": order["id"], "date": order["visit_date"],
                                 "history": "case" not in order["sources"]}
        try:
            output.append(_collect(ctx, order, names, day_reads))
        finally:
            if hasattr(ctx, "observe_read"):
                ctx.report_target = None
    return output
