"""Patient-scoped IVI reads and account-local attachment checkpoints."""
from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta

from vghks_sdk.core.errors import SDKError, error_info
from vghks_sdk.models import (
    NumericHistoryFilter,
    NumericHistoryReport,
    NumericReport,
    SoapRecord,
    to_jsonable,
)

from ..analysis_numeric import iso_day
from ..clinical_identity import verified_visit_cases
from ..connection_state import should_pause
from ..ophthalmic_orders import is_eye_visit
from ..settings import today
from ..soap_data import snapshot
from ..tool_policy import CACHE
from .archive import digest, filtered
from .portal import SkipPatient

_LABELS = {
    "visits": "就診清單", "soap": "門診病歷", "numeric": "單次數值", "history": "歷年數值",
    "order_history": "歷年醫囑", "case_orders": "門診醫囑", "surgery_index": "手術紀錄",
    "study": "影像清單", "detail": "醫囑明細", "report": "醫囑報告", "image": "影像",
    "pdf": "PDF", "order_link": "報告連結",
    "missing_attachment": "已選檢查未提供影像或 PDF",
}


def _case_payload(ctx, case, kind):
    if ctx.dedicated is not None and case.visit_date:
        # The account's clinical resource layer owns freshness, including for
        # the latest encounter. Later executions have their own index queries.
        if kind == "soap":
            acquired = ctx.resources.soap(ctx.mrn, case, ctx.member, dedicated=ctx.dedicated)
        else:
            acquired = ctx.resources.case_numeric(ctx.mrn, case, dedicated=ctx.dedicated)
        if acquired.source != "network":
            ctx.controller.increment("cached")
        if kind == "numeric":
            return _table_payload(acquired.value["tables"])
        # Keep demographics, tags and source history out of the IVI record.
        record = acquired.value["record"]
        return _soap_payload({"soap": record["soap"], "soap_structure": record["soap_structure"]})
    if kind == "soap":
        result = ctx.sdk.records.get_soap(case)
        if not isinstance(result, SoapRecord) or result.case != case:
            raise ValueError("SOAP_CASE_MISMATCH")
        return _soap_payload(snapshot(result))
    result = ctx.sdk.records.get_numeric_report(case)
    if not isinstance(result, NumericReport) or result.case != case:
        raise ValueError("NUMERIC_CASE_MISMATCH")
    return _tables(result)


def _soap_payload(data):
    structure = data["soap_structure"]
    present = data["soap"].strip() or any(structure.get(k) for k in ("diagnoses", "orders", "medications"))
    return {**data, "status": "available" if present else "empty",
            "issues": ["SOAP_PARSE_PARTIAL"] if structure.get("parsing_issues") else []}


def _table_payload(tables):
    return {"tables": tables, "status": "available" if tables else "empty",
            "issues": ["NUMERIC_PARSE_PARTIAL"] if any(t.get("parsing_issues") for t in tables) else []}


def _tables(report):
    return _table_payload(to_jsonable(report.tables))


def _history(ctx, *, lookback_days="all"):
    # Also take a department-scoped index to compare with results from individual visits.
    query = NumericHistoryFilter(department="70", lookback_days=lookback_days)
    report = ctx.sdk.records.get_numeric_history(ctx.mrn, query)
    if not isinstance(report, NumericHistoryReport) or report.mrn != ctx.mrn:
        raise ValueError("NUMERIC_HISTORY_MISMATCH")
    return {**_tables(report), "lookback_days": query.lookback_days, "department": query.department}


def _eye_cases(visits):
    cases = {}
    for case in visits:
        if case.case_type == "O" and is_eye_visit(to_jsonable(case)):
            if not case.visit_date or case.visit_date <= today():
                cases.setdefault(case.identity, case)
    return sorted(cases.values(), key=lambda c: c.identity[3], reverse=True)


class Patient:
    """One patient-bound cache facade. Failed calls never produce a cache hit."""

    def __init__(self, controller, sdk, store, slot, mrn, *, period=None, resources=None,
                 dedicated=None, member=None):
        self.controller, self.sdk, self.store = controller, sdk, store
        self.slot, self.mrn = slot, mrn
        self.period = period
        self.resources, self.dedicated = resources, dedicated
        self.member = member if member and member.get("mrn") == mrn else {}
        self.verified_cases = []
        self.files = {}
        self.file_counts = Counter()
        self.issues = []
        self.cases = []
        self.orders = []
        self.payload = {"mrn": mrn, "visits": [], "orders": [], "surgery": None,
                        "numeric_history": None, "reviews": None}

    def progress(self, **changes):
        self.controller.update(self.slot, **changes)

    def issue(self, kind, key, code):
        issue = {"kind": kind, "code": code, "item": digest(key)[:16]}
        if kind in {"soap", "numeric", "case_orders"} and isinstance(key, tuple):
            issue.update(date=key[3], case_no=key[2])
        if issue not in self.issues:
            self.issues.append(issue)
            self.progress(issues=len(self.issues))

    def _checkpoint(self, kind, key, binary):
        identity = digest([self.slot, self.mrn, kind, key])
        historical = (kind in {"soap", "numeric", "case_orders"}
                      and key[3] and key[3] < (today() - timedelta(days=CACHE.order_history_days)).isoformat())
        ttl = CACHE.order_history_days if historical or kind in {"study", "report", "detail"} else 0
        cached = self.store.get(identity, max_days=None if binary else ttl)
        if cached is not None and binary and not self.store.valid(self.slot, cached):
            cached = None
        return identity, cached

    def _read(self, kind, key, fetch, binary, *, shared=False):
        self.controller.checkpoint()
        # Only switch patients between complete resources, never within an SDK
        # call, access declaration, or while writing an attachment.
        if callback := getattr(self.controller, "before_read", None):
            callback()
        # A separate checkpoint would hide newer main-app edits and invalidations.
        identity, cached = (None, None) if shared else self._checkpoint(kind, key, binary)
        if cached is not None:
            self.controller.increment("cached")
            if hasattr(self, "observe_read"):
                self.observe_read(kind, key)
            return cached
        if kind in _LABELS and kind not in {"soap", "numeric"}:
            self.progress(status="讀取" + _LABELS[kind])
        try:
            raw = fetch()
            if raw is None:
                raise ValueError("MISSING_RESULT")
            value = self.store.save_asset(self.slot, raw) if binary else filtered(raw, export=False)
        except SkipPatient:
            raise
        except (SDKError, ValueError, KeyError, TypeError, AttributeError) as exc:
            if should_pause(exc):
                raise
            if hasattr(self, "observe_read"):
                self.observe_read(kind, key, exc)
            code = error_info(exc).code
            if isinstance(exc, ValueError) and re.fullmatch("[A-Z][A-Z0-9_]{2,70}", str(exc)):
                code = str(exc)
            self.issue(kind, key, code)
            return None
        issues = value.get("issues", []) if isinstance(value, dict) else []
        for code in issues:
            self.issue(kind, key, code)
        if not issues and not shared:
            self.store.put(identity, value)
        if not issues and hasattr(self, "observe_read"):
            self.observe_read(kind, key)
        return value

    def read(self, kind, key, fetch, *, shared=False):
        return self._read(kind, key, fetch, False, shared=shared)

    def asset(self, kind, key, fetch):
        info = self._read(kind, key, fetch, True)
        if info and info["path"] not in self.files:
            self.files[info["path"]] = info
            field = "pdfs" if info["media_type"] == "application/pdf" else "images"
            self.file_counts[field] += 1
            self.progress(**{field: self.file_counts[field]})
        return info

    def verify(self):
        self.controller.current = self.mrn
        self.progress(status="核對就診清單")
        visits = (self.resources.verified_visits(self.dedicated) if self.dedicated is not None
                  else verified_visit_cases(self.sdk, self.mrn))
        self.verified_cases = self.dedicated.prepare_cases(visits) if self.dedicated is not None else visits
        return visits

    def in_range(self, day):
        if not self.period:
            return True
        start, end = self.period
        return bool(day) and start <= iso_day(day) <= end

    def result(self):
        days = [c.visit_date.isoformat() for c in self.cases if c.visit_date]
        return {**self.payload, "status": "partial" if self.issues else "collected",
                "date_range": [min(days), max(days)] if days else [],
                "counts": self.controller.counts(self.slot), "issues": self.issues,
                "files": list(self.files.values())}
