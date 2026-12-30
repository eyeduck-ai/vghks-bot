"""Cached, account-scoped history browsing for a SOAP review patient."""
from __future__ import annotations

import copy
import os
import re
import tempfile
import uuid
from collections import deque
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from shutil import copyfileobj
from zipfile import ZIP_STORED, ZipFile

from vghks_sdk import AuthenticationError, SoapRecord, VisitCase
from vghks_sdk.core.errors import SDKError, error_info
from vghks_sdk.models import (
    OrderDetailRef,
    OrderReportRef,
    PacsImageRef,
    PacsStudyRef,
    PdfAttachmentRef,
)

from .analysis_fetch import (
    clean,
    model,
    order_identity,
    unique_refs,
    validate_case_orders,
    validate_patient,
    visit_detail_params,
)
from .analysis_numeric import eye_numeric_history_days
from .analysis_store import digest
from .clinical_resources import ClinicalResources
from .connection_state import should_pause
from .downloads import filename
from .encoding import report_attachment_downloads
from .ophthalmic_orders import is_eye_visit, latest_eye_outpatient
from .order_display import display_group
from .order_indexes import OrderIndexes
from .progress import progress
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
from .sdk_orders import order_index_complete
from .settings import today
from .soap_data import display_chronic_prescriptions
from .soap_data import snapshot as soap_snapshot
from .storage import StorageError

RESOURCES = {"numeric", "orders", "visits", "case_numeric", "case_orders", "order_report", "visit_soap",
             "scans", "case_scans", "scan_asset"}
CASE_RESOURCES = {"case_numeric", "case_orders", "visit_soap", "case_scans"}
ORDER_LIST_RESOURCES = ("orders", "case_orders")
NAMES = {"numeric": "歷年數值類報告", "orders": "歷年醫囑清單", "visits": "歷次就診紀錄",
         "case_numeric": "該次數值類報告", "case_orders": "該次醫囑清單",
         "order_report": "醫囑報告內容", "visit_soap": "歷史 SOAP",
         "scans": "歷年掃描病歷", "case_scans": "該次掃描病歷", "scan_asset": "掃描病歷 PDF"}
ARCHIVE_LIMIT = 100
ARCHIVE_FILE_LIMIT = 500
ARCHIVE_SIZE_LIMIT = 512 * 1024 * 1024
ARCHIVE_MIMES = {"application/pdf", "image/jpeg", "image/png", "image/gif"}


def _selection_ids(ids, limit):
    if (not isinstance(ids, list) or not 1 <= len(ids) <= limit
            or any(not isinstance(item, str) or not re.fullmatch(r"[a-f0-9]{64}", item) for item in ids)):
        raise ValueError(f"請勾選 1 至 {limit} 個清單項目。")
    return list(dict.fromkeys(ids))


def _select_list_items(ids, items):
    if set(ids) - items.keys():
        raise ValueError("部分勾選項目已不在目前清單，請重新勾選。")
    return [items[key] for key in ids]


class ReviewHistory:
    def __init__(self, review):
        self.review = review
        self.app = review.app
        self.store = self.app.analysis.store

    def scope(self, values):
        mrn = values.get("mrn")
        if not isinstance(mrn, str):
            raise ValueError("病歷號不正確。")
        resource = values.get("resource")
        if resource not in RESOURCES:
            raise ValueError("歷史資料類型不正確。")
        if bool(values.get("review_task_id")) == bool(values.get("cohort_id")):
            raise ValueError("請指定一個病歷檢閱或分析清單。")
        if values.get("review_task_id"):
            task = self.review.db.get("task", values["review_task_id"])
            if task.get("kind") != "review" or mrn not in {member["mrn"] for member in task["members"]}:
                raise ValueError("病人不在本次檢閱清單。")
        else:
            if resource not in {"scans", "case_scans", "scan_asset", "order_report"}:
                raise ValueError("分析清單僅能開啟掃描病歷或醫囑報告。")
            member = self.app.analysis.member(values)
            if member.get("account_id") != self.app.account_id:
                raise ValueError("此病人未指定給目前抓取帳號。")
            task = None
        reference = values.get("reference", "")
        if not isinstance(reference, str) or len(reference) > 128:
            raise ValueError("歷史資料明細代碼不正確。")
        if resource == "case_scans":
            self.app.scans.case(mrn, reference)
        elif resource in CASE_RESOURCES:
            self.case(mrn, reference)
        elif resource == "order_report":
            self.order(mrn, reference, cataract=bool(values.get("cohort_id")))
        elif resource == "scan_asset":
            self.app.scans._verified_ref(mrn, reference, eye_only=bool(values.get("cohort_id")))
        elif reference:
            raise ValueError("此歷史查詢不需要明細代碼。")
        return task, mrn, resource, reference

    def prepare(self, values):
        _, mrn, resource, reference = self.scope(values)
        result = {"mrn": mrn, "resource": resource, "reference": reference, "name": NAMES[resource]}
        result["review_task_id" if values.get("review_task_id") else "cohort_id"] = (
            values.get("review_task_id") or values.get("cohort_id"))
        if resource == "scans":
            result["backfill"] = values.get("backfill") is True
        return result

    @staticmethod
    def _case_key(case):
        from .review import case_key
        return case_key(case)

    @staticmethod
    def _order_key(order):
        return order_identity(order)

    def _visits(self, mrn):
        saved = self.review.db.get("visits", mrn, required=False)
        step = self.store.step(mrn, "visits")
        if saved and (not step or saved["updated_at"] > step["saved_at"]):
            return saved["cases"], saved["updated_at"]
        return (step["payload"], step["saved_at"]) if step else (None, "")

    def case(self, mrn, reference):
        cases, _ = self._visits(mrn)
        for raw in cases or []:
            case = model(VisitCase, raw)
            if case.patient_mrn == mrn and self._case_key(case) == reference:
                if case.case_type != "O" or not case.visit_date or case.visit_date > today():
                    raise ValueError("此就診目前無法查看門診 SOAP 或補查報告。")
                return case
        raise ValueError("就診不在已核對的病人索引。")

    def _order_sources(self, mrn, *, visits=None, categories=("*", "OR"), case_keys=None):
        if visits is None:
            visits, _ = self._visits(mrn)
        indexes = OrderIndexes(self.app, mrn, [model(VisitCase, raw) for raw in visits or []])
        sources, _ = indexes.current(categories=categories, case_keys=case_keys)
        return [order for rows in sources.values() for order in rows]

    def _allowed_mrns(self, mrn, *, visits=None):
        if visits is None:
            visits, _ = self._visits(mrn)
        allowed = {mrn}
        for raw in visits or []:
            case = model(VisitCase, raw)
            if case.patient_mrn == mrn:
                allowed.add(case.mrn)
        return allowed

    def _groups(self, mrn, orders, *, visits=None):
        allowed = self._allowed_mrns(mrn, visits=visits)
        groups = {}
        for order in orders:
            if not isinstance(order, dict) or order.get("mrn") not in allowed:
                raise ValueError("醫囑索引的病歷號不在已核對的病人範圍。")
            validate_patient(order, order["mrn"])
            groups.setdefault(self._order_key(order), []).append(order)
        return groups

    def _order_scope(self, mrn):
        visits, saved = self._visits(mrn)
        step = self.store.step(mrn, "visits")
        if step and step["payload"] == visits:
            saved = step["assessment"].get("same_since") or step["saved_at"]
        return OrderIndexes(self.app, mrn, [model(VisitCase, raw) for raw in visits or []], visits_saved=saved)

    def _index_steps(self, mrn, resource, reference=""):
        if resource == "visits":
            values = [self.store.step(mrn, "visits"), self.review.db.get("visits", mrn, required=False)]
            return [value for value in values if value] or [None]
        if resource == "numeric":
            return [self.store.step(mrn, "numeric-history")]
        if resource == "case_numeric":
            from .review import case_key

            case = self.case(mrn, reference)
            values = [self.store.step(mrn, "numeric-case:" + digest(case.identity)),
                      self.review.db.get("numeric", case_key(case), required=False)]
            return [value for value in values if value] or [None]
        if resource in ORDER_LIST_RESOURCES:
            return self._order_scope(mrn).required_steps(self.case(mrn, reference) if resource == "case_orders" else None)
        return []

    @staticmethod
    def _public_orders(groups):
        rows = []
        for key, variants in groups.items():
            order = max(variants, key=lambda item: sum(bool(item.get(name)) for name in
                         ("detail_ref", "report_ref", "pacs_ref", "pdf_refs")))
            rows.append({"id": key, "name": order.get("name", ""), "date": order.get("execution_date") or order.get("order_date") or "",
                         "execution_date": order.get("execution_date", ""), "order_date": order.get("order_date", ""),
                         "case_no": order.get("case_no", ""), "case_type": order.get("case_type", ""),
                         "status": order.get("status", ""), "requester": order.get("requester", ""),
                         **display_group(order.get("name", ""))})
        rows.sort(key=lambda row: (row["date"], row["name"], row["id"]), reverse=True)
        return sorted(rows, key=lambda row: not row["ophthalmic"])

    def order(self, mrn, reference, *, cataract=False):
        if cataract:
            sources, visits = self.app.analysis.cataract_sources(mrn)
            groups = self._groups(mrn, sources, visits=visits)
        else:
            groups = self._groups(mrn, self._order_sources(mrn))
        if reference not in groups:
            raise ValueError("醫囑不在已核對的病人索引。")
        return groups[reference]

    def _order_list(self, mrn, resource, reference, *, steps=None):
        if steps is None:
            steps = self._index_steps(mrn, resource, reference)
        case = self.case(mrn, reference) if resource == "case_orders" else None
        sources, latest = self._order_scope(mrn).current(single=case)
        if not any(steps) and not sources:
            return None, ""
        groups = self._groups(mrn, (order for rows in sources.values() for order in rows))
        return groups, max([latest, *(step["saved_at"] for step in steps if step)])

    def saved_eye_numeric_cases(self, mrn, steps):
        visits, _ = self._visits(mrn)
        cases, last_day = {}, today()
        for raw in visits or []:
            if not is_eye_visit(raw):
                continue
            case = model(VisitCase, raw)
            if case.patient_mrn == mrn and case.case_type == "O" and case.visit_date and case.visit_date <= last_day:
                cases.setdefault(self._case_key(case), case)
        documents = {item["id"]: item for item in self.review.db.documents("numeric", keys=cases)} if cases else {}
        for key, case in cases.items():
            source = "numeric-case:" + digest(case.identity)
            acquired = ClinicalResources.select_cached_numeric(mrn, case, steps.get(source), documents.get(key),
                                                               allow_stale=True, allow_partial=True)
            if acquired:
                yield source, key, case, acquired

    def _numeric_history(self, mrn):
        steps = {step["key"]: step for step in self.store.steps(mrn, "numeric")}
        history = steps.get("numeric-history")
        saved_at = history["saved_at"] if history else ""
        supplements = []
        for _, key, case, acquired in self.saved_eye_numeric_cases(mrn, steps):
            if any(table.get("rows") for table in acquired.value.get("tables", [])):
                supplements.append({"id": key, "date": case.visit_date.isoformat(),
                                    "section": case.section_name or case.section_code,
                                    "tables": acquired.value["tables"]})
                saved_at = max(saved_at, acquired.saved_at)
        if not history and not supplements:
            return None, ""
        payload = history["payload"] if history else {"mrn": mrn, "tables": []}
        return {**payload, "case_reports": sorted(supplements, key=lambda row: (row["date"], row["id"]),
                                                  reverse=True)}, saved_at

    def _numeric_visits(self, mrn):
        # A complete cached index can also establish that there is no eye visit.
        if not all(order_index_complete(step) for step in self._index_steps(mrn, "visits")):
            return None
        return self._visits(mrn)[0]

    def _numeric_complete(self, mrn, step):
        if not ClinicalResources.usable_numeric_history(mrn, step):
            return False
        if eye_numeric_history_days(step["payload"]):
            return True
        visits = self._numeric_visits(mrn)
        if visits is None:
            return False
        latest = latest_eye_outpatient(visits, mrn)
        return latest is None or ClinicalResources.cached_numeric(self.app, mrn, latest) is not None

    def order_selection(self, values, *, limit):
        if values.get("resource") not in ORDER_LIST_RESOURCES:
            raise ValueError("請從醫囑清單勾選。")
        ids = _selection_ids(values.get("order_keys"), limit)
        with self.app.store.library.read_snapshot():
            _, mrn, resource, reference = self.scope(values)
            groups, _ = self._order_list(mrn, resource, reference)
            orders = _select_list_items(ids, groups or {})
            if resource == "case_orders":
                case = self.case(mrn, reference)
                for variants in orders:
                    validate_case_orders(variants, case)
        return mrn, orders

    def _offline_visit_links(self, mrn):
        """List available actions without reading each note or each numeric report."""
        with self.store.library.connect() as db:
            notes = {row[0] for row in db.execute(
                "SELECT id FROM records WHERE mrn=? AND id NOT IN (SELECT record_id FROM pending_deletions)", (mrn,))}
            numeric = {row[0] for row in db.execute(
                "SELECT key FROM analysis_steps WHERE mrn=? AND key LIKE 'numeric-case:%'", (mrn,))}
        indexes = self.store.steps_for(mrn, ["orders-history:*", "scans-history"])
        orders = {(o["mrn"], o["case_no"]) for o in indexes.get("orders-history:*", {}).get("payload", [])
                  if o["case_type"] == "O"}
        scans = {key for r in indexes.get("scans-history", {}).get("payload", {}).get("records", [])
                 for key in r["cases"]}
        return notes, numeric, orders, scans

    def _stored(self, mrn, resource, reference, *, cataract=False, index_steps=None):
        if resource == "scans":
            step = self.store.step(mrn, "scans-history")
            return self.app.scans.history_data(mrn, eye_only=cataract), step["saved_at"] if step else ""
        if resource == "case_scans":
            value = self.app.scans.case_data(mrn, reference)
            return value, ""
        if resource == "scan_asset":
            return self.app.scans.asset_data(mrn, reference, eye_only=cataract), ""
        if resource == "numeric":
            return self._numeric_history(mrn)
        if resource in ORDER_LIST_RESOURCES:
            groups, saved = self._order_list(mrn, resource, reference, steps=index_steps)
            return (self._public_orders(groups), saved) if groups is not None else (None, "")
        if resource == "visits":
            cases, saved = self._visits(mrn)
            if cases is None:
                return None, ""
            rows = []
            offline = getattr(self.app, "eye_offline", False)
            if offline:
                notes, numeric, orders, scans = self._offline_visit_links(mrn)
            for raw in cases:
                case = model(VisitCase, raw)
                if case.patient_mrn != mrn:
                    continue
                key = self._case_key(case)
                outpatient = case.case_type == "O" and bool(case.visit_date and case.visit_date <= today())
                rows.append({"id": key, "date": case.visit_date.isoformat() if case.visit_date else "",
                             "section": case.section_name or case.section_code, "case_type": case.case_type,
                             "case_no": case.case_no, "doctor": case.doctor_name,
                             "soap_available": outpatient and (not offline or key in notes)})
                if offline:
                    rows[-1].update(numeric_available=outpatient and "numeric-case:" + digest(case.identity) in numeric,
                                    orders_available=outpatient and (case.mrn, case.case_no) in orders,
                                    scans_available=outpatient and key in scans)
            return sorted(rows, key=lambda row: (row["date"], row["id"]), reverse=True), saved
        if resource == "case_numeric":
            case = self.case(mrn, reference)
            if getattr(self.app, "resources", None):
                from .clinical_resources import ClinicalResources

                value = ClinicalResources.cached_numeric(self.app, mrn, case, allow_stale=True, allow_partial=True)
                return (value.value, value.saved_at) if value else (None, "")
            step = self.store.step(mrn, "numeric-case:" + digest(case.identity))
            if not step:
                return None, ""
            return step["payload"], step["saved_at"]
        if resource == "order_report":
            saved = self.store.steps_for(mrn, ["history-order:" + reference, "collected-order:" + reference])
            if not saved:
                return None, ""
            variants = self.order(mrn, reference, cataract=cataract)
            return self._saved_report(saved, reference, variants)
        record = self.app.store.library.get_record(reference)
        return (record, record["updated_at"]) if record and record["mrn"] == mrn else (None, "")

    def _saved_report(self, saved, reference, variants, *, revision=None):
        step, old = current_reports(saved, reference, variants, revision=revision)

        def complete(saved):
            return bool(saved and result_complete(saved["payload"], self.store))

        if step and (step["payload"].get("data_revision") or complete(step) or not complete(old)):
            return step["payload"], step["saved_at"]
        if old:
            value = old["payload"]
            return {"id": reference, "order": self._public_orders({reference: variants})[0],
                    "details": [], "texts": [{"text": row.get("text", ""), "fields": row.get("fields", {}),
                                              "status": row.get("status", ""), "text_extraction_notes": row.get("text_extraction_notes", [])}
                                             for row in value.get("texts", [])],
                    "assets": [{key: asset[key] for key in ("digest", "mime", "size") if key in asset}
                               for asset in value.get("assets", [])],
                    "issues": ([] if complete(old) else [{"branch": "report", "code": "BOT_REPORT_INCOMPLETE", "message": "已存報告未完整，仍需補查。"}]),
                    "status": value.get("status", "ready"),
                    "report_cache_revision": value.get("report_cache_revision", 0)}, old["saved_at"]
        return None, ""

    def read(self, values):
        with self.app.store.library.read_snapshot():
            return self._read(values)

    def _read(self, values):
        _, mrn, resource, reference = self.scope(values)
        index_steps = self._index_steps(mrn, resource, reference)
        data, updated = self._stored(mrn, resource, reference, cataract=bool(values.get("cohort_id")),
                                     index_steps=index_steps)
        if resource == "visit_soap" and data is not None:
            display_chronic_prescriptions(data)
        issues = [issue for step in index_steps if step for issue in step.get("assessment", {}).get("issues", [])]
        complete = (self._numeric_complete(mrn, index_steps[0]) if resource == "numeric" else
                    all(order_index_complete(step) for step in index_steps) if index_steps else
                    data["history_loaded"] if resource == "scans" else
                    bool(data is not None and result_complete(data, self.store)) if resource == "order_report" else
                    data is not None)
        # Keep a previous result visible offline, but only suppress an online
        # lookup if the shared encounter checks also pass.
        if data is not None and resource in {"case_numeric", "visit_soap"} and getattr(self.app, "resources", None):
            case = self.case(mrn, reference)
            complete = (ClinicalResources.cached_numeric(self.app, mrn, case) is not None
                        if resource == "case_numeric" else ClinicalResources.cached_soap_record(data, mrn, case))
        return {"data": data, "updated_at": updated, "resource": resource,
                "complete": complete, "issues": issues,
                "coverage": {"numeric_start": (today() - timedelta(days=3650)).isoformat(),
                             "orders_start": (today() - timedelta(days=4000)).isoformat()}}

    def _archive_selection(self, values):
        if values.get("resource") not in ("orders", "case_orders", "scans", "case_scans"):
            raise ValueError("請從醫囑清單或掃描病歷選擇要下載的原檔。")
        ids = _selection_ids(values.get("ids"), ARCHIVE_LIMIT)
        _, mrn, resource, reference = self.scope(values)
        data, _ = self._stored(mrn, resource, reference, cataract=bool(values.get("cohort_id")))
        orders = resource in ORDER_LIST_RESOURCES
        listed = (data or []) if orders else (data or {}).get("records", (data or {}).get("scans", []))
        rows = {}
        for row in listed:
            rows.setdefault(row["id"], row)
        return mrn, resource, _select_list_items(ids, rows)

    def _archive_files(self, mrn, resource, row):
        if resource in ("orders", "case_orders"):
            data, _ = self._stored(mrn, "order_report", row["id"])
            data = data or {}
            incomplete = (data.get("processing")
                          or any(item.get("status") != "ready" for item in data.get("attachment_items", []))
                          or any(issue.get("code") != "BOT_REPORT_TEXT_PARTIAL" for issue in data.get("issues", [])))
            return row.get("name") or "醫囑報告", data.get("assets", []), incomplete
        return row.get("category_label") or "掃描病歷", [row["asset"]] if row.get("asset") else [], False

    @contextmanager
    def archive(self, values):
        """Zip original cached files from the verified list without changing clinical data."""
        with tempfile.TemporaryDirectory(prefix="vghks-originals-") as directory:
            path = Path(directory) / "originals.zip"
            count, total_size, missing = 0, 0, []
            with self.store.library.read_snapshot() as db:
                mrn, resource, rows = self._archive_selection(values)
                with ZipFile(path, "w", ZIP_STORED) as output:
                    for position, row in enumerate(rows, 1):
                        label, assets, incomplete = self._archive_files(mrn, resource, row)
                        label = " ".join(f'{row.get("date") or ""} {label}'.split())
                        before = count
                        # The digest comes only from the verified item and must also
                        # belong to this patient in the current account's storage.
                        for number, asset in enumerate(assets, 1):
                            sha = asset.get("digest")
                            if not db.execute("SELECT 1 FROM analysis_asset_refs WHERE mrn=? AND digest=? LIMIT 1",
                                              (mrn, sha)).fetchone():
                                incomplete = True
                                continue
                            try:
                                source, mime = self.store.asset(sha)
                                if mime not in ARCHIVE_MIMES:
                                    raise ValueError("invalid MIME")
                                handle = source.open("rb")
                            except (OSError, TypeError, ValueError):
                                incomplete = True
                                continue
                            with handle:
                                size = os.fstat(handle.fileno()).st_size
                                if not size or asset.get("size", size) != size:
                                    incomplete = True
                                    continue
                                if count >= ARCHIVE_FILE_LIMIT or total_size + size > ARCHIVE_SIZE_LIMIT:
                                    raise ValueError("原檔超過 500 份或總計 512 MiB，請減少勾選項目後再下載。")
                                name = filename(f"{position:03d}-{number:03d}-{label}", mime)
                                with output.open(name, "w") as destination:
                                    copyfileobj(handle, destination, length=128 * 1024)
                                count += 1
                                total_size += size
                        if incomplete or count == before:
                            detail = "部分附件尚未取得" if count > before else "沒有已取得的 PDF 或圖片原檔"
                            missing.append(f"{position:03d} {label[:120]}：{detail}")
                    if not count:
                        raise ValueError("勾選項目沒有已取得的 PDF 或圖片原檔。")
                    if missing:
                        output.writestr("缺漏清單.txt", ("\n".join(missing) + "\n").encode("utf-8-sig"))
            name = filename(f"{NAMES[resource]}-原檔-{today().isoformat()}", "application/zip")
            yield path, name, count, len(missing)

    def _fetch_numeric_history(self, task, state):
        mrn, force = task["mrn"], task.get("force", False)
        history = self.store.step(mrn, "numeric-history")
        result = {"resource": "numeric", "reference": "", "cached": True, "status": "ready"}
        if not force and self._numeric_complete(mrn, history):
            return result
        if force or not ClinicalResources.usable_numeric_history(mrn, history):
            acquired = self.app.resources.numeric_history(mrn, force=force)
            history = {"payload": acquired.value, "assessment": acquired.assessment}
            result["cached"] = acquired.source != "network"
        if not order_index_complete(history):
            result["status"] = "partial"
        if eye_numeric_history_days(history["payload"]):
            return result
        try:
            if state:
                state.check_cancel()
                self.review.report(state, task, stage="已保存歷年數值 · 核對眼科門診")
            visits = self._numeric_visits(mrn)
            if force or visits is None:
                acquired = self.app.resources.visits(mrn)
                visits = acquired.value
                result["cached"] = result["cached"] and acquired.source != "network"
                if acquired.assessment.get("complete") is False:
                    return {**result, "status": "partial", "issues": acquired.assessment.get("issues", [])}
            latest = latest_eye_outpatient(visits, mrn)
            if latest is None:
                return result
            if not force and ClinicalResources.cached_numeric(self.app, mrn, latest):
                return result
            if state:
                state.check_cancel()
                self.review.report(state, task, stage="補查最新眼科門診數值")
            acquired = self.app.resources.case_numeric(mrn, latest, force=force)
            result["cached"] = result["cached"] and acquired.source != "network"
            if acquired.assessment.get("complete") is False:
                return {**result, "status": "partial", "issues": acquired.assessment.get("issues", [])}
        except (Cancelled, StorageError):
            raise
        except Exception as exc:
            if should_pause(exc):
                raise
            return {**result, "status": "partial", "issues": [clean(error_info(exc))]}
        return result

    def execute(self, task, state=None):
        mrn, resource, reference = task["mrn"], task["resource"], task.get("reference", "")
        if resource == "numeric":
            return self._fetch_numeric_history(task, state)
        if resource == "scans":
            if task.get("backfill"):
                from .review import case_key
                def progress(reference, status):
                    self.review.db.item(task["id"], reference, {"status": status, "reference": reference})
                    if state:
                        self.review.report(state, task, stage="核對眼科就診掃描病歷")
                result = self.app.scans.backfill(mrn, check_cancel=state.check_cancel if state else lambda: None,
                                                  progress=progress)
                try:
                    checked = [case_key(c) for c in self.app.scans._eye_cases(mrn)]
                except (ValueError, TypeError, KeyError):
                    checked = []
                return {**result, "resource": resource, "reference": reference,
                        "checked": checked}
            result = self.app.scans.index(mrn, force=task.get("force", False))
            return {**result, "resource": resource, "reference": reference}
        if resource == "case_scans":
            return {**self.app.scans.fetch_case(mrn, reference), "resource": resource, "reference": reference}
        if resource == "scan_asset":
            return {**self.app.scans.download(mrn, reference), "resource": resource, "reference": reference}
        if not task.get("force") and resource not in {"case_numeric", "visit_soap", *ORDER_LIST_RESOURCES}:
            data, _ = self._stored(mrn, resource, reference, cataract=bool(task.get("cohort_id")))
            steps = self._index_steps(mrn, resource, reference)
            complete = not steps or all(order_index_complete(step) for step in steps)
            if resource == "order_report":
                complete = data is not None and result_complete(data, self.store)
            if data is not None and complete:
                return {"status": "ready", "cached": True, "resource": resource, "reference": reference}
        if resource == "visits":
            cases, _ = self.review.cases(mrn, force=True)
            self.store.save_step(mrn, "visits", "visits", clean(cases), self.app.username)
        elif resource == "orders":
            if self._visits(mrn)[0] is None:
                self.review.cases(mrn)
            indexes = self._order_scope(mrn)
            failures = []
            cached = True
            queries = list(indexes.history_queries())
            steps = [None] * len(queries) if task.get("force") else indexes.required_steps(queries=queries)
            pending = deque((query, False) for query, step in zip(queries, steps, strict=True)
                            if not order_index_complete(step))
            while pending:
                if state:
                    state.check_cancel()
                (category, case), repair = pending.popleft()
                try:
                    acquired = indexes.acquire(category=category, case=case, force=task.get("force", False),
                                               retain_on_error=True)
                except SDKError as exc:
                    if not retryable(exc):
                        raise
                    cached = False
                    if not repair:
                        pending.append(((category, case), True))
                    else:
                        failures.append(clean(error_info(exc)))
                    continue
                failures.extend(acquired.assessment.get("issues", []))
                if repair and not acquired.assessment.get("issues") and self.store.library.performance:
                    self.store.library.performance.count("repairs", tool="review")
                if acquired.source != "network":
                    continue
                cached = False
                if state:
                    stage = "已補查更早門診醫囑" if case else "已保存歷年醫囑 · " + ("全部類別" if category == "*" else "OR")
                    self.review.report(state, task, stage=stage)
            return {"status": "partial" if failures else "ready", "cached": cached,
                    "resource": resource, "reference": reference, "issues": failures}
        elif resource in CASE_RESOURCES:
            case = self.case(mrn, reference)
            resources = getattr(self.app, "resources", None)
            if resource == "case_orders":
                acquired = self._order_scope(mrn).acquire(case=case, force=task.get("force", False))
                issues = acquired.assessment.get("issues", [])
                return {"status": "partial" if issues else "ready", "cached": acquired.source != "network",
                        "resource": resource, "reference": reference, "issues": issues}
            if resources and resource == "case_numeric":
                acquired = resources.case_numeric(mrn, case, force=task.get("force", False))
                return {"status": "ready", "cached": acquired.source != "network",
                        "resource": resource, "reference": reference}
            if resources and resource == "visit_soap":
                if self.review.db.deleted_since(reference, "") and not task.get("force"):
                    raise ValueError("這份病歷已刪除；如需重新取得，請明確按更新資料。")
                member = next(m for m in self.review.db.get("task", task["review_task_id"])["members"] if m["mrn"] == mrn)
                acquired = resources.soap(mrn, case, member, force=task.get("force", False))
                return {"status": "missing" if acquired.value["empty"] else "ready", "cached": acquired.source != "network",
                        "resource": resource, "reference": reference}
            with self.app.sdk_factory(self.app.settings) as sdk:
                if resource == "case_numeric":
                    report = sdk.records.get_numeric_report(case)
                    if report.case.identity != case.identity or report.case.patient_mrn != mrn:
                        raise ValueError("單次數值報告就診不符。")
                    self.store.save_step(mrn, "numeric-case:" + digest(case.identity), "numeric", clean(report), self.app.username)
                else:
                    if self.review.db.deleted_since(reference, "") and not task.get("force"):
                        raise ValueError("這份病歷已刪除；如需重新取得，請明確按更新資料。")
                    soap = sdk.records.get_soap(case)
                    if not isinstance(soap, SoapRecord) or soap.case.identity != case.identity or soap.case.patient_mrn != mrn:
                        raise ValueError("歷史 SOAP 就診不符。")
                    if not soap.full_text.strip():
                        return {"status": "missing", "resource": resource, "reference": reference}
                    member = next(m for m in self.review.db.get("task", task["review_task_id"])["members"] if m["mrn"] == mrn)
                    record = {"id": reference, "mrn": mrn, "name": member.get("name", ""),
                              "sex": member.get("sex", ""), "age": member.get("age", ""),
                              "date": case.visit_date.isoformat(), "section": case.section_name,
                              "section_code": case.section_code, "case_no": case.case_no,
                              "source_mrn": case.mrn, "case_index": case.index,
                              "doctor": case.doctor_name, "doctor_card": case.doctor_card, **soap_snapshot(soap)}
                    if case.case_type != "O":
                        record["case_type"] = case.case_type
                    if params := visit_detail_params(case.detail_params):
                        record["detail_params"] = params
                    self.app.store.library.save_record(record, self.app.username, task["id"])
        else:
            result = self._collect_order_report(task, state)
            return {"status": result["status"], "cached": False, "resource": resource, "reference": reference}
        return {"status": "ready", "cached": False, "resource": resource, "reference": reference}

    def _publish_order_report(self, task, value, state=None, *, start=False, resolved_branches=None):
        """Publish only durable files, merging late checkpoints under one transaction."""
        mrn, key = task["mrn"], "history-order:" + task["reference"]
        with self.app.store.library.batch():
            saved = self.store.step(mrn, key)
            previous = saved["payload"] if saved else {}
            if start and previous.get("order_revision") and previous["order_revision"] != value.get("order_revision"):
                # Stale text and images should not reappear in a checkpoint
                # of an order whose status or references have changed.
                previous = {"data_revision": previous.get("data_revision", 0)}
            owns = start or previous.get("processing_run") in {None, value["processing_run"]}
            snapshot = copy.deepcopy(value if owns else previous)
            retain = not owns or snapshot.get("processing") or snapshot.get("status") == "partial"
            incoming = {item["ref_key"]: copy.deepcopy(item) for item in value.get("attachment_items", [])}
            old_items = {item["ref_key"]: copy.deepcopy(item) for item in previous.get("attachment_items", [])}
            items = incoming if owns else old_items
            assets = {asset.get("ref_key") or "legacy:" + asset["digest"]: copy.deepcopy(asset)
                      for asset in (previous.get("assets", []) if retain else [])}
            for asset in value.get("assets", []):
                identity = asset.get("ref_key") or "legacy:" + asset["digest"]
                if not owns and (not previous.get("processing") or identity not in old_items):
                    # The current attempt alone owns its manifest. An older
                    # collector cannot restore files retired by a newer result.
                    continue
                if owns or identity not in assets:
                    assets[identity] = copy.deepcopy(asset)
            if retain:
                for identity, asset in list(assets.items()):
                    if start:
                        try:
                            self.store.asset(asset["digest"])
                        except (KeyError, ValueError):
                            assets.pop(identity)
                            continue
                    if identity not in items:
                        items[identity] = {"id": identity, "ref_key": identity,
                            "ordinal": asset.get("ordinal") or len(items) + 1,
                            "kind": "pdf" if asset.get("mime") == "application/pdf" else "image",
                            "status": "ready", "retained": True, **asset}
                    else:
                        for field in ("digest", "mime", "size"):
                            if field not in items[identity] and field in asset:
                                items[identity][field] = asset[field]
                        if items[identity].get("status") != "ready":
                            items[identity]["retained"] = True
                        elif owns:
                            items[identity].pop("retained", None)
                if owns and not start:
                    for field in ("details", "texts"):
                        confirmed = (resolved_branches or {}).get(field, set())
                        prior = {item["ref_key"]: item for item in previous.get(field, [])
                                 if item.get("ref_key") and item["ref_key"] not in confirmed}
                        incoming = {item["ref_key"]: item for item in snapshot.get(field, []) if item.get("ref_key")}
                        # An incomplete reply may expose only metadata. Keep the
                        # last readable result for that reference if available.
                        branches = {**incoming, **prior}
                        content = [{key: value for key, value in item.items() if key != "ref_key"}
                                   for item in branches.values()]
                        # Old compositions have no branch provenance. Keep any
                        # unmatched legacy content until a complete refresh.
                        legacy = [item for item in previous.get(field, []) if not item.get("ref_key")
                                  and item not in content]
                        snapshot[field] = copy.deepcopy([*branches.values(), *legacy])
            # A legacy composition has no stable reference IDs. Once a matching
            # file is observed, replace its legacy tile with the reference tile.
            stable_digests = {asset["digest"] for identity, asset in assets.items()
                              if not identity.startswith("legacy:")}
            for identity in list(assets):
                if identity.startswith("legacy:") and assets[identity]["digest"] in stable_digests:
                    assets.pop(identity)
                    items.pop(identity, None)
            snapshot["attachment_items"] = sorted(items.values(), key=lambda item: (item["ordinal"], item["id"]))
            snapshot["assets"] = sorted(assets.values(), key=lambda asset: (asset.get("ordinal", 0), asset.get("ref_key", "")))
            snapshot["data_revision"] = previous.get("data_revision", 0) + 1
            self.store.save_step(mrn, key, "order_report", snapshot, self.app.username,
                                 version=owns and not value.get("processing"))
            value["data_revision"] = snapshot["data_revision"]
            if state:
                task["progress"] = copy.deepcopy(value["progress"])
                self.review.db.update_task(task["id"], {"progress": value["progress"],
                    "message": value["progress"]["stage"]})
        if snapshot["assets"] and (not snapshot.get("processing") or snapshot["assets"] != previous.get("assets")):
            self.app.glaucoma_capture.updated(mrn)
        if state:
            state.update(progress=value["progress"], message=value["progress"]["stage"])

    def _collect_order_report(self, task, state=None):
        mrn, reference = task["mrn"], task["reference"]
        if task.get("cohort_id"):
            sources, visits = self.app.analysis.cataract_sources(mrn)
            variants = self._groups(mrn, sources, visits=visits).get(reference)
            if not variants:
                raise ValueError("醫囑不在已核對的白內障檢查索引。")
        else:
            visits = None
            variants = self.order(mrn, reference)
        if visits is None:
            visits = self._visits(mrn)[0] or []
        allowed = self._allowed_mrns(mrn, visits=visits)
        resources = getattr(self.app, "resources", None)
        proof = resources.prepare_cases(mrn, visits) if resources else None
        return self.collect_report(task, variants, allowed, proof, state=state)

    def collect_report(self, task, variants, allowed, proof, *, state=None, checkpoint=None, attachments=True):
        """Compose one confirmed order, optionally inside a larger background task.

        The caller builds variants and the case proof from the same verified index.
        Text-only reads must never retire a full manifest or certify its binaries.
        """
        mrn, reference = task["mrn"], task["reference"]
        resources = getattr(self.app, "resources", None)
        if not variants or any(order_identity(row) != reference for row in variants):
            raise ValueError("醫囑與目前索引不符。")
        steps = self.store.steps_for(mrn, ["history-order:" + reference, "collected-order:" + reference,
                                           "history-order-text:" + reference])
        revision = order_revision(variants)
        boundary = obsolete_through(steps, variants, revision)
        previous, _ = self._saved_report(steps, reference, variants, revision=revision)
        previous = previous or {}
        old_ordinals = {item["ref_key"]: item["ordinal"] for item in previous.get("attachment_items", [])}
        result = {"id": reference, "order": self._public_orders({reference: variants})[0],
                  "order_revision": revision,
                  "details": [], "texts": [], "assets": [], "attachment_items": [], "issues": [],
                  "status": "partial", "processing": True, "processing_run": uuid.uuid4().hex,
                  "report_cache_revision": 2}
        if boundary:
            result["obsolete_through"] = boundary
        resolved_branches = {"details": set(), "texts": set()}
        details = [order.get("detail_ref") for order in variants]
        reports = [order.get("report_ref") for order in variants]
        pdfs = [ref for order in variants for ref in order.get("pdf_refs") or []]
        studies = [order.get("pacs_ref") for order in variants]
        discovered = False

        def check_cancel():
            if state:
                state.check_cancel()
            if checkpoint:
                checkpoint()

        def discover_attachments():
            known = {item["id"] for item in result["attachment_items"]}
            for method, refs, kind in (("download_pdf", pdfs, "pdf"), ("download_pacs_image", images, "image")):
                for ref in unique_refs(refs):
                    identity = digest([method, ref])
                    if identity in known:
                        continue
                    ordinal = old_ordinals.get(identity) or max([*old_ordinals.values(),
                        *(item["ordinal"] for item in result["attachment_items"]), 0]) + 1
                    result["attachment_items"].append({"id": identity, "ref_key": identity,
                        "ordinal": ordinal, "kind": kind, "status": "pending"})
                    known.add(identity)

        def publish(phase="discovery", *, start=False):
            if not attachments:
                if phase == "completed":
                    self.store.save_step(mrn, "history-order-text:" + reference, "order_report",
                                         result, self.app.username)
                return
            discover_attachments()
            items = result["attachment_items"]
            completed = sum(item["status"] == "ready" for item in items)
            failed = sum(item["status"] == "failed" for item in items)
            total = len(items) if discovered else None
            stage = ("取得醫囑報告與附件清單" if phase == "discovery" else
                     "已暫停，保留已取得附件" if phase == "paused" else
                     f"已取得 {completed} / {total} 份附件" + (f"，{failed} 份未取得" if failed else ""))
            result["progress"] = {**progress(completed + failed, total, unit="份附件", failed=failed, stage=stage),
                                  "phase": phase, "discovered": len(items), "completed": completed}
            self._publish_order_report(task, result, state, start=start, resolved_branches=resolved_branches)

        def fetch(cls, method, ref, *, binary=False, item=None):
            check_cancel()
            source = ref.get("mrn", "")
            if source not in allowed:
                raise ValueError("醫囑參照病歷號未經就診清單核對。")
            validate_patient(ref, source)
            if checkpoint and method in {"get_order_detail", "get_order_report"}:
                order = variants[0]
                if any(ref.get(k) != order.get(k) for k in ("mrn", "case_type", "case_no")):
                    raise ValueError("醫囑明細與就診識別不符。")
            branch = method + ":" + digest(ref)
            key = "history-asset:" + branch
            update = task.get("force", False) or (not binary and stale_metadata(self.store, mrn, branch, boundary))
            saved = None if resources else self.store.step(mrn, key)
            if saved and not update:
                if not binary and branch_complete(saved["payload"], saved.get("assessment")):
                    return saved["payload"]
                if binary:
                    try:
                        self.store.asset(saved["payload"]["digest"])
                        return saved["payload"]
                    except (KeyError, ValueError):
                        pass
            if binary:
                item["status"] = "downloading"
                publish("attachments")
            if resources:
                return resources.branch(mrn, cls, method, ref, verified_cases=proof,
                    force=update, fast_attachment=binary and checkpoint is None,
                    verify_asset=checkpoint is not None).value
            if binary:
                with report_attachment_downloads(), self.app.sdk_factory(self.app.settings) as sdk:
                    value = getattr(sdk.orders, method)(model(cls, ref))
            else:
                with self.app.sdk_factory(self.app.settings) as sdk:
                    value = getattr(sdk.orders, method)(model(cls, ref))
            if binary:
                return self.store.save_asset(mrn, key, value, self.app.username)
            from vghks_sdk import assess_data

            assessment = clean(assess_data(value))
            payload = clean(value)
            validate_patient(payload, source)
            self.store.save_step(mrn, key, "report", payload, self.app.username, assessment=assessment)
            return payload

        def collect(cls, method, refs, accept, *, binary=False):
            pending = deque((ref, False) for ref in unique_refs(refs))
            while pending:
                check_cancel()
                ref, repair = pending.popleft()
                item = None
                identity = digest([method, ref])
                if binary:
                    item = next(item for item in result["attachment_items"] if item["id"] == identity)
                try:
                    value = fetch(cls, method, ref, binary=binary, item=item)
                    if value:
                        if binary:
                            asset = {**value, "ref_key": item["id"], "ordinal": item["ordinal"], "kind": item["kind"],
                                     "step_key": method + ":" + digest(ref)}
                            item.update(asset, status="ready")
                            result["assets"].append(asset)
                        elif (checkpoint and method == "get_pacs_study" and not value.get("images")
                              and value.get("data_status") != "EMPTY"):
                            raise ValueError("影像清單尚未確認。")
                        else:
                            accept(value, identity)
                        if repair and self.store.library.performance:
                            self.store.library.performance.count("repairs", tool="review")
                except (Cancelled, AuthenticationError, StorageError):
                    raise
                except Exception as exc:
                    if should_pause(exc) or checkpoint and error_info(exc).category == "AUTHORIZATION":
                        raise
                    if not repair and retryable(exc):
                        pending.append((ref, True))
                        if item is not None:
                            item["status"] = "pending"
                    else:
                        message, code = safe_failure(exc)
                        result["issues"].append({"branch": method, "code": code, "message": message})
                        if item is not None:
                            item.update(status="failed", message=message)
                publish("attachments" if binary else "discovery")

        def accept_detail(detail, identity):
            reports.extend(detail.get("report_refs") or [])
            pdfs.extend(detail.get("pdf_refs") or [])
            studies.extend(detail.get("pacs_refs") or [])
            result["details"].append({"fields": detail.get("fields", {}), "ref_key": identity})
            resolved_branches["details"].add(identity)
        def accept_report(report, identity):
            if report.get("report_text") or report.get("fields"):
                result["texts"].append({"text": report.get("report_text", ""), "fields": report.get("fields", {}),
                                        "ref_key": identity,
                                        "status": report.get("report_data_status", ""),
                                        "text_extraction_notes": report.get("text_extraction_notes", [])})
            if branch_complete(report):
                resolved_branches["texts"].add(identity)
            else:
                result["issues"].append({"branch": "get_order_report", "code": "BOT_REPORT_TEXT_PARTIAL",
                                         "message": "已保留可讀內容；部分文字尚未完整解析。"})
            pdfs.extend(report.get("pdf_refs") or [])
            studies.extend(report.get("pacs_refs") or [])
        images = []
        check_cancel()
        for field in ("details", "texts", "assets"):
            result[field] = copy.deepcopy(previous.get(field, []))
        publish(start=True)
        for field in ("details", "texts", "assets"):
            result[field] = []
        try:
            collect(OrderDetailRef, "get_order_detail", details, accept_detail)
            collect(OrderReportRef, "get_order_report", reports, accept_report)
            if attachments:
                collect(PacsStudyRef, "get_pacs_study", studies, lambda study, _: images.extend(study.get("images") or []))
                discovered = True
                publish("attachments")
                collect(PdfAttachmentRef, "download_pdf", pdfs, None, binary=True)
                collect(PacsImageRef, "download_pacs_image", images, None, binary=True)
        except StorageError:
            raise
        except Exception:
            result.update(processing=False, status="partial")
            for item in result["attachment_items"]:
                if item["status"] == "downloading":
                    item["status"] = "pending"
            publish("paused")
            raise
        result["processing"] = False
        if result["issues"]:
            result["status"] = "partial"
        elif not (result["details"] or result["texts"] or result["assets"]):
            result["status"] = "missing"
        else:
            result["status"] = "ready"
        if not result["issues"]:
            result.pop("obsolete_through", None)
        publish("completed")
        return result
