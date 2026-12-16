"""Patient-scoped PRQ operation notes and PCK preauthorization records."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict, deque
from copy import copy

from bs4 import BeautifulSoup
from vghks_sdk.adapters.prq import PrqAdapter
from vghks_sdk.models import BinaryAsset, PdfAttachmentRef, SurgeryHistoryFilter, to_jsonable
from vghks_sdk.models.review import ReviewCaseFilter, ReviewCaseRef
from vghks_sdk.parsing.assets import parse_binary_asset
from vghks_sdk.parsing.common import normalize_inline_text
from vghks_sdk.services.records import RecordsService

from .orders import attachment_key

# These are *collection* labels. A matching review or note is not itself proof
# that an injection took place, nor that the billed drug was administered.
_IVI = re.compile(
    r"(?<![a-z])ivi(?:e[28]|[vlo])?(?![a-z])|intra[\s-]*vitr"
    r"|玻璃[體体](?:腔)?(?:內)?(?:藥物)?(?:注射|植入)"
    r"|vabysmo|faricimab|eylea|aflibercept|lucentis|ranibizumab|ozurdex"
)
_EYE = re.compile(
    r"眼科|視網膜|黃斑|玻璃體|眼底|白內障|青光眼|水晶體|眼瞼|眼球|眼內|眼眶|眼外肌|斜視"
    r"|角膜|結膜|鞏膜|虹膜|睫狀體|視神經|脈絡膜|淚管|淚囊|翼狀贅片"
    r"|ophthalm|retina|macula|vitrect|keratoplasty|cornea|glaucoma|cataract|phaco"
    r"|ocular|scleral|pterygium|trabecul|conjunctiv|cyclophoto|eyelid|blepharo|dacryo"
    r"|strabismus|endolaser|\b(?:ppv|iol|prp\s+(?:od|os|ou))\b"
)


def _category(*values):
    text = unicodedata.normalize("NFKC", " ".join(str(v) for v in values if v)).casefold()
    if _IVI.search(text):
        return "ivi_candidate"
    if _EYE.search(text):
        return "ophthalmology"
    return ""


def _result(index=None):
    if index is None:
        return {"status": "unavailable", "source_count": None, "records": []}
    return {"status": "partial" if index.get("issues") else "complete",
            "source_count": index["source_count"], "records": []}


class _SurgeryTitles:
    """Observe the one SDK history response without modifying the shared session.

    The pinned parser retains procedure text and PDF buttons but drops HTML
    tooltips. Only the procedure and operation-note cells can supply titles.
    """

    def __init__(self, runtime):
        self.runtime = runtime
        self.titles = defaultdict(deque)

    def __getattr__(self, name):
        return getattr(self.runtime, name)

    def request_text(self, spec, url, **kwargs):
        html = self.runtime.request_text(spec, url, **kwargs)
        if spec.key == "prq.surgery_history":
            self._read_titles(html)
        return html

    def _read_titles(self, html):
        self.titles.clear()
        soup = BeautifulSoup(html, "html.parser")
        table = next((t for t in soup.find_all("table") if len(t.find_all("th")) >= 8), None)
        if table is None:
            return  # The SDK reports invalid response structures.
        for row in table.find_all("tr")[1:]:
            cells = row.find_all("td", recursive=False)
            if len(cells) < 2 or not any(c.get_text(strip=True) for c in cells):
                continue
            key = tuple(normalize_inline_text(c.get_text(" ", strip=True)) for c in cells[:2])
            labels = [normalize_inline_text(node["title"]) for cell in cells[1:3]
                      for node in (cell, *cell.find_all(title=True)) if node.has_attr("title")]
            # The SDK sorts by date, preserving source order for equal dates.
            self.titles[key].append(list(dict.fromkeys(filter(None, labels))))


def surgery_index(sdk, mrn):
    """Read the PRQ history and titles once. Record PDFs are a separate acquisition."""
    records = sdk.records
    adapter = getattr(records, "_adapter", None)
    titles = None
    if isinstance(adapter, PrqAdapter):
        # Keep the configured adapter's explicit access-review prompt and the
        # shared throttle intact. Only this operation observes the title text.
        observed = copy(adapter)
        titles = _SurgeryTitles(adapter.runtime)
        observed.runtime = titles
        records = RecordsService(observed)
    history = records.get_surgery_history(mrn, SurgeryHistoryFilter(lookback_days="all"))
    index = {"mrn": mrn, "source_count": len(history), "records": [], "issues": []}
    for row in history:
        if row.mrn != mrn:
            raise ValueError("SURGERY_PATIENT_MISMATCH")
        queue = titles.titles.get((row.surgery_date, row.procedure)) if titles else None
        labels = queue.popleft() if queue else []
        category = _category(row.procedure, *labels)
        if not category:
            continue
        issues = list(row.surgery_record_issues)
        refs = []
        for ref in row.surgery_record_refs:
            if ref.mrn != mrn:
                raise ValueError("SURGERY_REF_MISMATCH")
            refs.append(to_jsonable(ref))
        if row.surgery_record_available and not refs and not issues:
            issues.append("SURGERY_NOTE_REF_MISSING")
        index["issues"].extend(issues)
        index["records"].append({
            "surgery_date": row.surgery_date, "procedure": row.procedure, "titles": labels,
            "category": category, "surgery_record_available": row.surgery_record_available,
            "refs": refs, "issues": issues,
        })
    return index


def _download_note(ctx, reference):
    ref = PdfAttachmentRef(**reference)
    if ref.mrn != ctx.mrn:
        raise ValueError("SURGERY_REF_MISMATCH")
    asset = ctx.sdk.records.download_surgery_record(ref)
    if not isinstance(asset, BinaryAsset) or asset.media_type != "application/pdf":
        raise ValueError("SURGERY_NOTE_FORMAT_INVALID")
    return parse_binary_asset(asset.content, media_type=asset.media_type)


def collect_surgery(ctx, *, in_range=lambda day: True):
    """Get all matching patient operation notes, independent of surgeon or schedule."""
    if getattr(ctx, "dedicated", None) is not None:
        def shared_index():
            # IVI defers PDFs until after a potentially long image pass. Keep
            # the exact index already verified in this patient's run.
            ctx.dedicated.check("analysis")
            if getattr(ctx, "_surgery_index", None) is not None:
                ctx.controller.increment("cached")
                return ctx._surgery_index
            acquired = ctx.resources.surgery_index(ctx.mrn, dedicated=ctx.dedicated)
            if not acquired.value.get("issues"):
                ctx._surgery_index = acquired.value
            if acquired.source != "network":
                ctx.controller.increment("cached")
            return acquired.value
        index = ctx.read("surgery_index", "all", shared_index, shared=True)
    else:
        index = ctx.read("surgery_index", "all", lambda: surgery_index(ctx.sdk, ctx.mrn))
    result = _result(index)
    if index is None:
        return result
    for code in dict.fromkeys(index["issues"]):
        ctx.issue("surgery_index", "all", code)
    for item in index["records"]:
        row = {k: v for k, v in item.items() if k != "refs"}
        row.update(issues=list(item["issues"]), attachments=[])
        for ref in item["refs"] if in_range(item["surgery_date"]) else ():
            asset = ctx.asset("pdf", attachment_key(ref), lambda ref=ref: _download_note(ctx, ref))
            if asset is None:
                row["issues"].append("SURGERY_NOTE_DOWNLOAD_FAILED")
                result["status"] = "partial"
            else:
                row["attachments"].append(asset)
        result["records"].append(row)
    return result


def _verify_review(row, mrn, ref):
    if row.mrn != mrn or row.reference != ref:
        raise ValueError("REVIEW_IDENTITY_MISMATCH")
    _verify_fields(row.fields, mrn, ref)


def _verify_fields(fields, mrn, ref):
    for key, value in fields.items():
        name = key.strip().casefold()
        if (name in {"patno", "mrn", "patient_mrn", "hhisnum", "病歷號", "病歷號碼"}
                and value not in ("", None) and str(value).strip() != mrn):
            raise ValueError("REVIEW_PATIENT_MISMATCH")
        if name == "applyseq" and str(value).strip() != ref.apply_seq:
            raise ValueError("REVIEW_CASE_MISMATCH")


def validate_review_index(cases, mrn):
    """Bind each unfiltered preauthorization result to the requested patient."""
    records = []
    seen = set()
    for case in cases:
        _verify_review(case, mrn, case.reference)
        if case.reference.apply_seq in seen:
            raise ValueError("REVIEW_INDEX_DUPLICATE")
        seen.add(case.reference.apply_seq)
        category = _category(case.department, *case.fields.values())
        if not category and case.department.strip() == "70":
            category = "ophthalmology"
        # Codes used by the insurer may differ from PRQ. Check the order names
        # before collecting the full case for an unknown department.
        summary = to_jsonable(case)
        if not category:
            summary.pop("fields")
        records.append({"apply_seq": case.reference.apply_seq, "category": category,
                        "case": summary})
    return {"source_count": len(cases), "records": records}


def validate_review_orders(part, mrn, ref, known_eye):
    if part.reference != ref or part.kind != "orders" or part.total != len(part.rows):
        raise ValueError("REVIEW_ORDERS_MISMATCH")
    for row in part.rows:
        _verify_fields(row, mrn, ref)
    category = _category(*(value for row in part.rows for value in row.values()))
    return {"category": category, "orders": to_jsonable(part) if known_eye or category else None}


def validate_review_detail(case, mrn, ref):
    _verify_review(case, mrn, ref)
    return to_jsonable(case)


def collect_reviews(ctx):
    """Retrieve PCK cases via PatNo alone, then follow validated application IDs."""
    if not ctx.ensure("review"):
        return _result()
    index = ctx.read("review_index", "all", lambda: validate_review_index(
        ctx.sdk.reviews.get_cases(ReviewCaseFilter(mrn=ctx.mrn)), ctx.mrn))

    def orders(ref, known_eye):
        return ctx.read("review_orders", [ref.apply_seq, known_eye], lambda: validate_review_orders(
            ctx.sdk.reviews.get_orders(ref), ctx.mrn, ref, known_eye))

    def detail(ref):
        return ctx.read("review_detail", ref.apply_seq, lambda: validate_review_detail(
            ctx.sdk.reviews.get_case(ref), ctx.mrn, ref))

    return project_reviews(index, orders, detail)


def project_reviews(index, read_orders, read_detail):
    """Use identical selection and completeness rules for the cache and live reads."""
    result = _result(index)
    if index is None:
        return result
    for item in index["records"]:
        ref = ReviewCaseRef(item["apply_seq"])
        known_eye = bool(item["category"])
        data = read_orders(ref, known_eye)
        if data is None:
            result["status"] = "partial"
        category = (data or {}).get("category") or item["category"]
        if not category:
            continue
        detail = read_detail(ref)
        if detail is None:
            result["status"] = "partial"
        if item["category"] == "ivi_candidate" or _category(detail) == "ivi_candidate":
            category = "ivi_candidate"
        result["records"].append({
            "apply_seq": ref.apply_seq, "category": category, "case": item["case"],
            "orders": (data or {}).get("orders"), "detail": detail,
        })
    return result
