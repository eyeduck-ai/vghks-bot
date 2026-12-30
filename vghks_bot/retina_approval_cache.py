"""Project verified, account-local PCK snapshots into the IVI review reader."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

from vghks_sdk.core.errors import SDKError
from vghks_sdk.models.review import ReviewCase, ReviewCaseFilter, ReviewCasePart, ReviewCaseRef

from .analysis_fetch import clean
from .analysis_store import digest
from .approval_tracker import FINAL_CODES
from .retina_download.archive import filtered
from .retina_download.special import (
    project_reviews,
    validate_review_detail,
    validate_review_index,
    validate_review_orders,
)
from .retina_ivi import review_summaries
from .settings import TAIPEI, timestamp

# A doctor-wide sync is not proof of the patient's complete case list. Look up
# just this patient's observed cases and the IDs from the patient-only query.
# A tracking refresh writes approval_source/version without writing a part.
_ROWS = """
WITH ids(id) AS (
    SELECT id FROM bot_documents
        WHERE kind='approval_case' AND json_extract(payload,'$.case.mrn')=?
    UNION SELECT value FROM json_each(?)
)
SELECT i.id, c.payload, o.payload, d.payload, t.payload, s.payload, v.payload
FROM ids i
LEFT JOIN bot_documents c ON c.kind='approval_case' AND c.id=i.id
LEFT JOIN bot_documents o ON o.kind='approval_part' AND o.id=i.id||':orders'
LEFT JOIN bot_documents d ON d.kind='approval_part' AND d.id=i.id||':detail'
LEFT JOIN bot_documents t ON t.kind='approval_tracking' AND t.id=i.id
LEFT JOIN bot_documents s ON s.kind='approval_source' AND s.id=i.id||':detail'
LEFT JOIN bot_documents v ON v.kind='approval_version' AND v.id=json_extract(s.payload,'$.version')
"""
_INVALID = (SDKError, KeyError, TypeError, ValueError, AttributeError)


def _stamp(value, now):
    try:
        date = datetime.fromisoformat(value)
        if date.tzinfo is None:
            return ""
        stamp = date.astimezone(TAIPEI).isoformat(timespec="microseconds")
        return stamp if stamp <= now else ""
    except (TypeError, ValueError, OverflowError):
        return ""


def _case(data, mrn, ref):
    fields = {k: data[k] for k in ("application_date", "mrn", "patient_name", "doctor_card",
                                    "department", "verify_code", "application_status", "processing_status")}
    if not all(isinstance(value, str) for value in fields.values()) or not isinstance(data["fields"], dict):
        raise ValueError("REVIEW_CASE_INVALID")
    case = ReviewCase(reference=ReviewCaseRef(data["reference"]["apply_seq"]), fields=data["fields"], **fields)
    validate_review_detail(case, mrn, ref)
    return case


def _same_status(value, case):
    return all(value.get(k) == getattr(case, k) for k in (
        "application_date", "verify_code", "application_status", "processing_status"))


def _complete(document):
    return (isinstance(document, dict) and document and not document.get("issues") and document.get("complete") is not False
            and document.get("status") not in {"failed", "partial", "unavailable", "error"})


@dataclass
class _Saved:
    case: ReviewCase
    at: str
    orders: ReviewCasePart | None = None
    detail: dict | None = None


class ApprovalCache:
    """A single consistent local read. No monitor, SDK, or network side effects."""

    def __init__(self, mrn, last_response_at=""):
        self.mrn = mrn
        self.now = timestamp()
        # The gateway increments tied timestamps. An immediate re-read may
        # precede that logical time, but must never advance the current day.
        if last_response_at[:10] == self.now[:10]:
            self.now = max(self.now, last_response_at)
        self.latest_at = self.index_at = ""
        self.index = None
        self._saved = {}
        self._bound = {}

    def _query(self, document, filters):
        if not _complete(document) or document.get("filters") != filters:
            return
        try:
            stamp = _stamp(document["fetched_at"], self.now)
            if not stamp or not isinstance(document["cases"], list):
                return
            cases = {}
            for raw in document["cases"]:
                ref = ReviewCaseRef(raw["reference"]["apply_seq"])
                if ref.apply_seq in cases:
                    return
                cases[ref.apply_seq] = _Saved(_case(raw, self.mrn, ref), stamp)
        except _INVALID:
            return  # A damaged or mixed-patient result cannot certify even an empty list.
        self._saved = cases
        self.latest_at = stamp
        if stamp[:10] == self.now[:10]:
            self.index_at = stamp

    def _row(self, seq, current, orders, detail, tracker, source, version):
        ref = ReviewCaseRef(seq)
        saved = self._saved.get(seq)
        if _complete(current):
            case = _case(current["case"], self.mrn, ref)
            stamp = _stamp(current.get("fetched_at"), self.now)
            if not saved and self.index_at and stamp >= self.index_at:
                self.index_at = ""  # A newer observation adds a case absent from the query.
            if stamp and (not saved or saved.at <= stamp):
                saved = self._saved[seq] = _Saved(case, stamp)
        if not saved:
            return
        self.latest_at = max(self.latest_at, saved.at)

        def usable(stamp):
            return stamp and (stamp[:10] == self.now[:10] or saved.case.verify_code in FINAL_CODES)

        # Only a matching application and the latest decision may supply a
        # verified quantity. Sync can retain the old order grid after a change.
        if (_complete(orders) and orders.get("part") == "orders" and orders.get("mrn", self.mrn) == self.mrn
                and orders.get("verify_code", saved.case.verify_code) == saved.case.verify_code):
            stamp = _stamp(orders.get("fetched_at"), self.now)
            changed = _stamp(tracker.get("changed_at"), self.now)
            if usable(stamp) and stamp >= changed:
                try:
                    raw = orders["payload"]
                    if not isinstance(raw["rows"], list) or type(raw["total"]) is not int:
                        raise ValueError("REVIEW_ORDERS_MISMATCH")
                    part = ReviewCasePart(ReviewCaseRef(raw["reference"]["apply_seq"]),
                                          raw["kind"], tuple(raw["rows"]), raw["total"])
                    validate_review_orders(part, self.mrn, ref, True)
                    saved.orders = part
                    self.latest_at = max(self.latest_at, stamp)
                except _INVALID:
                    pass

        candidates = []
        if _complete(detail) and detail.get("part") == "detail" and detail.get("mrn", self.mrn) == self.mrn:
            candidates.append((_stamp(detail.get("fetched_at"), self.now), detail.get("payload")))
        if (source and source.get("version") == version.get("id")
                and version.get("source_kind") == "detail" and version.get("apply_seq") == seq):
            candidates.append((_stamp(source.get("checked_at"), self.now), version.get("case")))
        for stamp, raw in sorted(candidates, key=lambda item: item[0], reverse=True):
            if not usable(stamp):
                continue
            try:
                value = clean(_case(raw, self.mrn, ref))
                if _same_status(value, saved.case):
                    saved.detail = value
                    self.latest_at = max(self.latest_at, stamp)
                    break
            except _INVALID:
                continue

    def bind(self, index):
        """Invalidate stale parts when a live index reveals a changed decision."""
        self._bound = {}
        for item in (index or {}).get("records", []):
            seq, case = item["apply_seq"], item["case"]
            saved = self._saved.get(seq)
            if (saved and case["mrn"] == self.mrn and case["reference"]["apply_seq"] == seq
                    and _same_status(case, saved.case)):
                self._bound[seq] = saved

    def lookup(self, kind, key):
        if kind == "review_index":
            return self.index if key == "all" else None
        if kind == "review_orders":
            seq, known_eye = key
            saved = self._bound.get(seq)
            if saved and saved.orders:
                return validate_review_orders(saved.orders, self.mrn, ReviewCaseRef(seq), known_eye)
        if kind == "review_detail" and (saved := self._bound.get(key)):
            if saved.detail:
                return saved.detail
            if saved.orders and saved.case.verify_code in FINAL_CODES:
                # The list and grid together can already answer every IVI
                # question. An empty detail means no fabricated detail fields.
                row = {"case": clean(saved.case), "orders": clean(saved.orders)}
                for summary in review_summaries({"reviews": {"records": [row]}}):
                    verified = summary["approvals"]
                    if saved.case.verify_code == "2" or (verified and not summary["warning"]
                            and all(a["drug"] and a["count"] for a in verified)):
                        return {}
        return None

    def preview(self):
        if not self.index and not self._saved:
            return None
        index = self.index or validate_review_index([item.case for item in self._saved.values()], self.mrn)
        result = project_reviews(index,
            lambda ref, eye: self.lookup("review_orders", [ref.apply_seq, eye]),
            lambda ref: self.lookup("review_detail", ref.apply_seq))
        if not self.index:
            result["status"] = "partial"
        return filtered(result, export=True)


def load_approvals(app, mrn):
    """Read from this account only, including parts saved without tracking."""
    cache = ApprovalCache(mrn, app.gateway.last_response_at)
    filters = clean(ReviewCaseFilter(mrn=mrn))
    store = app.review.db
    with store.library.read_snapshot() as db:
        cache._query(store.get("approval_query", digest(filters), required=False), filters)
        queried = set(cache._saved)
        rows = db.execute(_ROWS, (mrn, json.dumps(list(queried)))).fetchall()
    for seq, *raw in rows:
        try:
            cache._row(seq, *(json.loads(value) if value else {} for value in raw))
        except _INVALID:
            if seq in queried:
                cache.index_at = ""
                cache._saved.pop(seq, None)
    if cache.index_at:
        cache.index = validate_review_index([cache._saved[seq].case for seq in cache._saved if seq in queried], mrn)
        cache.bind(cache.index)
    else:
        cache._bound = cache._saved.copy()
    return cache
