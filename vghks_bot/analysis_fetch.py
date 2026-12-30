"""Resumable SDK composition; one patient context at a time, shared across modules."""
from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Mapping
from contextlib import ExitStack, nullcontext
from dataclasses import fields, replace
from datetime import date, timedelta

from vghks_sdk import AuthenticationError, ParseError, SoapRecord
from vghks_sdk.core.errors import SDKError
from vghks_sdk.models import (
    NumericHistoryFilter,
    OrderDetailRef,
    OrderHistoryFilter,
    OrderReportRef,
    PacsImageRef,
    PacsStudyRef,
    PdfAttachmentRef,
    VisitCase,
    to_jsonable,
)
from vghks_sdk.order_status import classify_order_execution

from .analysis_numeric import (
    MODULES,
    eye_numeric_history_days,
    glaucoma_exam,
    has_measurement_history,
    iso_day,
    term_match,
)
from .analysis_store import digest
from .connection_state import require_ready, should_pause
from .encoding import report_attachment_downloads
from .library import encounter_cache
from .ophthalmic_orders import (
    SCOPE_KEY,
    is_eye_visit,
    latest_eye_outpatient,
    order_in_context,
)
from .report_cache import (
    branch_complete,
    current_reports,
    obsolete_through,
    order_revision,
    result_complete,
    stale_metadata,
)
from .resource_gaps import retryable
from .scanner import Cancelled, safe_failure
from .sdk_orders import assess_order_index, direct_order_key, order_index_complete
from .settings import today
from .soap_data import snapshot as soap_snapshot
from .storage import StorageError
from .tool_policy import CACHE, ORDER_SCOPE, checked_today, covers_period

# The remaining PRQ parameters are supplied by the adapter from the typed
# visit fields and the active session. Keep only the extra visit selectors.
VISIT_DETAIL_KEYS = {"dbSource", "hdisDt", "vsNo", "vsNm", "rsNo", "rsNm", "heramcas"}


def visit_detail_params(value):
    if not isinstance(value, Mapping):
        return None
    return {key: item for key, item in value.items() if key in VISIT_DETAIL_KEYS
            and isinstance(item, str) and not any(char in item for char in "\x00\r\n")} or None


def clean(value):
    value = to_jsonable(value)
    if isinstance(value, dict):
        result = {k: clean(v) for k, v in value.items() if k.casefold() not in {
            "hid", "ssid", "keyone", "keytwo", "keythree", "password", "cookie", "detail_params"}}
        if params := visit_detail_params(value.get("detail_params")):
            result["detail_params"] = params
        return result
    if isinstance(value, (tuple, list)):
        return [clean(v) for v in value]
    return value


def model(cls, value):
    values = {k: v for k, v in value.items() if k in {f.name for f in fields(cls)}}
    if cls is PdfAttachmentRef:
        from .sdk_orders import pdf_reference

        return pdf_reference(**values)
    if cls is VisitCase:
        values["visit_date"] = date.fromisoformat(values["visit_date"]) if values.get("visit_date") else None
        values["detail_params"] = visit_detail_params(values.get("detail_params"))
    return cls(**values)


def order_identity(order):
    ref = order.get("detail_ref") or order.get("report_ref") or {}
    # A portable chart retains the clinical sequence but no SDK navigation refs.
    sequence = ref.get("sequence_no") if ref else order.get("offline_sequence_no")
    key = [order.get("mrn"), order.get("case_type"), order.get("case_no"),
           sequence, order.get("name"), order.get("order_date")]
    if not order.get("case_no") and not sequence:
        direct = direct_order_key((order.get("pacs_ref") or {}).get("request_no"),
                                   (pdf["file_path"] for pdf in order.get("pdf_refs") or ()))
        if direct:
            key.extend(direct)
        elif order.get("offline_direct_digest"):
            key.append(order["offline_direct_digest"])
    return digest(key)


def unique_refs(refs):
    return list({digest(ref): ref for ref in refs if ref}.values())


def _previous_images(steps, order, revision):
    # The identity of an order survives a change of execution date. Never
    # relabel its old images with the corrected date or a different time.
    execution = order.get("execution_date")
    for step in sorted(steps.values(), key=lambda row: row["saved_at"], reverse=True):
        data = step["payload"]
        if data.get("order_revision") != revision and (
                not execution or (data.get("order") or {}).get("execution_date") != execution):
            continue
        assets = {asset["digest"]: asset for asset in data.get("assets", []) if asset.get("digest")}
        if assets:
            return assets
    return {}


def validate_patient(value, mrn):
    if isinstance(value, dict):
        for key, item in value.items():
            if key.casefold() in {"mrn", "patient_mrn", "hhisnum"} and item and str(item) != mrn:
                raise ValueError("回傳病歷號不符，已略過。")
            validate_patient(item, mrn)
    elif isinstance(value, (list, tuple)):
        for item in value:
            validate_patient(item, mrn)


def validate_visits(value, mrn):
    if not isinstance(value, list):
        raise ValueError("就診清單格式不正確。")
    for raw in value:
        if not isinstance(raw, dict) or model(VisitCase, raw).patient_mrn != mrn:
            raise ValueError("就診清單病人不符，已略過。")


def _direct_reference(ref, mrn, field):
    return (isinstance(ref, dict) and ref.get("mrn") == mrn
            and isinstance(ref.get(field), str) and bool(ref[field].strip()))


def validate_order_index(value, allowed_mrns):
    if not isinstance(value, list):
        raise ValueError("醫囑索引格式不正確。")
    for order in value:
        if not isinstance(order, dict) or order.get("mrn") not in allowed_mrns:
            raise ValueError("醫囑索引病歷號未經就診清單核對。")
        validate_patient(order, order["mrn"])
        if not order.get("case_no"):
            # Unlinked direct references also identify the order. Check before
            # grouping old cached rows or following an attachment link.
            study, pdfs = order.get("pacs_ref"), order.get("pdf_refs", [])
            if ((study is not None and not _direct_reference(study, order["mrn"], "request_no"))
                    or not isinstance(pdfs, (list, tuple))
                    or any(not _direct_reference(pdf, order["mrn"], "file_path") for pdf in pdfs)):
                raise ValueError("醫囑的影像或附件參照不符。")


def validate_case_orders(value, case):
    validate_order_index(value, {case.mrn})
    contexts = {(case.mrn, case.case_type, case.case_no)}
    if any(not order_in_context(order, contexts) for order in value):
        raise ValueError("單次醫囑索引的就診識別不符。")


def validate_case_report(value, lookup_mrn, case):
    validate_patient(value, case.mrn)
    returned = value.get("case") if isinstance(value, dict) else None
    if not isinstance(returned, dict):
        raise ValueError("單次數值報告缺少就診識別。")
    found = model(VisitCase, returned)
    if found.identity != case.identity or found.patient_mrn != lookup_mrn:
        raise ValueError("單次數值報告就診識別不符。")


class ReadinessToken:
    """Run-local proof with no task cancellation or SDK lifetime references."""
    def __init__(self):
        self.lock = threading.RLock()
        self.ready = set()

    def ensure(self, connection, target):
        with self.lock:
            if target not in self.ready:
                require_ready(connection.auth.check(only=(target,)))
                self.ready.add(target)

    def accept(self, target):
        with self.lock:
            self.ready.add(target)


class RunSessions:
    """Lazy login once per account, used serially for all patients in this run."""
    def __init__(self, factory, state):
        self.factory, self.state = factory, state
        self.stack = ExitStack()
        self.connections, self.ready = {}, set()
        self.readiness = {}

    def token(self, settings):
        return self.readiness.setdefault(id(settings), ReadinessToken())

    def get(self, settings, target):
        self.state.check_cancel()
        key = id(settings)
        if key not in self.connections:
            if not settings.username or not settings.password:
                raise ValueError("需要連線取得新資料，請先儲存所選帳號的密碼。")
            self.connections[key] = self.stack.enter_context(self.factory(settings))
        connection = self.connections[key]
        if (key, target) not in self.ready:
            self.token(settings).ensure(connection, target)
            self.ready.add((key, target))
        return connection

    def close(self):
        self.stack.close()


class AnalysisYield(Exception):
    """Cooperative pause after a saved SDK read."""


class AnalysisRepair(AnalysisYield):
    """Move a patient with a transient read gap to the tail of the current batch."""


class PatientCollector:
    def __init__(self, store, state, member, settings, factory, options, sessions=None, review=None,
                 checkpoint=None):
        self.store, self.state, self.member = store, state, member
        self.mrn, self.settings, self.factory = member["mrn"], settings, factory
        self.options = options
        self.stack = ExitStack()
        self.connection = None
        self.ready = set()
        self.seen = {}
        self.issues = []
        self.sessions = sessions
        self.review = review
        self.control = checkpoint
        self.readiness = sessions.token(settings) if sessions is not None else ReadinessToken()
        self.repair_key = ""
        self.soap_checked = False
        self.unavailable = set()

    def _defer(self, key, error):
        # One tail pass per patient, only for the account workspace's read-only
        # queries. On resume, self.seen reuses both successes and final errors.
        if not self.repair_key and self.review and retryable(error):
            self.repair_key = key
            raise AnalysisRepair() from error

    def _repaired(self, key):
        if key == self.repair_key and self.store.library.performance:
            self.store.library.performance.count("repairs")

    def check(self):
        self.state.check_cancel()
        if self.control:
            self.control()

    def sdk(self, target="prq"):
        self.check()
        if self.sessions is not None:
            return self.sessions.get(self.settings, target)
        self.state.check_cancel()
        if self.connection is None:
            if not self.settings.username or not self.settings.password:
                raise ValueError("需要連線取得新資料，請先儲存所選帳號的密碼。")
            self.connection = self.stack.enter_context(self.factory(self.settings))
        if target not in self.ready:
            self.readiness.ensure(self.connection, target)
            self.ready.add(target)
        return self.connection

    def shared(self, operation, *args, **kwargs):
        # Cache-only runs never open a session or add an auth request. A pure
        # readiness token can safely outlive cancellation of the first owner.
        from .clinical_resources import Acquisition

        result = operation(*args, readiness=self.readiness, **kwargs)
        if isinstance(result, Acquisition) and result.source in {"network", "shared"}:
            self.readiness.accept("prq")
        return result

    def query(self, key, kind, operation, *, refresh=False, binary=False, expected_mrn=None, validator=None, canonical=False):
        from .clinical_resources import Acquisition

        self.check()
        if key in self.seen:
            return self.seen[key]
        cached = None if canonical else self.store.step(self.mrn, key)
        previous_index = cached if kind == "order_index" else None
        if cached and kind == "asset":
            try:
                self.store.asset(cached["payload"]["digest"])
            except (KeyError, ValueError):
                cached = None
        if cached and kind == "report" and not branch_complete(cached["payload"], cached.get("assessment")):
            cached = None
        if cached and kind == "order_index" and not order_index_complete(cached):
            cached = None
        if cached and key.startswith("numeric-case:") and cached.get("assessment", {}).get("complete") is False:
            cached = None
        if cached and not (refresh or self.options["force"]):
            if not binary:
                try:
                    (validator or validate_patient)(cached["payload"], expected_mrn or self.mrn)
                except (TypeError, ValueError):
                    cached = None
            if cached:
                self.state.count(analysis_cached=1)
                self.seen[key] = cached["payload"]
                self.note_assessment(key, kind, cached.get("assessment") or {})
                return cached["payload"]
        try:
            self.state.update(stage="analysis", message=f"{self.member.get('name') or self.mrn} · {kind}")
            value = operation()
            acquired = value if isinstance(value, Acquisition) else None
            if acquired:
                value = acquired.value
            assessment = assess_order_index(value)
            # Persist completed requests even when cancellation arrives during I/O.
            if acquired:
                if not binary:
                    (validator or validate_patient)(value, expected_mrn or self.mrn)
            elif binary:
                value = self.store.save_asset(self.mrn, key, value, self.settings.username)
            else:
                value = clean(value)
                (validator or validate_patient)(value, expected_mrn or self.mrn)
                if kind == "order_index" and assessment.complete is False and previous_index:
                    retained = {}
                    for order in previous_index["payload"]:
                        try:
                            (validator or validate_patient)([order], expected_mrn or self.mrn)
                        except (TypeError, ValueError):
                            continue
                        retained[order_identity(order)] = order
                    retained.update({order_identity(order): order for order in value})
                    value = list(retained.values())
                    assessment = replace(assessment, item_count=len(value), availability="AVAILABLE" if value else "EMPTY")
                self.store.save_step(self.mrn, key, kind, value, self.settings.username,
                                     assessment=to_jsonable(assessment))
            self.state.count(**{"analysis_cached" if acquired and acquired.source != "network" else "analysis_fetched": 1})
            self.seen[key] = value
            self._repaired(key)
            self.note_assessment(key, kind, acquired.assessment if acquired else to_jsonable(assessment))
            self.state.checkpoint()
            return value
        except (Cancelled, StorageError, AnalysisYield):
            raise
        except Exception as exc:
            if should_pause(exc):
                raise
            self._defer(key, exc)
            if isinstance(exc, SDKError) and not isinstance(exc, ParseError):
                self.unavailable.add(key)
            message, code = safe_failure(exc)
            if type(exc) is ValueError:
                message = str(exc)
            from .diagnostics import analysis_query_context

            query = analysis_query_context(key, kind)
            self.issues.append({"key": key, "message": message, "code": code, "query": query})
            self.state.issue(kind, message, code=code, mrn=self.mrn, key=key, query=query)
            # Errors are not successful cache entries; the next run retries them.
            self.seen[key] = None
            return None

    def note_assessment(self, key, kind, assessment):
        if assessment.get("complete") is not False:
            return
        from .diagnostics import analysis_query_context

        query = analysis_query_context(key, kind)
        for issue in assessment.get("issues", []):
            self.issues.append({"key": key, "message": "已保留資料；部分內容解析未完成。",
                                "code": issue["code"], "query": query})
            self.state.issue(kind, "已保留資料；部分內容解析未完成。", code=issue["code"],
                             mrn=self.mrn, key=key, query=query)

    def run(self):
        try:
            modules = self.options["modules"]
            terms = list(dict.fromkeys(t for m in modules for t in MODULES[m]["orders"]))
            if terms:
                self.examinations(terms, prioritize_soap=modules == ["cataract"] and bool(self.review))
            if "surgery" in modules:
                self.surgery()
        finally:
            self.stack.close()

    def examinations(self, terms, *, prioritize_soap=False):
        from .order_indexes import OrderIndexes

        refresh = self.options["refresh"]
        glaucoma = self.options["modules"] == ["glaucoma"]
        eye_analysis = glaucoma or self.options["modules"] == ["cataract"]
        cataract = "cataract" in self.options["modules"]
        resources = getattr(getattr(self.review, "app", None), "resources", None)
        if glaucoma and not resources:
            raise ValueError("請從目前帳號的工作區進入青光眼分析。")
        saved_times = (self.store.step_times(self.mrn, ("visits", "numeric-history", "orders-history:*"))
                       if eye_analysis and not (refresh or self.options["force"]) else {})

        def refresh_index(key):
            return refresh or self.options["force"] or (key in saved_times and not checked_today(saved_times[key]))

        update_visits = refresh_index("visits")
        visits = self.query("visits", "visits", lambda: self.shared(resources.visits, self.mrn,
            force=update_visits) if resources else self.sdk().records.get_visit_cases(self.mrn),
                            refresh=update_visits, validator=validate_visits, canonical=bool(resources))
        cases = [model(VisitCase, raw) for raw in visits or []]
        self.verified_cases = resources.prepare_cases(self.mrn, cases) if resources else cases
        case_models = {digest(case.identity): case for case in cases}
        case_sources = {key: case.mrn for key, case in case_models.items()}
        self.allowed_mrns = {self.mrn, *case_sources.values()}
        contexts = {(case.mrn, case.case_type, case.case_no) for case in cases if case.case_no}
        history_filter = NumericHistoryFilter()
        numeric = None
        if not glaucoma:
            update_numeric = refresh_index("numeric-history")
            numeric = self.query("numeric-history", "numeric",
                                 lambda: self.shared(resources.numeric_history, self.mrn,
                                                     force=update_numeric)
                                 if resources else self.sdk().records.get_numeric_history(self.mrn, history_filter),
                                 refresh=update_numeric, canonical=bool(resources))
        if prioritize_soap and not self.soap_checked:
            # The first view uses SOAP and numeric history. Save them before
            # requesting any order index, report, or attachment.
            self.latest_eye_soap(visits)
            self.soap_checked = True
        numeric_cutoff = (today() - timedelta(days=history_filter.lookback_days)).isoformat()
        eye_history_days = eye_numeric_history_days(numeric) if numeric and cataract else set()
        order_cutoff = (today() - timedelta(days=OrderHistoryFilter().lookback_days)).isoformat()
        backfilled = set()
        unsupported = {}
        rejected = set()
        unknown_dates = 0
        available_dates = [v["visit_date"] for v in visits or [] if v.get("visit_date")]
        eligible = []
        for raw in visits or []:
            self.state.check_cancel()
            if glaucoma and (not is_eye_visit(raw) or raw.get("case_type") != "O" or not raw.get("case_no")):
                continue
            day = raw.get("visit_date")
            if not day:
                unknown_dates += 1
            elif self.in_range(day) and day <= today().isoformat():
                eligible.append(raw)
        def backfill_case(raw):
            case = model(VisitCase, raw)
            key = digest(case.identity)
            if case.case_type != "O":
                unsupported.setdefault(key, {"date": raw["visit_date"],
                                             "case_type": raw.get("case_type"),
                                             "case_no": raw.get("case_no")})
                return None
            if case.patient_mrn != self.mrn:
                if key not in rejected:
                    self.state.issue("就診清單", "病歷號不符，已略過。", mrn=self.mrn)
                    rejected.add(key)
                return None
            backfilled.add(key)
            return case, key

        need_glaucoma_numeric = glaucoma

        def fetch_case_numeric(case, key, *, refresh_case=False):
            nonlocal need_glaucoma_numeric
            source_key = "numeric-case:" + key
            issue_count = len(self.issues)
            force_case = refresh_case or self.options["force"]
            result = self.query(source_key, "numeric",
                                lambda: self.shared(resources.case_numeric, self.mrn, case, force=force_case)
                                if resources else self.sdk().records.get_numeric_report(case),
                                expected_mrn=case.mrn, refresh=refresh_case,
                                validator=lambda value, _, case=case: validate_case_report(value, self.mrn, case),
                                canonical=bool(resources))
            if glaucoma:
                # Only the actual encounter owns this report in the shared cache.
                need_glaucoma_numeric = result is not None and not has_measurement_history(
                    result, case.visit_date.isoformat(), today().isoformat(), glaucoma=True)
            return result is not None and len(self.issues) == issue_count

        # The latest eye clinic report can carry prior measurement dates. Only
        # request it when the bulk response has no usable eye data in scope.
        # A timeout or access error on a bulk index must not expand into a
        # separate network request for every recent visit. A parsed partial
        # index can still be completed using the usual targeted fallback.
        numeric_available = "numeric-history" not in self.unavailable
        numeric_cases_complete = numeric_available
        glaucoma_visits = defaultdict(list)
        if glaucoma:
            if unknown_dates:
                self.state.issue("就診清單", "部分眼科門診缺少日期，無法核對區間。", code="VISIT_DATE_UNKNOWN", mrn=self.mrn)
            for raw in eligible:
                case = model(VisitCase, raw)
                glaucoma_visits[raw["visit_date"]].append(case)

            def read_day(day):
                nonlocal numeric_cases_complete
                for case in glaucoma_visits.pop(day, ()):
                    self.glaucoma_soap(resources, case)
                    if need_glaucoma_numeric:
                        acquired = fetch_case_numeric(case, digest(case.identity), refresh_case=refresh and case.visit_date == today())
                        numeric_cases_complete = acquired and numeric_cases_complete

            # Publish the most recent measurements and prescriptions before
            # retrieving any attachment or reading a historical case.
            if glaucoma_visits:
                read_day(max(glaucoma_visits))
        has_eye_values = any(self.in_range(day) for day in eye_history_days)
        if cataract and not has_eye_values and numeric_available:
            case = latest_eye_outpatient(visits, self.mrn)
            if case:
                key = digest(case.identity)
                backfilled.add(key)
                numeric_cases_complete = fetch_case_numeric(case, key, refresh_case=refresh and case.visit_date == today())

        if not eye_analysis:
            for raw in eligible:
                self.state.check_cancel()
                old_visit = raw["visit_date"] < numeric_cutoff
                if cataract and is_eye_visit(raw) and not (has_eye_values and old_visit):
                    continue
                if not old_visit and (numeric is not None or not numeric_available):
                    continue
                selected = backfill_case(raw)
                if selected:
                    numeric_cases_complete = fetch_case_numeric(*selected) and numeric_cases_complete

        sources = {}
        categories = ("*",) if eye_analysis else ("*", "OR")
        visit_step = self.store.step(self.mrn, "visits")
        visits_saved = ((visit_step["assessment"].get("same_since") or visit_step["saved_at"])
                        if visit_step and visit_step["payload"] == visits else "")
        indexes = OrderIndexes(self.review.app, self.mrn, cases, visits_saved=visits_saved) if resources else None
        update_indexes = refresh or self.options["force"]
        for category in categories:
            # A successful empty visit index still permits patient-wide history.
            if visits is None:
                continue
            key = "orders-history:" + category
            update = refresh_index(key)
            if not indexes and eye_analysis and not update:
                saved = self.store.step(self.mrn, key)
                update = bool(saved and visits_saved and saved["saved_at"] < visits_saved)
            result = self.query(key, "order_index",
                                lambda category=category, update=update: self.shared(indexes.acquire, category=category,
                                                                                   force=update)
                                if indexes else self.sdk().orders.get_order_history(
                                    self.mrn, OrderHistoryFilter(category=category), verified_cases=cases), refresh=update,
                                validator=lambda value, _: validate_order_index(value, self.allowed_mrns), canonical=bool(indexes))
            if result is not None:
                sources[category] = result
        history_incomplete = len(sources) < len(categories)
        history_parsed = all(order_index_complete(self.store.step(self.mrn, "orders-history:" + category)) for category in sources)
        history_complete = not history_incomplete and history_parsed
        # Salvage known eye clinic encounters without fanning out to all
        # departments. No set of outpatient reads establishes full history.
        history_available = not any("orders-history:" + category in self.unavailable for category in categories)
        order_indices_complete = visits is not None and history_complete
        order_cases = set()
        for raw in eligible:
            self.state.check_cancel()
            if eye_analysis and not is_eye_visit(raw):
                continue
            if raw["visit_date"] >= order_cutoff and not (history_available and not history_complete):
                continue
            selected = backfill_case(raw)
            if selected is None:
                continue
            case, key = selected
            order_cases.add(key)
            result = self.query("orders-case:" + key, "order_index",
                                lambda case=case: self.shared(indexes.acquire, case=case, force=update_indexes)
                                if indexes else self.sdk().orders.get_case_orders(case), expected_mrn=case.mrn, refresh=refresh,
                                validator=lambda value, _, case=case: validate_case_orders(value, case), canonical=bool(indexes))
            if result is not None:
                sources[key] = result
            if result is None or not order_index_complete(self.store.step(self.mrn, "orders-case:" + key)):
                order_indices_complete = False
        # Successful reads are already in sources. Only revisit missed branches.
        missing_keys = [] if indexes else ["orders-case:" + key for key in order_cases if key not in sources]
        for saved in self.store.steps_for(self.mrn, missing_keys).values():
            source = saved["key"].removeprefix("orders-case:")
            if source in order_cases:
                case = case_models[source]
                try:
                    validate_case_orders(saved["payload"], case)
                    sources.setdefault(source, saved["payload"])
                except (TypeError, ValueError):
                    pass
        if eye_analysis and not glaucoma:
            self.store.save_step(self.mrn, SCOPE_KEY, "order_scope", {
                "scope": ORDER_SCOPE, "visit_signature": digest(visits),
                "history_complete": history_complete, "case_keys": sorted(order_cases),
                "complete": order_indices_complete and not (self.options.get("start") or self.options.get("end")),
            }, self.settings.username)
        if indexes:
            sources, _ = indexes.current(categories=categories, case_keys=order_cases)
        groups = defaultdict(list)
        for source, orders in sources.items():
            for order in orders:
                if not order_in_context(order, contexts, history_mrn=self.mrn):
                    continue
                expected = ((order.get("mrn") if order.get("mrn") in self.allowed_mrns else None)
                            if source in {"*", "OR"} else case_sources.get(source))
                name = order.get("name", "")
                matches = glaucoma_exam(name) if glaucoma else any(term_match(name, t) for t in terms)
                if not expected or order.get("mrn") != expected or not matches:
                    continue
                groups[order_identity(order)].append({"source": source, "order": order})
        if glaucoma:
            reports = defaultdict(dict)
            for key, variants in groups.items():
                order = variants[0]["order"]
                day = iso_day(order.get("execution_date")) or iso_day(order.get("order_date"))
                if day and self.in_range(day) and day <= today().isoformat():
                    reports[day][key] = variants
            for day in sorted(glaucoma_visits.keys() | reports.keys(), reverse=True):
                read_day(day)
                self.collect_reports(reports[day], glaucoma=True)
            if visits is not None:
                self.query("surgery-index", "surgery_index", lambda: self.shared(
                    resources.surgery_index, self.mrn, force=refresh or self.options["force"]), canonical=True)
            self.check()
            marker = {
                "order_scope": ORDER_SCOPE,
                "requested_start": self.options["start"], "requested_end": self.options["end"],
                "complete": not self.issues and not unknown_dates and order_indices_complete and numeric_cases_complete,
                "visits": len(eligible), "reports": sum(map(len, reports.values())),
                "unknown_date_cases": unknown_dates,
            }
            previous = self.store.step(self.mrn, "glaucoma-coverage")
            if marker["complete"] and previous and checked_today(previous["saved_at"]):
                from .retina_case import default_period

                prior = previous["payload"]
                period = default_period()
                # A successful targeted refresh must not erase a complete
                # daily pass, even when the requested periods are disjoint.
                if prior.get("complete") and covers_period(prior, period) and not covers_period(marker, period):
                    return visits
            self.store.save_step(self.mrn, "glaucoma-coverage", "glaucoma_coverage", marker, self.settings.username, version=False)
            return visits
        self.collect_reports(groups)
        coverage = {
            "numeric_history_start": numeric_cutoff, "order_history_start": order_cutoff,
            "earliest_visit": min(available_dates) if available_dates else "",
            "latest_visit": max(available_dates) if available_dates else "",
            "backfilled_cases": len(backfilled), "unsupported_cases": list(unsupported.values()),
            "numeric_cases_complete": numeric_cases_complete,
            "unknown_date_cases": unknown_dates, "issues": self.issues,
            "requested_start": self.options.get("start", ""), "requested_end": self.options.get("end", ""),
            "order_scope": ORDER_SCOPE if eye_analysis else "all",
            "note": ("歷年醫囑依檢查名稱收集，不限開立科別或就診類型。超出歷年範圍或索引解析不完整時另補查眼科門診。"
                     if eye_analysis else "涵蓋院方回傳的歷史索引與可補查門診，無法補查的住院／急診另列。"),
        }
        self.store.save_step(self.mrn, "coverage", "coverage", coverage, self.settings.username)
        return visits

    def glaucoma_soap(self, resources, case):
        from .review import case_key

        key = case_key(case)
        if self.review.db.deleted_since(key, ""):
            return
        def acquire():
            result = self.shared(resources.soap, self.mrn, case, self.member, require_medications=True,
                                 force=self.options["refresh"] and case.visit_date == today())
            structure = (result.value.get("record") or {}).get("soap_structure") or {}
            if structure.get("parsing_issues"):
                result = replace(result, assessment={"complete": False, "issues": [{"code": "SOAP_PARTIAL"}]})
            # The encounter and full selector have already been verified by
            # the shared service. Retain only its outcome in this collector.
            return replace(result, value={"empty": result.value["empty"]})
        self.query("glaucoma-soap:" + key, "soap", acquire, canonical=True)

    def collect_reports(self, groups, *, glaucoma=False):
        refresh = self.options["refresh"]
        for key, variants in groups.items():
            self.check()
            if self.options.get("lazy_cataract_orders"):
                continue
            order = min((v["order"] for v in variants),
                        key=lambda o: {"COMPLETED": 0, "UNKNOWN": 1, "NOT_EXECUTED": 2}[
                            classify_order_execution(o.get("status", ""))])
            when = iso_day(order.get("execution_date")) or iso_day(order.get("order_date"))
            if when and not self.in_range(when):
                continue
            steps = self.store.steps_for(self.mrn, ["collected-order:" + key, "history-order:" + key])
            order_rows = [v["order"] for v in variants]
            revision = order_revision(order_rows)
            reviewed, cached = current_reports(steps, key, order_rows, revision=revision)
            # Check recent study manifests for photos appended without an
            # order change. Validated attachment bytes still come from cache.
            recent = (today() - timedelta(days=CACHE.order_history_days)).isoformat()
            refresh_manifest = glaucoma and refresh and when >= recent
            def assets_available(step):
                return bool(step and result_complete(step["payload"], self.store))
            if (reviewed and reviewed["payload"].get("status") in {"ready", "missing", "not_executed"}
                    and assets_available(reviewed) and not (self.options["force"] or refresh_manifest)
                    and (not refresh or glaucoma and reviewed["payload"].get("status") == "ready")):
                self.state.count(analysis_cached=1)
                continue
            changed = bool(cached and not cached["payload"].get("order_revision")
                           and cached["payload"].get("fingerprint") != digest(unique_refs(order_rows)))
            if (cached and (cached["payload"].get("status") == "complete" or
                            (not refresh and cached["payload"].get("status") in {"no_data", "no_links"}))
                    and assets_available(cached) and not changed and not self.options["force"] and not refresh_manifest):
                self.state.count(analysis_cached=1)
                continue
            boundary = obsolete_through(steps, order_rows, revision)
            metadata = {"order_revision": revision, "date": when, "name": order.get("name", ""),
                        "id": key, "order": order, "sources": variants}
            previous = _previous_images(steps, order, revision) if glaucoma else {}

            def preview(row, metadata=metadata, key=key, boundary=boundary):
                # A resumable preview never counts as a complete report.
                self.check()
                partial = {**row, **metadata, "status": "partial", "obsolete_through": boundary}
                self.store.save_step(self.mrn, "collected-order:" + key, "order", partial,
                                     self.settings.username, version=False)
                if glaucoma and partial.get("assets"):
                    self.review.app.glaucoma_capture.updated(self.mrn)

            if previous and not cached and not reviewed and classify_order_execution(order.get("status", "")) != "NOT_EXECUTED":
                preview({"assets": list(previous.values()), "retained_assets": list(previous),
                         "texts": [], "branches": []})
            value = self.collect_order(variants, key, changed or refresh, boundary=boundary,
                                       preview=preview if glaucoma and not previous else None)
            if previous and not value["assets"] and value["status"] in {"no_data", "no_links", "complete"}:
                value["status"] = "partial"
                message = "新版報告未提供附件，仍保留先前影像。"
                self.state.issue("醫囑報告", message, code="REPORT_IMAGES_MISSING", mrn=self.mrn)
                self.issues.append({"key": key, "message": message, "code": "REPORT_IMAGES_MISSING"})
            if boundary and value["status"] == "partial":
                value["obsolete_through"] = boundary
            if previous and value["status"] == "partial":
                # A failed replacement cannot withdraw the last readable
                # version. Keep its references distinct from the new list.
                retained = previous.keys() - {asset["digest"] for asset in value["assets"]}
                value["retained_assets"] = [sha for sha in previous if sha in retained]
                value["assets"].extend(previous[sha] for sha in value["retained_assets"])
            value.update(metadata)
            self.store.save_step(self.mrn, "collected-order:" + key, "order", value, self.settings.username)
            if glaucoma and value.get("assets"):
                self.review.app.glaucoma_capture.updated(self.mrn)

    def latest_eye_soap(self, visits):
        """Save the newest readable eye SOAP without changing a review task or its tags."""
        if visits is None:
            return
        from .review import case_key

        resources = getattr(getattr(self.review, "app", None), "resources", None)

        candidates = []
        for raw in visits:
            case = model(VisitCase, raw)
            if (case.patient_mrn == self.mrn and case.case_type == "O" and case.visit_date
                    and case.visit_date <= today()
                    and "眼科" in (case.section_name + " " + case.section_code)):
                candidates.append(case)
        candidates = sorted({case.identity: case for case in candidates}.values(),
                            key=lambda case: case.visit_date, reverse=True)
        failed = False
        for case in candidates:
            self.check()
            key = case_key(case)
            request = "cataract-soap:" + key
            if request in self.seen:
                failed = failed or self.seen[request] is None
                continue
            if self.review and self.review.db.deleted_since(key, ""):
                continue
            if (self.options.get("mrn") and not (self.options["force"] or self.options["refresh"])
                    and self.store.step(self.mrn, "cataract-soap-empty:" + key)):
                continue
            refresh_note = self.options["force"] or (self.options["refresh"] and case.visit_date == today())
            cached = self.store.library.get_record(key) if not resources and not refresh_note else None
            if (cached and cached.get("mrn") == self.mrn
                    and encounter_cache(case.visit_date.isoformat(), cached["updated_at"])):
                self.store.save_step(self.mrn, "cataract-soap", "cataract_soap",
                                     {"status": "ready", "record_id": key}, self.settings.username)
                self.state.count(analysis_cached=1)
                return
            try:
                self.state.update(stage="analysis", message=f"{self.member.get('name') or self.mrn} · 最新眼科 SOAP")
                acquired = self.shared(resources.soap, self.mrn, case, self.member,
                    force=refresh_note) if resources else None
                soap = None if acquired else self.sdk().records.get_soap(case)
                if not acquired and (not isinstance(soap, SoapRecord) or soap.case.identity != case.identity
                                     or soap.case.patient_mrn != self.mrn):
                    raise ValueError("眼科 SOAP 就診識別不符。")
                self._repaired(request)
                if acquired.value["empty"] if acquired else not soap.full_text.strip():
                    self.store.save_step(self.mrn, "cataract-soap-empty:" + key, "cataract_soap",
                                         {"status": "empty", "record_id": key}, self.settings.username)
                    self.seen[request] = "empty"
                    continue
                record = acquired.value["record"] if acquired else {"id": key, "mrn": self.mrn, "name": self.member.get("name", ""),
                          "date": case.visit_date.isoformat(), "section": case.section_name,
                          "section_code": case.section_code, "case_no": case.case_no,
                          "source_mrn": case.mrn, "case_index": case.index,
                          "doctor": case.doctor_name, "doctor_card": case.doctor_card,
                          **soap_snapshot(soap)}
                if not acquired:
                    self.store.library.save_record(record, self.settings.username, self.state.data["id"])
                self.store.save_step(self.mrn, "cataract-soap", "cataract_soap",
                                     {"status": "ready", "record_id": key}, self.settings.username)
                self.state.count(**{"analysis_cached" if acquired and acquired.source != "network" else "analysis_fetched": 1})
                self.state.checkpoint()
                return
            except (Cancelled, StorageError, AuthenticationError, AnalysisYield):
                raise
            except Exception as exc:
                if should_pause(exc):
                    raise
                self._defer(request, exc)
                failed = True
                self.seen[request] = None
                message, code = safe_failure(exc)
                self.issues.append({"key": "cataract-soap:" + key, "message": message, "code": code})
                self.state.issue("最新眼科 SOAP", message, code=code, mrn=self.mrn)
        if not failed:
            self.store.save_step(self.mrn, "cataract-soap", "cataract_soap",
                                 {"status": "missing" if candidates else "no_visit", "record_id": ""},
                                 self.settings.username)

    def in_range(self, day):
        return not ((self.options.get("start") and day < self.options["start"])
                    or (self.options.get("end") and day > self.options["end"]))

    def collect_order(self, variants, order_key, changed, *, boundary="", preview=None):
        row = {"texts": [], "assets": [], "branches": [], "status": "complete", "report_cache_revision": 1}
        orders = [v["order"] for v in variants]
        if all(classify_order_execution(o.get("status", "")) == "NOT_EXECUTED" for o in orders):
            return {**row, "status": "not_executed"}
        details, reports, pdfs, studies, images = [], [], [], [], []
        for order in orders:
            details.extend([order.get("detail_ref")])
            reports.extend([order.get("report_ref")])
            pdfs.extend(order.get("pdf_refs") or [])
            studies.extend([order.get("pacs_ref")])

        def fetch(cls, method, reference, *, binary=False):
            key = method + ":" + digest(reference)
            update = not binary and (changed or stale_metadata(self.store, self.mrn, key, boundary))
            resources = getattr(getattr(self.review, "app", None), "resources", None)
            def operation():
                source_mrn = reference.get("mrn", "")
                if source_mrn not in self.allowed_mrns:
                    raise ValueError("報告參照病歷號未經就診清單核對。")
                validate_patient(reference, source_mrn)
                image = method == "download_pacs_image"
                if resources:
                    return self.shared(resources.branch, self.mrn, cls, method, reference,
                        verified_cases=self.verified_cases, force=self.options["force"] or update,
                        fast_attachment=image)
                orders = self.sdk().orders
                with report_attachment_downloads() if image else nullcontext():
                    return getattr(orders, method)(model(cls, reference))
            # Retry metadata-only / empty report branches when explicitly refreshing.
            value = self.query(key, "asset" if binary else "report",
                               operation,
                               refresh=update, binary=binary,
                               expected_mrn=reference.get("mrn", ""), canonical=bool(resources))
            complete = value is not None and (binary or branch_complete(value))
            row["branches"].append({"key": key, "status": "ok" if complete else "failed"})
            if not complete:
                row["status"] = "partial"
            return value

        for ref in unique_refs(details):
            detail = fetch(OrderDetailRef, "get_order_detail", ref)
            if detail:
                reports.extend(detail.get("report_refs") or [])
                pdfs.extend(detail.get("pdf_refs") or [])
                studies.extend(detail.get("pacs_refs") or [])
        for ref in unique_refs(reports):
            report = fetch(OrderReportRef, "get_order_report", ref)
            if report:
                if report.get("report_text") or report.get("fields"):
                    row["texts"].append({"text": report.get("report_text", ""), "fields": report.get("fields", {}),
                                         "status": report.get("report_data_status", ""), "reference": ref,
                                         "text_extraction_notes": report.get("text_extraction_notes", [])})
                pdfs.extend(report.get("pdf_refs") or [])
                studies.extend(report.get("pacs_refs") or [])
        for ref in unique_refs(studies):
            study = fetch(PacsStudyRef, "get_pacs_study", ref)
            if study:
                images.extend(study.get("images") or [])
                if not study.get("images"):
                    row.setdefault("empty_reasons", []).append(study.get("empty_reason") or "PACS 未提供影像")
        for cls, method, refs in ((PdfAttachmentRef, "download_pdf", pdfs),
                                  (PacsImageRef, "download_pacs_image", images)):
            for ref in unique_refs(refs):
                asset = fetch(cls, method, ref, binary=True)
                if asset:
                    row["assets"].append({**asset, "reference": ref})
                    if preview and len(row["assets"]) == 1:
                        preview(row)
        if row["status"] == "complete" and not row["assets"] and not row["texts"]:
            row["status"] = "no_data" if row["branches"] else "no_links"
        return row

    def surgery(self):
        # Derive every time from the live SOAP library so deletions cannot resurrect tags.
        from .surgery_candidates import candidates

        rows = candidates(self.store.records(self.mrn))
        self.query("surgery-patient", "surgery_patient",
                   lambda: self.sdk("oppl").surgery.get_patient_info(self.mrn), refresh=self.options["refresh"])
        dates = [r["fields"]["date"] for r in rows if r["fields"]["date"]]
        start = date.fromisoformat(min(dates)) if dates else today()
        end = date.fromisoformat(max(dates)) if dates else today()
        # Search around proposed dates so nearby reschedules are visible.
        start -= timedelta(days=90)
        end += timedelta(days=180)
        key = "schedule:" + digest([self.settings.username, start.isoformat(), end.isoformat()])
        self.query(key, "surgery_schedule",
                   lambda: self.sdk("oppl").surgery.get_schedule(self.settings.username, start, end, mrn=self.mrn),
                   refresh=self.options["refresh"])
