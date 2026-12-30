"""Collect or project a verified patient, using identical scopes for both paths."""
from __future__ import annotations

import re
from collections import Counter
from contextlib import contextmanager

from vghks_sdk import VisitCase
from vghks_sdk.core.errors import SDKError, error_info
from vghks_sdk.models import PdfAttachmentRef

from .analysis_fetch import model, order_identity, validate_patient, validate_visits
from .analysis_store import digest
from .bot_store import fresh
from .clinical_resources import Acquisition
from .connection_state import should_pause
from .library import encounter_cache
from .ophthalmic_orders import is_eye_visit, order_in_context
from .order_display import ORDER_TYPES, order_category
from .order_indexes import OrderIndexes
from .report_cache import order_revision, result_complete
from .review import case_key
from .review_history import ARCHIVE_MIMES
from .scanner import safe_failure
from .sdk_orders import order_index_complete, validated_report_fields
from .settings import today
from .tool_policy import CACHE

ORDER_OPTIONS = tuple(f"order_{category}_{part}" for category in ORDER_TYPES for part in ("text", "files"))
BASE_OPTIONS = {"profile": True, "soap": True, "numeric": True, "numeric_history": True,
                "scans": True, "approvals": True, "surgeries": True, "surgery_files": True, "all_surgeries": False}
V3_OPTIONS = {**BASE_OPTIONS, **dict.fromkeys(ORDER_OPTIONS, True)}
EXTENDED_ORDERS = ("order_non_eye_text", "order_non_eye_files")
INPATIENT_SCANS = ("inpatient_scans", "discharge_scans", "progress_scans")
EXTRA_OPTIONS = (*EXTENDED_ORDERS, "non_eye_numeric", "inpatient_visits", *INPATIENT_SCANS)
OPTIONS = {**V3_OPTIONS, **dict.fromkeys(EXTRA_OPTIONS, False)}
V2_OPTIONS = BASE_OPTIONS.keys() | {"orders", "order_files", "oct"}
LEGACY_OPTIONS = {"order_files", "surgery_files", "all_surgeries"}
ASSET_GROUPS = ("orders", "surgeries", "scans")


def options(values, *, legacy=False):
    result = {key: values.get(key, default) for key, default in BASE_OPTIONS.items()}
    result.update((key, values.get(key, False)) for key in EXTRA_OPTIONS)
    # A partial matrix must never silently enable absent categories. Existing v1/v2
    # tasks have a single text flag and separate file flags for OCT and other orders.
    matrix = {key for key in values if key.startswith("order_") and key != "order_files"} - set(EXTENDED_ORDERS)
    if matrix:
        if matrix != set(ORDER_OPTIONS) or {"orders", "order_files", "oct"} & values.keys():
            raise ValueError("請確認眼科醫囑的種類與報告選項。")
        result.update((key, values[key]) for key in ORDER_OPTIONS)
    else:
        text = values.get("orders", True)
        files = values.get("order_files", text)
        oct_files = values.get("oct", files)
        if any(type(v) is not bool for v in (text, files, oct_files)) or (files and not text):
            raise ValueError("請確認眼科醫囑與附件選項。")
        if legacy or (values.get("id") and values.get("kind") == "eye_export" and "oct" not in values):
            result.update(approvals=False, scans=False)
        for category in ORDER_TYPES:
            result[f"order_{category}_text"] = text
            result[f"order_{category}_files"] = oct_files if category == "oct" else files
    if any(type(enabled) is not bool for enabled in result.values()):
        raise ValueError("請確認要抓取的眼科資料項目。")
    if not result["surgeries"]:
        if values.get("surgery_files") or result["all_surgeries"]:
            raise ValueError("請同時勾選手術紀錄。")
        result["surgery_files"] = False
    if not any(result.values()):
        raise ValueError("請至少勾選一項資料。")
    return result


def has_orders(scope):
    return any(scope[key] for key in (*ORDER_OPTIONS, *EXTENDED_ORDERS))


def order_parts(scope, category):
    return scope[f"order_{category}_text"], scope[f"order_{category}_files"]


def pick(value, *fields):
    return {key: value[key] for key in fields if key in value}


def complete(step):
    return order_index_complete(step) and not step["assessment"].get("issues")


def linked_file(store, mrn, asset, *, key=None):
    """Validate the current patient/branch link, including when bytes are shared."""
    sha, size, mime = (asset.get(k) for k in ("digest", "size", "mime"))
    key = key or asset.get("step_key")
    if (not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha)
            or type(size) is not int or size <= 0 or mime not in ARCHIVE_MIMES):
        return None
    if key is not None:
        method = "(?:download_pdf|scan-asset)" if mime == "application/pdf" else "download_pacs_image"
        if not isinstance(key, str) or not re.fullmatch(method + ":[0-9a-f]{64}", key):
            return None
    with store.library.connect() as db:
        owner = db.execute(
            "SELECT 1 FROM analysis_asset_refs r JOIN analysis_assets a USING(digest) "
            "JOIN analysis_steps s ON r.key=s.key AND r.mrn=s.mrn "
            "WHERE r.mrn=? AND r.digest=? AND a.size=? AND a.mime=? AND (? IS NULL OR r.key=?) "
            "AND json_extract(s.payload,'$.digest')=r.digest LIMIT 1",
            (mrn, sha, size, mime, key, key)).fetchone()
    path = store.assets / sha
    return path if owner and not path.is_symlink() and path.is_file() else None


class PatientData:
    """Neither task items nor progress contain copies of SOAP, profiles or reports.

    During collection the canonical resources save each successful read. When packing,
    the same traversal runs entirely on a local snapshot with no SDK or write path.
    """
    def __init__(self, app, member, options, previous, *, files=None, contacts=False):
        self.app, self.member, self.options = app, member, options
        self.review, self.store = app.review, app.analysis.store
        self.history, self.resources = app.review.history, app.resources
        self.mrn = member["mrn"]
        self.files, self.contacts = files, contacts
        self.online = files is None
        self.empty = dict(previous.get("empty_soap", {}))
        self.issues = []
        self.status = "ready"
        self.counts = Counter()
        self.data = {"mrn": self.mrn, "visits": [], "orders": [], "surgeries": [], "scans": []}

    def summary(self):
        return {"mrn": self.mrn, "counts": dict(self.counts), "issues": self.issues,
                "status": self.status, "empty_soap": self.empty}

    def issue(self, part, code, position=None):
        if self.status == "ready":
            self.status = "partial"
        self.issues.append({"part": part, "code": code, **({"position": position} if position else {})})

    def fail(self, status, code):
        self.issue("patient", code)
        self.status = status

    @contextmanager
    def attempt(self, part, position=None):
        try:
            yield
        except (SDKError, ValueError, TypeError, KeyError) as exc:
            if should_pause(exc) or error_info(exc).category == "AUTHORIZATION":
                raise
            self.issue(part, safe_failure(exc)[1] if isinstance(exc, SDKError) else "UNVERIFIED", position)

    def _profile(self):
        if self.online:
            value = self.review.basic_info({"mrn": self.mrn, "patient_name": self.member.get("name", ""),
                                            "force": False}, checkpoint=self.check)
        else:
            value = self.review.db.get("profile", self.mrn, required=False)
        if value and not self.review.valid_profile(value, self.mrn):
            raise ValueError("基本資料身分不符。")
        if not value:
            self.issue("profile", "MISSING")
            return
        name = self.member.get("name") or ""
        if name.strip() and "".join(name.split()) != "".join(value["name"].split()):
            raise ValueError("基本資料姓名不符。")
        fields = ("national_id", "mobile_phone", "home_phone", "phone", "contact") if self.contacts else ()
        self.data["profile"] = pick(value, "mrn", "name", "birthday", "birthday_raw", "sex", "age",
                                    "basic_info_at", *fields)
        if value.get("basic_info_at"):
            self.counts["profile"] = 1
        else:
            self.issue("profile", "PARTIAL")

    def _visits(self):
        if self.online:
            visits = self.resources.visits(self.mrn, readiness=self.readiness)
            rows, saved, assessment = visits.value, visits.saved_at, visits.assessment
        else:
            rows, saved = self.history._visits(self.mrn)
            if rows is None:
                self.issue("visits", "MISSING")
                return None
            assessment = (self.store.step(self.mrn, "visits") or {}).get("assessment", {})
        validate_visits(rows, self.mrn)
        if assessment.get("complete") is False or assessment.get("issues"):
            self.issue("visits", "PARTIAL")
        self.data["visits_checked_at"] = saved
        cases = [model(VisitCase, row) for row in rows]
        self.indexes = OrderIndexes(self.app, self.mrn, cases,
                                    visits_saved=assessment.get("same_since") or saved)
        self.proof = self.resources.prepare_cases(self.mrn, cases) if self.online else None
        selected, ambiguous = {}, set()
        scope = self.options
        other = scope["non_eye_numeric"] or any(scope[k] for k in EXTENDED_ORDERS)
        eye = has_orders(scope) or any(scope[k] for k in ("soap", "numeric", "scans"))
        eyes, others, admissions = [], [], []
        for raw, case in zip(rows, cases, strict=True):
            if case.case_type == "O":
                if is_eye_visit(raw):
                    target = eyes if eye else None
                else:
                    target = others if other else None
                if target is None:
                    continue
            elif case.case_type == "A" and scope["inpatient_visits"]:
                target = admissions
            else:
                continue
            if not case.case_no or not case.visit_date:
                self.issue("visits", "INCOMPLETE_VISIT")
            elif case.visit_date <= today():
                if case.identity in ambiguous:
                    continue
                if case.identity in selected and selected[case.identity][0] != case:
                    ambiguous.add(case.identity)
                    del selected[case.identity]
                    self.issue("visits", "AMBIGUOUS_VISIT")
                    continue
                selected[case.identity] = case, target
        for case, target in sorted(selected.values(), key=lambda pair: pair[0].visit_date, reverse=True):
            target.append(case)
        self.counts["visits"] = len(eyes)
        if scope["inpatient_visits"]:
            self.counts["inpatient_visits"] = len(admissions)
        return eyes, others, admissions

    def _numeric_history(self):
        step = self.store.step(self.mrn, "numeric-history")
        if self.online:
            refresh = bool(step and not fresh(step["saved_at"], CACHE.today_seconds))
            acquired = self.resources.numeric_history(self.mrn, readiness=self.readiness, force=refresh)
            step = {"payload": acquired.value, "assessment": acquired.assessment,
                    "saved_at": acquired.saved_at}
        if not step:
            self.issue("numeric_history", "MISSING")
            return
        value = step["payload"]
        if value.get("mrn") != self.mrn:
            raise ValueError("歷年數值病人不符。")
        validate_patient(value, self.mrn)
        if not self.resources.usable_numeric_history(self.mrn, step):
            self.issue("numeric_history", "PARTIAL")
        self.counts["history_tables"] = len(value["tables"])
        if not self.online:
            self.data["numeric_history"] = {"saved_at": step["saved_at"], "tables": value["tables"]}

    def _soap(self, case, visit, position):
        selector = digest(self.resources._case_selector(case))
        empty_at = self.empty.get(selector)
        if empty_at and (not self.online or encounter_cache(case.visit_date.isoformat(), empty_at)):
            record = self.store.library.get_record(case_key(case), include_versions=False)
            if not record or record["updated_at"] <= empty_at:
                visit.update(soap_status="empty", soap_saved_at=empty_at)
                self.counts["empty_soap"] += 1
                return
        if self.online:
            acquired = self.resources.soap(self.mrn, case, self.member, readiness=self.readiness)
            if acquired.value["empty"]:
                self.empty[selector] = acquired.saved_at
                self.counts["empty_soap"] += 1
                return
            record = acquired.value["record"]
        else:
            record = self.store.library.get_record(case_key(case), include_versions=False)
        if (not record or record.get("id") != case_key(case)
                or not self.resources.cached_soap_record(record, self.mrn, case,
                                                         allow_stale=True, allow_partial=True)):
            self.issue("soap", "MISSING", position)
            return
        self.empty.pop(selector, None)
        partial = bool((record.get("soap_structure") or {}).get("parsing_issues"))
        if partial:
            self.issue("soap", "PARTIAL", position)
        visit.update(soap_status="partial" if partial else "ready", soap_saved_at=record["updated_at"],
                     **pick(record, "soap", "soap_structure"))
        self.counts["soap"] += 1

    def _numeric(self, case, visit, position, part):
        acquired = (self.resources.case_numeric(self.mrn, case, readiness=self.readiness) if self.online
                    else self.resources.cached_numeric(self.app, self.mrn, case, allow_stale=True,
                                                       allow_partial=True))
        if not acquired:
            self.issue(part, "MISSING", position)
            return
        tables = acquired.value["tables"]
        partial = (acquired.assessment.get("complete") is False or acquired.assessment.get("issues")
                   or any(t.get("parsing_issues") for t in tables))
        if partial:
            self.issue(part, "PARTIAL", position)
        visit.update(numeric={"tables": tables, "saved_at": acquired.saved_at,
                              "status": "partial" if partial else "ready" if tables else "empty"})
        self.counts[part] += 1
        self.counts[part + "_tables"] += len(tables)

    def _order_index(self, cases):
        from .retina_download.shared_index import current_index

        queries = list(self.indexes.history_queries())
        # Some reports and images are only linked on the individual visit.
        # Merge the queries once per patient, regardless of the number of types.
        covered = {case.identity for _, case in queries if case is not None}
        queries.extend((None, case) for case in cases if case.identity not in covered)
        steps = self.indexes.required_steps(queries=queries)
        self.counts["order_queries"] = len(queries)
        for i, ((category, case), step) in enumerate(zip(queries, steps, strict=True), 1):
            valid = complete(step)
            stale = False
            if valid and self.online:
                if category or case.visit_date == today():
                    stale = not fresh(step["saved_at"], CACHE.today_seconds)
                elif case.identity not in covered:
                    stale = not current_index(case, step)
            if self.online and (not valid or stale):
                yield f"核對醫囑索引 {i} / {len(queries)}"
                self.check()
                with self.attempt("order_index", i):
                    acquired = self.indexes.acquire(category=category, case=case, readiness=self.readiness,
                                                    force=stale)
                    valid = not acquired.assessment.get("issues") and acquired.assessment.get("complete") is not False
                    if not valid:
                        self.issue("order_index", "PARTIAL", i)
                    if valid:
                        self.counts["order_queries_done"] += 1
            elif valid:
                self.counts["order_queries_done"] += 1
            else:
                self.issue("order_index", "PARTIAL" if step else "MISSING", i)

    def _visit_fields(self, case):
        return {**pick(self.resources._case_selector(case), "mrn", "case_no", "case_type",
                       "visit_date", "section_name", "section_code", "doctor_name", "index"),
                "lookup_mrn": self.mrn}

    def _orders(self):
        with self.store.library.read_snapshot():
            sources, saved = self.indexes.current()
        self.data["orders_checked_at"] = saved
        groups = {}
        for rows in sources.values():
            for row in rows:
                if row.get("mrn") not in self.indexes.allowed:
                    self.issue("orders", "UNVERIFIED_PATIENT")
                    continue
                with self.attempt("orders"):
                    validate_patient(row, row["mrn"])
                    groups.setdefault(self.history._order_key(row), []).append(row)
        # Use exactly the category shown by the review page, across departments.
        orders = []
        for row in self.history._public_orders(groups):
            if not row["name"].strip():
                if any(self.options[k] for k in EXTENDED_ORDERS):
                    self.issue("orders", "UNVERIFIED")
                continue
            category = order_category(row["name"]) or "non_eye"
            if any(order_parts(self.options, category)):
                orders.append((row, category))
        cases = {(mrn, c.case_type, c.case_no): c for c in self.indexes.cases
                 for mrn in (self.mrn, c.mrn) if (mrn, c.case_type, c.case_no) in self.indexes.contexts}
        self.counts["orders"] = len(orders)
        for i, (row, category) in enumerate(orders, 1):
            yield f"核對醫囑 {i} / {len(orders)}"
            self.check()
            variants = groups[row["id"]]
            order = variants[0]
            with self.attempt("report", i):
                # Only recognized eye exams or a direct attachment without a
                # case number can stand on a patient-wide history alone.
                history_mrn = self.mrn if category != "non_eye" or not order.get("case_no") else None
                if any(not order_in_context(v, self.indexes.contexts, history_mrn=history_mrn) for v in variants):
                    self.issue("orders", "UNVERIFIED_VISIT", i)
                    continue
                ref = order.get("detail_ref") or order.get("report_ref") or {}
                record = {**row, "order_type": category, "mrn": order["mrn"], "sequence_no": ref.get("sequence_no", ""),
                          "report_status": "missing"}
                if not self.online:
                    if case := cases.get((order["mrn"], order.get("case_type"), order.get("case_no"))):
                        record["case"] = self._visit_fields(case)
                    elif order.get("case_no"):
                        record["history_only"] = True
                    elif order.get("pacs_ref") or order.get("pdf_refs"):
                        # Bind the offline ID to both the clinical fields and
                        # the online digest, never a PACS link or PDF path.
                        record["direct_digest"] = row["id"]
                        record["id"] = order_identity({**record, "offline_direct_digest": row["id"]})
                    self.data["orders"].append(record)
                self.counts[category + "_orders"] += 1
                before = self.counts["order_files"]
                self._report(row["id"], record, variants, i)
                self.counts[category + "_files"] += self.counts["order_files"] - before

    def _report(self, key, row, variants, position):
        include_text, attachments = order_parts(self.options, row["order_type"])
        if not any(v.get(name) for v in variants for name in (
                "detail_ref", "report_ref", "pacs_ref", "pdf_refs")):
            row["report_status"] = "no_links"
            self.counts["no_links"] += 1
            return
        steps = self.store.steps_for(self.mrn, ["history-order:" + key, "collected-order:" + key,
                                                "history-order-text:" + key])
        value, saved = self.history._saved_report(steps, key, variants)
        revision = order_revision(variants)
        text = steps.get("history-order-text:" + key)
        if (not attachments and text and text["payload"].get("order_revision") == revision
                and (not value or text["saved_at"] > saved)):
            value, saved = text["payload"], text["saved_at"]
        if value and value.get("id") != key:
            raise ValueError("報告與醫囑不符。")
        if self.online:
            # Branch cache hits still verify owner, revision, size and digest.
            # Rebuild only incomplete manifests and legacy text-less compositions.
            if (not value or not result_complete(value, self.store)
                    or value.get("order_revision") != revision
                    or not self._intact(value) and attachments):
                value = self.history.collect_report(
                    {"mrn": self.mrn, "reference": key}, variants, {row["mrn"]}, self.proof,
                    checkpoint=self.check, attachments=attachments)
        if not value:
            self.issue("report", "MISSING", position)
            return
        if not result_complete(value, self.store):
            self.issue("report", "PARTIAL", position)
        details, texts = [], []
        for name, output in (("details", details), ("texts", texts)):
            for item in value.get(name, []):
                with self.attempt("report", position):
                    fields = validated_report_fields(item.get("fields", {}), row["mrn"], row["case_no"])
                    output.append({**pick(item, "text", "status", "text_extraction_notes"), "fields": fields})
        if include_text and (texts or details):
            self.counts["reports"] += 1
            self.counts[row["order_type"] + "_reports"] += 1
        row.update(report_status=value.get("status"), report_saved_at=saved, attachments=[])
        if include_text:
            row.update(details=details, texts=texts)
        if attachments:
            for asset in value.get("assets", []):
                self._file(asset, row, "order_files", position)

    def _intact(self, value):
        from .clinical_resources import _intact

        for asset in value.get("assets", []):
            path = linked_file(self.store, self.mrn, asset)
            if not path or not _intact(path, asset["digest"], asset.get("size")):
                return False
        return True

    def _file(self, asset, row, part, position, *, key=None):
        if not self.online:
            file = self.files.add(asset, key=key)
            if not file:
                self.issue(part, "FILE_UNAVAILABLE", position)
                return
            row["attachments"].append(file)
        self.counts[part] += 1

    def _surgery(self):
        all_surgeries = self.options["all_surgeries"]
        if self.online:
            acquired = self.resources.surgery_index(self.mrn, readiness=self.readiness, all_surgeries=all_surgeries)
        else:
            step = self.resources.cached_surgery_index(self.mrn, all_surgeries=all_surgeries, allow_stale=True)
            if not step:
                self.issue("surgery", "MISSING")
                return
            acquired = Acquisition(step["payload"], "cache", step["saved_at"], step["assessment"])
        index = acquired.value
        if index.get("mrn") != self.mrn:
            raise ValueError("手術病人不符。")
        validate_patient(index, self.mrn)
        if not all_surgeries and any(r.get("category") == "other" for r in index["records"]):
            raise ValueError("手術範圍不符。")
        self.data["surgery_checked_at"] = acquired.saved_at
        if index.get("issues") or acquired.assessment.get("complete") is False:
            self.issue("surgery", "PARTIAL")
        self.counts["surgeries"] = len(index["records"])
        for i, value in enumerate(index["records"], 1):
            row = pick(value, "surgery_date", "procedure", "titles", "category", "surgery_record_available")
            row["attachments"] = []
            if not self.online:
                self.data["surgeries"].append(row)
            if not self.options["surgery_files"]:
                continue
            for ref in value["refs"]:
                yield f"核對手術紀錄 {i} / {len(index['records'])}"
                self.check()
                with self.attempt("surgery_files", i):
                    PdfAttachmentRef(**ref)
                    key = "download_pdf:" + digest(ref)
                    if self.online:
                        asset = self.resources.surgery_record(self.mrn, index, ref).value
                    else:
                        step = self.store.step(self.mrn, key)
                        if not complete(step) or step["payload"].get("mime") != "application/pdf":
                            self.issue("surgery_files", "MISSING", i)
                            continue
                        asset = step["payload"]
                    self._file(asset, row, "surgery_files", i, key=key)

    def _outpatient(self, cases, *, eye):
        part = "numeric" if eye else "non_eye_numeric"
        label = "眼科" if eye else "其他科"
        for i, case in enumerate(cases, 1):
            visit = self._visit_fields(case)
            if not self.online:
                self.data["visits"].append(visit)
            if eye and self.options["soap"]:
                visit["soap_status"] = "missing"
                yield f"眼科門診病歷 {i} / {len(cases)}"
                self.check()
                with self.attempt("soap", i):
                    self._soap(case, visit, i)
            if self.options[part]:
                visit["numeric"] = None
                yield f"{label}門診單次數值 {i} / {len(cases)}"
                self.check()
                with self.attempt(part, i):
                    self._numeric(case, visit, i, part)

    def collect(self, readiness=None, check=lambda: None):
        self.readiness, self.check = readiness, check
        scope = self.options
        if scope["profile"]:
            yield "核對病人基本資料"
            self.check()
            try:
                self._profile()
            except SDKError as exc:
                if should_pause(exc) or error_info(exc).category == "AUTHORIZATION":
                    raise
                self.issue("profile", safe_failure(exc)[1])
            except (KeyError, TypeError, ValueError):
                self.fail("error", "UNVERIFIED_PATIENT")
                return
        cases = None
        eye_visits = any(scope[k] for k in ("soap", "numeric", "scans"))
        if has_orders(scope) or eye_visits or scope["non_eye_numeric"] or scope["inpatient_visits"]:
            yield "核對歷次就診"
            self.check()
            try:
                cases = self._visits()
            except (KeyError, TypeError, ValueError):
                self.fail("error", "UNVERIFIED_VISIT")
                return
        if scope["numeric_history"]:
            yield "核對歷年數值"
            self.check()
            with self.attempt("numeric_history"):
                self._numeric_history()
        eyes, others, admissions = cases or ([], [], [])
        if cases is not None:
            if eye_visits:
                yield from self._outpatient(eyes, eye=True)
            if scope["non_eye_numeric"]:
                yield from self._outpatient(others, eye=False)
            if not self.online:
                self.data["visits"].extend(self._visit_fields(case) for case in admissions)
        scan_parts = [k for k in ("scans", *INPATIENT_SCANS) if scope[k]]
        if scan_parts and (cases is not None or scan_parts != ["scans"]):
            from . import eye_scans

            with self.attempt(scan_parts[0]):
                yield from eye_scans.collect(self, eyes if scope["scans"] else [])
        if scope["surgeries"]:
            yield "核對手術清單"
            self.check()
            with self.attempt("surgery"):
                yield from self._surgery()
        if cases is not None and has_orders(scope):
            outpatient = eyes + others if any(scope[k] for k in EXTENDED_ORDERS) else eyes
            yield from self._order_index(outpatient)
            yield from self._orders()
        if scope["approvals"]:
            from . import eye_approvals

            yield from eye_approvals.collect(self)
