"""Collect or project a verified patient, using identical scopes for both paths."""
from __future__ import annotations

import re
from collections import Counter
from contextlib import contextmanager

from vghks_sdk import VisitCase
from vghks_sdk.core.errors import SDKError, error_info
from vghks_sdk.models import PdfAttachmentRef

from .analysis_fetch import model, validate_patient, validate_visits
from .analysis_store import digest
from .bot_store import fresh
from .clinical_resources import Acquisition
from .connection_state import should_pause
from .library import encounter_cache
from .ophthalmic_orders import is_eye_visit, order_in_eye_context
from .order_indexes import OrderIndexes
from .report_cache import order_revision, result_complete
from .review import case_key
from .review_history import ARCHIVE_MIMES
from .scanner import safe_failure
from .sdk_orders import order_index_complete, validated_report_fields
from .settings import today
from .tool_policy import CACHE

OPTIONS = {"profile": True, "soap": True, "numeric": True, "numeric_history": True,
           "orders": True, "order_files": True, "oct": True, "scans": True, "approvals": True,
           "surgeries": True, "surgery_files": True, "all_surgeries": False}
LEGACY_OPTIONS = {"order_files", "surgery_files", "all_surgeries"}
ASSET_GROUPS = ("orders", "surgeries", "scans")


def options(values, *, legacy=False):
    result = {key: values.get(key, default) for key, default in OPTIONS.items()}
    if any(type(enabled) is not bool for enabled in result.values()):
        raise ValueError("請確認要抓取的眼科資料項目。")
    # Old tasks never requested scan or review lookups. Reopening them must
    # not silently widen a previous request or change a text-only download.
    if legacy or (values.get("id") and values.get("kind") == "eye_export" and "oct" not in values):
        result.update(approvals=False, scans=False, oct=result["order_files"])
    elif "oct" not in values:
        result["oct"] = result["order_files"] and result["orders"]
    for child, parent in (("order_files", "orders"), ("surgery_files", "surgeries"),
                          ("all_surgeries", "surgeries")):
        if not result[parent]:
            if values.get(child):
                raise ValueError("請同時勾選附件所屬的醫囑或手術紀錄。")
            result[child] = False
    if not any(result.values()):
        raise ValueError("請至少勾選一項眼科資料。")
    return result


def order_attachments(scope, name):
    from .eye_oct import is_oct

    return scope["oct" if is_oct(name) else "order_files"]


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
        for raw, case in zip(rows, cases, strict=True):
            if case.case_type != "O" or not is_eye_visit(raw):
                continue
            if not case.case_no or not case.visit_date:
                self.issue("visits", "INCOMPLETE_VISIT")
            elif case.visit_date <= today():
                if case.identity in ambiguous:
                    continue
                if case.identity in selected and selected[case.identity] != case:
                    ambiguous.add(case.identity)
                    del selected[case.identity]
                    self.issue("visits", "AMBIGUOUS_VISIT")
                    continue
                selected[case.identity] = case
        self.counts["visits"] = len(selected)
        return sorted(selected.values(), key=lambda case: case.visit_date, reverse=True)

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

    def _numeric(self, case, visit, position):
        acquired = (self.resources.case_numeric(self.mrn, case, readiness=self.readiness) if self.online
                    else self.resources.cached_numeric(self.app, self.mrn, case, allow_stale=True,
                                                       allow_partial=True))
        if not acquired:
            self.issue("numeric", "MISSING", position)
            return
        tables = acquired.value["tables"]
        partial = (acquired.assessment.get("complete") is False or acquired.assessment.get("issues")
                   or any(t.get("parsing_issues") for t in tables))
        if partial:
            self.issue("numeric", "PARTIAL", position)
        visit.update(numeric={"tables": tables, "saved_at": acquired.saved_at,
                              "status": "partial" if partial else "ready" if tables else "empty"})
        self.counts["numeric"] += 1
        self.counts["numeric_tables"] += len(tables)

    def _order_index(self):
        queries = list(self.indexes.history_queries())
        steps = self.indexes.required_steps(queries=queries)
        self.counts["order_queries"] = len(queries)
        for i, ((category, case), step) in enumerate(zip(queries, steps, strict=True), 1):
            stale = bool(category and step and not fresh(step["saved_at"], CACHE.today_seconds))
            valid = complete(step)
            if self.online and (not valid or stale):
                yield f"核對歷年醫囑 {i} / {len(queries)}"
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
        from .eye_oct import is_oct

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
        orders = [row for row in self.history._public_orders(groups) if row["ophthalmic"]
                  and (self.options["orders"] or self.options["oct"] and is_oct(row["name"]))]
        cases = {(mrn, c.case_type, c.case_no): c for c in self.indexes.cases
                 for mrn in (self.mrn, c.mrn) if c.case_no}
        self.counts["orders"] = len(orders)
        for i, row in enumerate(orders, 1):
            yield f"核對眼科醫囑 {i} / {len(orders)}"
            self.check()
            variants = groups[row["id"]]
            order = variants[0]
            with self.attempt("report", i):
                if any(v.get("case_no") and not order_in_eye_context(v, self.indexes.contexts)
                       or not v.get("case_no") and (v.get("detail_ref") or v.get("report_ref")
                                                    or v["mrn"] != self.mrn) for v in variants):
                    self.issue("orders", "UNVERIFIED_VISIT", i)
                    continue
                ref = order.get("detail_ref") or order.get("report_ref") or {}
                record = {**row, "mrn": order["mrn"], "sequence_no": ref.get("sequence_no", ""),
                          "report_status": "missing"}
                if not self.online:
                    if case := cases.get((order["mrn"], order.get("case_type"), order.get("case_no"))):
                        record["case"] = self._visit_fields(case)
                    self.data["orders"].append(record)
                before = self.counts["order_files"]
                self._report(record, variants, i)
                if self.options["oct"] and is_oct(row["name"]):
                    self.counts["oct_files"] += self.counts["order_files"] - before
                    self.counts["oct_orders"] += 1

    def _report(self, row, variants, position):
        key, attachments = row["id"], order_attachments(self.options, row["name"])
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
        if self.options["orders"] and (texts or details):
            self.counts["reports"] += 1
        row.update(report_status=value.get("status"), report_saved_at=saved, attachments=[])
        if self.options["orders"]:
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
        if any(scope[k] for k in ("soap", "numeric", "orders", "oct", "scans")):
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
        for i, case in enumerate(cases or (), 1):
            if not (scope["soap"] or scope["numeric"] or scope["scans"]):
                break
            visit = self._visit_fields(case)
            if not self.online:
                self.data["visits"].append(visit)
            if scope["soap"]:
                visit["soap_status"] = "missing"
                yield f"眼科門診病歷 {i} / {len(cases)}"
                self.check()
                with self.attempt("soap", i):
                    self._soap(case, visit, i)
            if scope["numeric"]:
                visit["numeric"] = None
                yield f"單次數值 {i} / {len(cases)}"
                self.check()
                with self.attempt("numeric", i):
                    self._numeric(case, visit, i)
        if scope["scans"] and cases is not None:
            from . import eye_scans

            with self.attempt("scans"):
                yield from eye_scans.collect(self, cases)
        if scope["surgeries"]:
            yield "核對手術清單"
            self.check()
            with self.attempt("surgery"):
                yield from self._surgery()
        if cases is not None and (scope["orders"] or scope["oct"]):
            yield from self._order_index()
            if scope["oct"]:
                from . import eye_oct

                with self.attempt("order_index"):
                    yield from eye_oct.collect(self, cases)
            yield from self._orders()
        if scope["approvals"]:
            from . import eye_approvals

            yield from eye_approvals.collect(self)
