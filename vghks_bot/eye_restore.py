"""Rebuild the existing chart and analysis projections in a new offline account."""
from __future__ import annotations

import re
from datetime import datetime

from vghks_sdk import VisitCase
from vghks_sdk.identifiers import normalize_mrn
from vghks_sdk.models import BinaryAsset

from .analysis_fetch import model, order_identity, validate_case_report, validate_patient
from .analysis_store import digest
from .eye_archive import LEGACY_SCHEMA, SCHEMA, V3_SCHEMA, clinical
from .eye_oct import is_oct
from .eye_patient import ASSET_GROUPS, INPATIENT_SCANS, ORDER_OPTIONS, order_parts, pick
from .ophthalmic_orders import SCOPE_KEY, is_eye_visit
from .order_display import ORDER_TYPES, order_category
from .order_indexes import OrderIndexes
from .report_cache import order_revision, result_complete
from .retina_download.archive import filtered
from .retina_download.orders import automatic, default_selected
from .retina_download.special import _category
from .review import case_key
from .sdk_orders import validated_report_fields
from .settings import today


def _case(raw, mrn, *, legacy=False):
    # The original v1 stored the lookup MRN only at the patient level.
    row = pick(raw, "mrn", "case_no", "case_type", "visit_date", "section_code",
               "section_name", "doctor_name", "index", "lookup_mrn")
    if legacy:
        row.setdefault("lookup_mrn", mrn)
    case = model(VisitCase, row)
    if (row.get("lookup_mrn") != mrn or normalize_mrn(case.mrn) != case.mrn or not case.case_no
            or not isinstance(case.doctor_name, str) or case.index is not None and type(case.index) is not int
            or not all(isinstance(row[key], str) for key in ("case_no", "case_type", "section_code", "section_name"))):
        raise ValueError("離線就診識別不符。")
    return row, case


def _observed(value):
    if value:
        datetime.fromisoformat(value)
    return value


def _order(row):
    order = pick(row, "mrn", "case_type", "case_no", "name", "order_date", "execution_date", "status", "requester")
    if (not all(isinstance(value, str) for value in order.values()) or not isinstance(row["sequence_no"], str)
            or not order.get("name", "").strip() or type(row["ophthalmic"]) is not bool):
        raise ValueError("離線醫囑格式不正確。")
    if "direct_digest" in row:
        if (order["case_no"] or row["sequence_no"] or not isinstance(row["direct_digest"], str)
                or not re.fullmatch("[0-9a-f]{64}", row["direct_digest"])):
            raise ValueError("離線醫囑的直接附件識別不符。")
        order["offline_direct_digest"] = row["direct_digest"]
    # Recompute the original identity, without reconstructing any navigation link.
    # An explicit empty sequence on a detail reference and a missing
    # reference both serialize as "". The original order ID disambiguates.
    if row["sequence_no"] or order_identity(order) != row["id"]:
        order["offline_sequence_no"] = row["sequence_no"]
    if order_identity(order) != row["id"]:
        raise ValueError("離線醫囑的病人、就診或項次不符。")
    return order


class _Restore:
    def __init__(self, work, patient, read_asset, options):
        self.work, self.store = work, work.analysis.store
        self.read_asset, self.options = read_asset, options
        self.mrn = normalize_mrn(patient["mrn"])
        if self.mrn != patient["mrn"] or patient["status"] not in {"ready", "partial"}:
            raise ValueError("無法匯入此病人的資料。")
        # Never trust an arbitrary SDK reference or path from an uploaded ZIP.
        self.patient = clinical(filtered(patient, export=True))
        for field in ASSET_GROUPS:
            for row, raw in zip(self.patient.get(field, []), patient.get(field, []), strict=True):
                row["attachments"] = raw["attachments"]
        for field in ("profile", "numeric_history", "surgeries", "approvals"):
            if not options[field] and self.patient.get(field):
                raise ValueError("資料不在這次勾選的範圍。")
        self.issues = self.patient["issues"]
        self.gaps = {(i["part"], i.get("position")) for i in self.issues}
        self.legacy = patient.get("schema", LEGACY_SCHEMA) == LEGACY_SCHEMA and not (
            any("lookup_mrn" in row for row in self.patient["visits"])
            or any("case" in row for row in self.patient["orders"]))
        self.profile = {}
        self.visits, self.notes, self.files, self.contexts = {}, {}, {}, {}
        self.retina = {"mrn": self.mrn, "visits": [], "orders": [], "files": []}

    def save(self, key, kind, payload, observed=None, *, complete=True, **assessment):
        self.store.save_step(self.mrn, key, kind, payload, self.work.username, observed_at=_observed(observed),
                             assessment={"complete": complete, **assessment})

    def missing(self, *parts, position=None):
        if position is None:
            return any(part in parts for part, _ in self.gaps)
        return any((part, position) in self.gaps or (part, None) in self.gaps for part in parts)

    def demographics(self):
        value = self.patient.get("profile")
        if not value:
            return
        profile = pick(value, "mrn", "name", "birthday", "birthday_raw", "sex", "age", "basic_info_at")
        if self.options.get("contacts"):
            profile.update(pick(value, "national_id", "mobile_phone", "home_phone", "phone", "contact"))
        profile.update(id=self.mrn, status="resolved")
        if not self.work.review.valid_profile(profile, self.mrn):
            raise ValueError("離線基本資料與病人不符。")
        self.profile = self.work.review.db.save("profile", profile)

    def numeric(self, data, case=None):
        value = {"tables": data["tables"]}
        if not isinstance(value["tables"], list) or any(not isinstance(t, dict) for t in value["tables"]):
            raise ValueError("離線數值原表格式不正確。")
        complete = not any(t.get("parsing_issues") for t in value["tables"])
        if case:
            if data["status"] not in {"ready" if value["tables"] else "empty", "partial"}:
                raise ValueError("離線單次數值與狀態不符。")
            selector = self.work.resources._case_selector(case)
            value.update(case=selector, query_selector_sha256=digest(selector))
            validate_case_report(value, self.mrn, case)
            key = "numeric-case:" + digest(case.identity)
            complete = complete and data["status"] in {"ready", "empty"}
        else:
            validate_patient(data, self.mrn)
            value["mrn"] = self.mrn
            key = "numeric-history"
            complete = complete and not self.missing("numeric_history")
        self.save(key, "numeric", value, data.get("saved_at"), complete=complete)
        return {"tables": value["tables"]}

    def visit(self, row):
        raw, case = _case(row, self.mrn, legacy=self.legacy)
        eye = case.case_type == "O" and is_eye_visit(raw)
        if case.case_type == "O":
            allowed = (any(self.options[k] for k in ("soap", "numeric", "scans")) if eye
                       else self.options["non_eye_numeric"])
        else:
            allowed = case.case_type == "A" and self.options["inpatient_visits"]
        if not allowed or not case.visit_date or case.visit_date > today() or case.identity in self.visits:
            raise ValueError("離線就診重複或不在範圍內。")
        self.visits[case.identity] = raw
        for source in {self.mrn, case.mrn}:
            context = source, case.case_type, case.case_no
            if self.contexts.setdefault(context, raw) != raw:
                self.contexts[context] = None
        view = {"visit": raw}
        if eye:
            self.retina["visits"].append(view)
        if row.get("numeric") is not None:
            if case.case_type != "O" or not self.options["numeric" if eye else "non_eye_numeric"]:
                raise ValueError("單次數值不在打包範圍。")
            view["numeric"] = self.numeric(row["numeric"], case)
        if not eye or not self.options["soap"]:
            if any(key in row for key in ("soap", "soap_structure", "soap_status", "soap_saved_at")):
                raise ValueError("SOAP 不在打包範圍。")
            return
        key = case_key(case)
        if row["soap_status"] in {"empty", "missing"} and not row.get("soap"):
            if row["soap_status"] == "empty":
                self.save("cataract-soap-empty:" + key, "cataract_soap",
                          {"status": "empty", "record_id": key}, row["soap_saved_at"])
            return
        if row["soap_status"] not in {"ready", "partial"} or not isinstance(row["soap"], str):
            raise ValueError("離線門診病歷內容與狀態不符。")
        note = pick(row, "soap", "soap_structure")
        validate_patient(note, case.mrn)
        record = {k: self.profile.get(k, "") for k in ("name", "birthday", "birthday_raw", "sex", "age")}
        record.update(id=key, mrn=self.mrn, source_mrn=case.mrn, date=case.visit_date.isoformat(),
                      case_no=case.case_no, case_index=case.index, doctor=case.doctor_name,
                      doctor_card=case.doctor_card, section_code=case.section_code, section=case.section_name,
                      **self.work.resources.soap_selector_fields(case), **note)
        if (not self.work.resources.cached_soap_record(record, self.mrn, case, allow_stale=True, allow_partial=True)
                or self.store.library.get_record(key, include_versions=False)):
            raise ValueError("離線門診病歷無法核對或已有相同就診。")
        self.store.library.save_record(record, self.work.username, "eye-import", _observed(row["soap_saved_at"]))
        self.notes[key] = record["date"]
        view["soap"] = note

    def attachments(self, row, owner, *, retina, allowed, surgery=False):
        assets, files = [], []
        for source in row["attachments"]:
            if not allowed:
                raise ValueError("離線附件不在打包範圍內。")
            sha, mime = source["sha256"], source["mime"]
            if surgery and mime != "application/pdf":
                raise ValueError("手術紀錄附件必須是 PDF。")
            method = "download_pdf" if mime == "application/pdf" else "download_pacs_image"
            key = method + ":" + digest(["eye-import", self.mrn, owner, sha])
            binary = BinaryAsset(self.read_asset(source), mime)
            asset = self.store.save_asset(self.mrn, key, binary, self.work.username)
            if (asset["digest"], asset["mime"], asset["size"]) != (sha, mime, source["size"]):
                raise ValueError("離線附件內容與格式不符。")
            assets.append({**asset, "step_key": key})
            # IVI's file selector is always a generated digest, never a ZIP path.
            if retina:
                file = self.files.setdefault(sha, {"sha256": sha, "path": sha, "media_type": mime})
                files.append({**file, "status": "ready"})
        return assets, files

    def surgeries(self):
        if not self.patient.get("surgery_checked_at") and not self.patient["surgeries"]:
            return
        rows, views = [], []
        for i, row in enumerate(self.patient["surgeries"], 1):
            validate_patient(row, self.mrn)
            category = _category(row["procedure"], *row["titles"]) or "other"
            if row["category"] != category or category == "other" and not self.options["all_surgeries"]:
                raise ValueError("離線手術分類或範圍不符。")
            assets, files = self.attachments(row, ["surgery", i], surgery=True, retina=category != "other",
                                             allowed=self.options["surgery_files"])
            item = pick(row, "procedure", "titles", "surgery_date", "category", "surgery_record_available")
            issues = ["SURGERY_NOTE_UNAVAILABLE"] if self.missing("surgery_files", position=i) else []
            rows.append({**item, "refs": [], "assets": assets, "issues": issues})
            if category != "other":
                views.append({**item, "attachments": files})
        complete = not self.missing("surgery", "surgery_files")
        index = {"mrn": self.mrn, "source_count": len(rows) if self.options["all_surgeries"] else None,
                 "issues": [] if complete else ["SURGERY_PARTIAL"]}
        observed = self.patient.get("surgery_checked_at")
        eye = [r for r in rows if r["category"] != "other"]
        self.save("surgery-index", "surgery_index", {**index, "records": eye}, observed, complete=complete)
        if len(eye) != len(rows):
            self.save("surgery-index:all", "surgery_index", {**index, "records": rows}, observed, complete=complete)
        self.retina["surgery"] = {"records": views, "status": "complete" if complete else "partial"}

    def order_case(self, row, order, allowed):
        source = order["mrn"]
        context = source, order["case_type"], order["case_no"]
        if "history_only" in row:
            if (row["history_only"] is not True or not row["ophthalmic"] or source != self.mrn
                    or "case" in row or not order["case_no"]):
                raise ValueError("離線歷年醫囑與病人或就診識別不符。")
        elif "case" in row:
            raw, case = _case(row["case"], self.mrn)
            if (source not in {case.mrn, self.mrn} or (case.case_type, case.case_no) != context[1:]
                    or self.contexts.setdefault(context, raw) != raw):
                raise ValueError("離線醫囑與門診識別不符。")
            # A legacy MRN requires proof of each exact encounter, even if a
            # different visit has already established the same patient alias.
            # These index rows never add notes or measurements.
            if source != self.mrn or case.case_type == "O" and is_eye_visit(raw):
                self.visits[case.identity] = raw
                allowed.add(source)
        elif order["case_no"] and not self.legacy:
            raise ValueError("離線醫囑缺少就診識別。")
        if source not in allowed:
            raise ValueError("離線醫囑不在病人已核對的就診範圍。")

    def report(self, row, order, position, include_text, include_files):
        key = row["id"]
        if row["report_status"] not in {"ready", "partial", "missing", "no_links", "no_data", "not_executed", "complete"}:
            raise ValueError("離線醫囑報告狀態不符。")
        report = {"id": key, "order_revision": order_revision([order]), "report_cache_revision": 2,
                  "order": self.work.review.history._public_orders({key: [order]})[0],
                  "issues": [], "status": row["report_status"]}
        for name in ("details", "texts"):
            report[name] = []
            for part in row.get(name, []):
                validate_patient(part, order["mrn"])
                fields = validated_report_fields(part["fields"], order["mrn"], order["case_no"])
                report[name].append({**pick(part, "text", "status", "text_extraction_notes"), "fields": fields})
        # Keep cataract and field studies out of the IVI image queue.
        selected = row["ophthalmic"] and (default_selected(order["name"]) or is_oct(order["name"]))
        assets, files = self.attachments(row, ["order", key], retina=selected, allowed=include_files)
        report["assets"] = assets
        if (self.missing("order_files", "report", position=position)
                or not include_files and report["status"] not in {"no_links", "not_executed"}
                or not include_text
                or report["status"] == "missing" and not row.get("report_saved_at")
                or not result_complete(report, self.store)):
            report.update(status="partial", issues=[{"branch": "report", "code": "OFFLINE_PARTIAL",
                                                     "message": "離線包未包含完整報告或附件。"}])
        self.save("history-order:" + key, "order_report", report, row.get("report_saved_at"),
                  complete=report["status"] != "partial")
        if selected or row["ophthalmic"] and automatic(order["name"]):
            self.retina["orders"].append({
                **order, "id": key, "mrn": self.mrn, "source_mrn": order["mrn"],
                "selection": "selected" if selected else "automatic", "report_status": report["status"],
                "attachments": files, "reports": report["texts"]})

    def indexes(self):
        allowed = {self.mrn, *(v["mrn"] for v in self.visits.values())}
        orders = {}
        for i, row in enumerate(self.patient["orders"], 1):
            order = _order(row)
            category = order_category(order["name"]) or "non_eye"
            if (row["ophthalmic"] != (category != "non_eye")
                    or self.patient.get("schema") in {V3_SCHEMA, SCHEMA} and row.get("order_type") != category):
                raise ValueError("離線醫囑分類與檢查名稱不符。")
            include_text, include_files = order_parts(self.options, category)
            if not include_text and (not include_files or row.get("texts") or row.get("details")):
                raise ValueError("醫囑不在打包範圍。")
            if row["id"] in orders:
                raise ValueError("離線醫囑重複。")
            self.order_case(row, order, allowed)
            orders[row["id"]] = order
            self.report(row, order, i, include_text, include_files)
        rows = list(self.visits.values())
        if not self.patient.get("visits_checked_at") and not rows:
            return
        # The portable chart contains only the selected subset. It cannot prove
        # all-department visit or order coverage, even for a successful job.
        self.save("visits", "visits", rows, self.patient.get("visits_checked_at"), complete=False, scope="eye_export")
        latest = max(self.notes, key=self.notes.get, default=None)
        if latest:
            self.save("cataract-soap", "cataract_soap", {"record_id": latest, "status": "ready"})
        elif self.options["soap"] and not self.missing("soap", "visits"):
            has_eye = any(v["case_type"] == "O" and is_eye_visit(v) for v in rows)
            self.save("cataract-soap", "cataract_soap", {"status": "missing" if has_eye else "no_visit", "record_id": ""})
        if "orders_checked_at" not in self.patient and not orders:
            return
        indexes = OrderIndexes(self.work, self.mrn, [model(VisitCase, v) for v in rows])
        indexes.validate(list(orders.values()), None)
        observed = self.patient.get("orders_checked_at")
        self.save("orders-history:*", "order_index", list(orders.values()), observed, complete=False,
                  query_selector_sha256=indexes.selector, scope="eye_export")
        counts = self.patient["counts"]
        complete = (all(self.options[f"order_{category}_text"] for category in ORDER_TYPES)
                    and not self.missing("visits", "orders", "order_index", "patient")
                    and counts.get("order_queries", 0) >= 2
                    and counts.get("orders") == len(orders)
                    and counts.get("order_queries_done") == counts["order_queries"])
        self.save(SCOPE_KEY, "order_scope", {"scope": "eye_export", "case_keys": [], "history_complete": False,
                  "visit_signature": digest(rows), "complete": complete}, observed, complete=complete)

    def restore(self):
        with self.store.library.batch():
            self.demographics()
            if self.patient.get("numeric_history"):
                self.retina["numeric_history"] = self.numeric(self.patient["numeric_history"])
            for row in self.patient["visits"]:
                self.visit(row)
            self.indexes()
            self.surgeries()
            if self.patient.get("scans") or self.patient.get("scans_checked_at"):
                from . import eye_scans

                if not any(self.options[k] for k in ("scans", *INPATIENT_SCANS)):
                    raise ValueError("掃描病歷不在打包範圍。")
                eye_scans.restore(self.work, self.patient, self.read_asset, options=self.options)
            if "approvals" in self.patient:
                from . import eye_approvals

                if reviews := eye_approvals.restore(self.mrn, self.patient["approvals"]):
                    self.retina["reviews"] = reviews
        partial = (self.issues or self.patient["status"] == "partial" or
                   not all(self.options[k] for k in ("soap", "numeric", "numeric_history", *ORDER_OPTIONS,
                                                     "surgeries", "surgery_files")))
        self.retina.update(files=list(self.files.values()), issues=self.issues,
                           status="partial" if partial else "collected")
        library = self.work.retina.library
        with library.db(write=True) as db:
            library._put(db, self.retina, lambda sha: self.store.asset(sha)[0].read_bytes(), merge=False)
        return list(self.notes)


def restore_patient(work, patient, read_asset, *, options):
    """Materialize one validated ZIP member and return its review record IDs."""
    if not getattr(work, "eye_offline", False):
        raise ValueError("只可在新的離線工作區還原眼科資料。")
    return _Restore(work, patient, read_asset, options).restore()
