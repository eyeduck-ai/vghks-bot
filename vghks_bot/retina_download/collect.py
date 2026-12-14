"""Collect verified eye visits. Only live, integrated sessions share account resources."""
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
from ..connection_state import require_ready, should_pause
from ..ophthalmic_orders import is_eye_visit
from ..settings import today
from ..soap_data import snapshot
from ..tool_policy import CACHE
from .archive import (
    GLAUCOMA_SCHEMA,
    SCHEMA,
    checkpoints,
    digest,
    filtered,
    valid_glaucoma_roster,
    visit_key,
)
from .orders import (
    automatic,
    collect_orders,
    collect_soap_scans,
    default_selected,
    scan_orders,
    selection_key,
)
from .portal import SkipPatient
from .special import collect_reviews, collect_surgery

_LABELS = {
    "visits": "就診清單", "soap": "門診病歷", "numeric": "單次數值", "history": "歷年數值",
    "order_history": "歷年醫囑", "case_orders": "門診醫囑", "surgery_index": "手術紀錄",
    "review_index": "審查清單", "review_detail": "審查明細", "review_orders": "審查藥囑",
    "study": "影像清單", "detail": "醫囑明細", "report": "醫囑報告", "image": "影像",
    "pdf": "PDF", "review": "審查登入", "order_link": "報告連結",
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
        # Do not copy demographics, tags or source history into the portable data.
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
        self.glaucoma = getattr(controller, "glaucoma", False)
        self.period = period
        self.resources, self.dedicated = resources, dedicated
        self.member = member if member and member.get("mrn") == mrn else {}
        self.verified_cases = []
        self.files = {}
        self.file_counts = Counter()
        self.issues = []
        self.cases = []
        self.orders = []
        self.skipped = False
        self.payload = {"mrn": mrn, "visits": [], "orders": [], "surgery": None, "numeric_history": None}
        if not self.glaucoma:
            self.payload["reviews"] = None

    def progress(self, **changes):
        self.controller.update(self.slot, **changes)

    def issue(self, kind, key, code):
        issue = {"kind": kind, "code": code, "item": digest(key)[:16]}
        if kind in {"soap", "numeric", "case_orders"} and isinstance(key, tuple):
            issue.update(date=key[3], case_no=key[2])
        if issue not in self.issues:
            self.issues.append(issue)
            labels = Counter(f"{_LABELS.get(i['kind'], i['kind'])} · {i['code']}" for i in self.issues)
            self.progress(issues=len(self.issues), problems=[f"{s} × {n}" for s, n in labels.items()])

    def ensure(self, service):
        try:
            require_ready(self.sdk.auth.check(only=(service,)))
        except SDKError as exc:
            self.issue(service, service, error_info(exc).code)
            return False
        return True

    def _checkpoint(self, kind, key, binary):
        """Bind the movable research roster to the MRN, never its display position."""
        if self.glaucoma:
            visit = kind in {"soap", "numeric"}
            day = today().isoformat()
            past = bool(visit and key[3] and key[3] < day)
            # The branch key contains the verified reference, effective date and status.
            same_day_report = kind in {"study", "report", "detail"} and key[1] == day
            # A snapshot taken during today's clinic cannot become a permanent
            # historical result just because the user returns tomorrow.
            identity = digest([self.mrn, kind, key, past, same_day_report])
            if binary or past:
                value = self.store.get(identity, max_days=None)
                if value is not None and binary:
                    value = self.store.for_slot(self.slot, value)
                elif value is not None and value.get("status") != "available":
                    value = None
                return identity, value
            if (visit or same_day_report or kind in {"history", "order_history"}
                    or (kind == "case_orders" and key[3] == day)):
                return identity, self.store.get(identity, max_seconds=CACHE.today_seconds)
        else:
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

    def scan(self):
        visits = self.verify()
        self.verified = {c.identity for c in visits}
        self.cases = _eye_cases(visits)
        days = [c.visit_date.isoformat() for c in self.cases if c.visit_date]
        self.progress(visits=len(self.cases), date_range=[min(days), max(days)] if days else [])
        if not self.cases:
            self.issue("visits", "eyes", "NO_EYE_OUTPATIENT")
        # Keep the full verified context for history rows, limiting the expensive
        # per-visit calls to the requested period in the interactive workspace.
        self.orders = scan_orders(self, visits, self.cases, in_range=self.in_range)
        self.progress(orders=len(self.orders), status="清單已掃描")
        return visits

    def collect_default(self):
        # One private connection, one patient, no interactive pause or patient
        # switch between the index and downloading the standard three exams.
        visits = self.scan()
        selected = {row["name"] for row in self.orders
                    if default_selected(row["name"], glaucoma=self.glaucoma)}
        self._download(selected, visits)

    def download(self, selected):
        # The SDK is stateful: re-establish each patient after the interactive selection.
        visits = self.verify()
        if not self.verified.issubset({c.identity for c in visits}) or (
            {visit_key(c) for c in _eye_cases(visits)} != {visit_key(c) for c in self.cases}
        ):
            raise ValueError("VISIT_LIST_CHANGED")
        self._download(selected, visits)

    def _download(self, selected, visits):
        current = {c.identity: c for c in visits}
        self.payload["numeric_history"] = self.read("history", "70", lambda: _history(self))
        self.payload["surgery"] = collect_surgery(self, in_range=self.in_range)
        operations = self.payload["surgery"]["records"]
        self.progress(surgeries=len(operations))
        injection_days = {iso_day(r["surgery_date"]) for r in operations
                          if not self.glaucoma and r["category"] == "ivi_candidate"}
        candidates = {o["case_no"] for o in self.orders if automatic(o["name"], glaucoma=self.glaucoma)}
        counts = {"soap": 0, "numeric": 0}
        for index, old in enumerate(self.cases, 1):
            case = current[old.identity]
            within = self.in_range(case.identity[3])
            if not within and index != 1 and case.identity[3] not in injection_days and case.case_no not in candidates:
                continue
            row = {"visit": filtered(to_jsonable(case), export=True)}
            for kind in counts:
                if kind == "numeric" and not within:
                    continue
                self.progress(status=f"{_LABELS[kind]} {index}/{len(self.cases)}")
                item = self.read(kind, visit_key(case), lambda c=case, k=kind: _case_payload(self, c, k),
                                 shared=self.dedicated is not None and bool(case.visit_date))
                if kind == "soap" and item and within:
                    collect_soap_scans(self, case, item)
                if item and item["status"] == "available":
                    counts[kind] += 1
                    self.progress(**counts)
                row[kind] = item
            self.payload["visits"].append(row)
        scoped = [o for o in self.orders if self.in_range(o["execution_date"] or o["order_date"])]
        self.payload["orders"] = collect_orders(self, scoped, selected)
        if self.period and not self.glaucoma:
            for o in self.orders:
                if automatic(o["name"]) and not self.in_range(o["execution_date"] or o["order_date"]):
                    self.payload["orders"].append({**{k: v for k, v in o.items() if k != "_links"},
                                                   "selection": "history", "attachments": []})
        for row in self.payload["orders"]:
            if (row["selection"] == "selected" and row["report_status"] in {"ready", "no_data"}
                    and (not self.glaucoma or default_selected(row["name"], glaucoma=True))
                    and not row["attachments"]):
                row["issues"].append("NO_DOWNLOADABLE_ATTACHMENT")
                self.issue("missing_attachment", row["id"], "NO_DOWNLOADABLE_ATTACHMENT")
        if not self.glaucoma:
            self.progress(status="讀取審查紀錄")
            self.payload["reviews"] = collect_reviews(self)
            self.progress(reviews=len(self.payload["reviews"]["records"]))
        self.progress(status="有缺漏" if self.issues else "已讀取")

    def run(self, operation, *args):
        if self.skipped:
            return
        try:
            operation(*args)
        except (SkipPatient, SDKError, ValueError) as exc:
            if should_pause(exc):
                raise
            code = "ACCESS_DECLINED" if isinstance(exc, SkipPatient) else error_info(exc).code
            if isinstance(exc, ValueError) and str(exc) == "VISIT_LIST_CHANGED":
                code = str(exc)
            self.skipped = True
            self.issue("visits", "verification", code)
            self.progress(status="已略過")

    def result(self):
        days = [c.visit_date.isoformat() for c in self.cases if c.visit_date]
        if self.skipped:
            # A refusal must not result in exporting partial or cached content.
            return {"mrn": self.mrn, "status": "skipped", "issues": self.issues, "date_range": [],
                    "counts": {}, "files": []}
        return {**self.payload, "status": "partial" if self.issues else "collected",
                "date_range": [min(days), max(days)] if days else [],
                "counts": self.controller.counts(self.slot), "issues": self.issues,
                "files": list(self.files.values())}


def collect(controller, sdk, account):
    glaucoma = getattr(controller, "glaucoma", False)
    schema = GLAUCOMA_SCHEMA if glaucoma else SCHEMA
    if glaucoma:
        if not valid_glaucoma_roster(controller.mrns, demo=controller.demo):
            raise ValueError("青光眼病人清單不符")
        if controller.demo:
            account = ("demo-v2", account)
    require_ready(sdk.auth.check(only=("prq",)))
    with checkpoints(controller.folder, account, schema=schema) as store:
        patients = [Patient(controller, sdk, store, i, mrn)
                    for i, mrn in enumerate(controller.mrns, 1)]
        for patient in patients:
            patient.run(patient.scan)
        if all(p.skipped for p in patients):
            raise NoVerifiedPatients()
        names = {}
        counts = Counter(names.setdefault(selection_key(o["name"]), o["name"])
                         for p in patients if not p.skipped for o in p.orders
                         if not automatic(o["name"], glaucoma=glaucoma))
        options = [{"name": n, "count": counts[n], "selected": default_selected(n, glaucoma=glaucoma)}
                   for n in counts]
        options.sort(key=lambda o: (not o["selected"], o["name"]))
        selected = controller.choose(options)
        for patient in patients:
            patient.run(patient.download, selected)
        if all(p.skipped for p in patients):
            raise NoVerifiedPatients()
        return store.root, [p.result() for p in patients], selected


class NoVerifiedPatients(Exception):
    pass
