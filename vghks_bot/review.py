"""Saved patient sets and task-scoped SOAP review."""
from __future__ import annotations

import copy
import hashlib
import threading
import uuid
from collections import defaultdict, deque
from datetime import date

from vghks_sdk import ParseError, SoapRecord, VisitCase
from vghks_sdk import __version__ as sdk_version
from vghks_sdk.core.errors import error_info
from vghks_sdk.identifiers import normalize_mrn, normalize_national_id

from .analysis_fetch import clean, model, validate_patient, visit_detail_params
from .analysis_store import digest
from .approvals import KINDS as APPROVAL_KINDS
from .bot_store import WorkbenchStore, fresh
from .bounded_search import search as regex_search
from .connection_state import should_pause
from .demographics import merge_demographics, without_profile_contacts
from .earnings import KINDS as EARNINGS_KINDS
from .library import encounter_cache, registration_id
from .patient_handoff import public_document
from .progress import progress
from .resource_gaps import retryable
from .review_incremental import inherit, ordered_members, source_task
from .scanner import Cancelled, ScanState, safe_failure
from .settings import parse_mrns, parse_range, timestamp, today
from .soap_data import snapshot as soap_snapshot
from .storage import StorageError
from .surgery_schedule import KIND as SURGERY_KIND
from .tags import classification
from .tool_policy import CACHE

FOREGROUND_KINDS = {"numeric", "registrations", "profile", "resolve", "history", "earnings_options"} | (APPROVAL_KINDS - {"approval_refresh", "approval_sync"})
REGISTRATION_SCHEMA = 1  # Includes the explicit no_show icon, including null for unknown.
HANDOFF_TOOLS = {"review": "病歷檢閱", "cataract": "白內障術前分析", "retina": "IVI 分析",
                 "glaucoma": "青光眼分析", "surgery": "刀表更新", "eyeExport": "眼科資料打包"}


def case_key(case):
    return hashlib.sha256(repr(case.identity).encode()).hexdigest()[:24]


def record_case(record, mrn):
    return VisitCase(record.get("source_mrn") or mrn, date.fromisoformat(record["date"]), record.get("case_type", "O"),
                     record["case_no"], record["section_code"], record["section"],
                     index=record.get("case_index"), detail_params=visit_detail_params(record.get("detail_params")),
                     doctor_name=record.get("doctor", ""), doctor_card=record.get("doctor_card", ""), lookup_mrn=mrn)


def failure_status(exc):
    return "forbidden" if error_info(exc).category == "AUTHORIZATION" else "error"


def checked_department_keyword(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100 or "\n" in value or "\r" in value:
        raise ValueError("科別篩選字串需為 1–100 字，且只能輸入一行。")
    return value.strip()


def checked_department_keywords(value):
    if not isinstance(value, list):
        raise ValueError("科別關鍵字格式不正確。")
    keywords, seen = [], set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError("科別關鍵字格式不正確。")
        if not item.strip():
            continue
        keyword = checked_department_keyword(item)
        if keyword.casefold() not in seen:
            keywords.append(keyword)
            seen.add(keyword.casefold())
            if len(keywords) > 10:
                raise ValueError("科別關鍵字最多十個。")
    if not keywords:
        raise ValueError("請輸入至少一個科別關鍵字。")
    return keywords


class Review:
    def __init__(self, app):
        self.app = app
        self.db = WorkbenchStore(app.store.library)
        from .review_history import ReviewHistory
        self.history = ReviewHistory(self)
        from .review_pages import ReviewPages

        self.pages = ReviewPages(self)
        self.foreground = {}
        self.threads = {}
        self.lock = threading.RLock()
        self.db.get("preferences", "review", required=False) or self.db.save("preferences", {
            "id": "review", "review_options": {"department_keyword": "眼科"}})

    def preferences(self, values=None):
        current = self.db.get("preferences", "review")
        if values is None:
            return current
        options = copy.deepcopy(values.get("review_options", current.get("review_options", {})))
        if not isinstance(options, dict):
            raise ValueError("檢閱設定格式不正確。")
        enums = {"mode": {"latest", "registration"},
                 "cutoff_mode": {"today", "date"}, "retrieval": {"cache", "refresh", "force"}}
        if set(options) - set(enums) - {"department_keyword", "department_keywords", "cutoff"}:
            raise ValueError("檢閱設定欄位不正確。")
        for key, allowed in enums.items():
            if key in options and (not isinstance(options[key], str) or options[key] not in allowed):
                raise ValueError("檢閱設定選項不正確。")
        if "department_keywords" in options:
            options["department_keywords"] = checked_department_keywords(options["department_keywords"])
        else:
            options["department_keyword"] = checked_department_keyword(options.get("department_keyword", "眼科"))
        if options.get("cutoff_mode") == "date":
            parse_range({"start": options.get("cutoff"), "end": options.get("cutoff")})
        return self.db.save("preferences", {"id": "review", "review_options": options})

    def tool_state(self):
        return self.db.get("draft", "tools", required=False) or {"modules": {}}

    def save_tool_state(self, values):
        kind, set_id = values.get("module"), values.get("set_id", "")
        if not isinstance(kind, str) or kind not in HANDOFF_TOOLS:
            raise ValueError("工具種類不正確。")
        if not isinstance(set_id, str) or len(set_id) > 128:
            raise ValueError("病人集合代碼不正確。")
        # Validate the selected set and merge the module in one short write
        # transaction. Independent API requests must not overwrite other tools.
        with self.app.store.library.batch():
            group = self.db.get("set", set_id) if set_id else None
            previous = self.tool_state()
            saved = previous["modules"].get(kind, {})
            if self.app.eye_offline and saved.get("set_id") == set_id and saved.get("cohort_id"):
                return previous
            return self.db.save("draft", {"id": "tools", "modules": {
                **previous["modules"], kind: {"set_id": group["id"] if group else ""}}})

    def _review_handoff_patients(self, task_id, mrns, selected_records, handed_at):
        result = self.pages.selected(task_id, mrns)
        patients = {patient["mrn"]: patient for patient in result["patients"]}
        if any(mrn not in patients for mrn in mrns):
            raise ValueError("病人不在此檢閱任務中。")
        offered = {record["id"] for patient in patients.values() for record in patient.get("records", [])}
        if selected_records is not None and selected_records - offered:
            raise ValueError("SOAP 不屬於選取的檢閱病人。")
        for mrn in mrns:
            patient = patients[mrn]
            records = []
            for record in patient.get("records", []):
                if selected_records is not None and record["id"] not in selected_records:
                    continue
                current = self.app.store.library.get_record(record["id"], include_versions=False)
                if not current or current["mrn"] != mrn:
                    raise ValueError("轉送 SOAP 已刪除，請重新檢閱。")
                records.append(self._handoff_snapshot(record, handed_at, review_task_id=result["task"]["id"]))
            yield {**patient, "origins": ["review"], "source_records": [source["record_id"] for source in records],
                   "handoff_sources": records}

    @staticmethod
    def _handoff_snapshot(record, handed_at, **source):
        version = record.get("version") or digest([record["soap"], record.get("soap_structure")])
        snapshot = copy.deepcopy({key: value for key, value in record.items()
                                  if key not in {"highlights", "search_hit", "versions"}})
        return {**source, "record_id": record["id"], "version": version, "record": snapshot, "handed_at": handed_at}

    def _cohort_handoff_patients(self, cohort_id, source_module, mrns, handed_at):
        cohort = self.app.analysis.store.document("analysis_cohorts", cohort_id)
        members = {member["mrn"]: member for member in cohort["members"]}
        if any(mrn not in members or members[mrn].get("account_id") != self.app.account_id
               for mrn in mrns):
            raise ValueError("病人不在此帳號的分析清單中。")
        library = self.app.store.library
        for mrn in mrns:
            member = members[mrn]
            patient = {**member, "origins": [*member.get("origins", []), source_module],
                       "registrations": [row for row in member.get("source_registrations", [])
                                         if isinstance(row, dict) and row.get("visit_date") and "section_code" in row]}
            sources = member.get("handoff_sources")
            if sources is None:
                sources = []
                for record_id in dict.fromkeys(member.get("source_records", [])):
                    record = library.get_record(record_id, include_versions=False)
                    if record and record["mrn"] == mrn:
                        sources.append(self._handoff_snapshot(record, handed_at, source_cohort_id=cohort_id))
            patient["source_records"] = [source["record_id"] for source in sources]
            if sources or "handoff_sources" in member:
                patient["handoff_sources"] = sources
            yield patient

    @staticmethod
    def _merge_handoff_patient(member, patient):
        if not member:
            member = {**{key: patient.get(key, "") for key in ("mrn", "name", "sex", "age", "birthday", "birthday_raw")},
                      "registrations": [], "source_records": [], "origins": []}
        member = without_profile_contacts(merge_demographics(member, patient))
        for key in ("registrations", "source_records", "origins"):
            for value in patient.get(key, []):
                if value not in member[key]:
                    member[key].append(copy.deepcopy(value))
        if "handoff_sources" in patient:
            def identity(source):
                return (source.get("review_task_id"), source.get("source_cohort_id"), source["record_id"], source["version"])

            sources = member.setdefault("handoff_sources", [])
            known = {identity(source) for source in sources}
            for source in patient["handoff_sources"]:
                key = identity(source)
                if key not in known:
                    sources.append(copy.deepcopy(source))
                    known.add(key)
        return member

    def handoff(self, values):
        """Append patients and their saved SOAP evidence without an external fetch."""
        if getattr(getattr(self.app, "root", None), "read_only", False):
            raise ValueError("唯讀資料庫不能轉送病人。")
        module = values.get("module")
        if not isinstance(module, str) or module not in HANDOFF_TOOLS:
            raise ValueError("請選擇有效的進階工具。")
        supplied = values.get("mrns")
        if (not isinstance(supplied, list) or not 1 <= len(supplied) <= 20000
                or any(not isinstance(mrn, str) for mrn in supplied)):
            raise ValueError("請選取 1–20000 位病人。")
        mrns = list(dict.fromkeys(normalize_mrn(mrn) for mrn in supplied))
        review_task_id, source_cohort_id = values.get("review_task_id"), values.get("source_cohort_id")
        if bool(review_task_id) == bool(source_cohort_id) or not isinstance(review_task_id or source_cohort_id, str):
            raise ValueError("請選擇有效的病人來源。")
        source_module = values.get("source_module") if source_cohort_id else "review"
        if source_module == module or (source_cohort_id and source_module not in ("retina", "glaucoma", "cataract", "surgery")):
            raise ValueError("請選擇與來源不同的工具。")
        record_ids = values.get("record_ids")
        if record_ids is not None and (source_cohort_id or not isinstance(record_ids, list) or len(record_ids) > 20000
                or any(not isinstance(key, str) or not key for key in record_ids)):
            raise ValueError("轉送 SOAP 來源格式不正確。")
        selected_records = set(record_ids) if record_ids is not None else None
        if review_task_id:
            self.pages.ensure(review_task_id)
        with self.app.store.library.batch():
            handed_at = timestamp()
            if review_task_id:
                patients = self._review_handoff_patients(review_task_id, mrns, selected_records, handed_at)
            else:
                patients = self._cohort_handoff_patients(source_cohort_id, source_module, mrns, handed_at)
            pointer = self.db.get("draft", "handoff:" + module, required=False) or {}
            group = self.db.get("set", pointer.get("set_id", ""), required=False)
            group = copy.deepcopy(group) if group else {"id": uuid.uuid4().hex,
                "name": HANDOFF_TOOLS[module] + "待處理清單", "members": [], "created_at": handed_at,
                "account_id": self.app.account_id}
            members = {member["mrn"]: member for member in group["members"]}
            for patient in patients:
                mrn = patient["mrn"]
                members[mrn] = self._merge_handoff_patient(members.get(mrn), patient)
            if len(members) > 20000:
                raise ValueError("待處理清單最多 20000 位病人。")
            group["members"] = list(members.values())
            group["worklist_module"] = module
            group = self.db.save("set", group)
            try:
                cohort = self.app.analysis.store.document("analysis_cohorts", pointer.get("cohort_id"))
            except ValueError:
                cohort = {"id": uuid.uuid4().hex, "created_at": handed_at}
            cohort.update(name=group["name"], members=self._cohort_members(group), source_set=group["id"],
                          worklist_module=module, updated_at=handed_at)
            self.app.analysis.store.save_document("analysis_cohorts", cohort)
            self.db.save("draft", {"id": "handoff:" + module, "set_id": group["id"], "cohort_id": cohort["id"]})
            state = self.tool_state()
            self.db.save("draft", {"id": "tools", "modules": {**state["modules"], module: {
                "set_id": group["id"], "cohort_id": cohort["id"]}}})
            return public_document({"worklist": group, "cohort": cohort, "focus_mrn": mrns[0]})

    def remove_handoff(self, values):
        if getattr(getattr(self.app, "root", None), "read_only", False):
            raise ValueError("唯讀資料庫不能移除待處理病人。")
        module, supplied = values.get("module"), values.get("mrns")
        if not isinstance(module, str) or module not in HANDOFF_TOOLS:
            raise ValueError("工具種類不正確。")
        if (not isinstance(supplied, list) or not 1 <= len(supplied) <= 20000
                or any(not isinstance(mrn, str) for mrn in supplied)):
            raise ValueError("請選取要移除的待處理病人。")
        removed = {normalize_mrn(mrn) for mrn in supplied}
        pointer = self.db.get("draft", "handoff:" + module)

        def update():
            with self.app.lock:
                if hasattr(self.app, "eye_export"):
                    self.app.eye_export.check_removal(cohort_id=pointer["cohort_id"])
                with self.app.store.library.batch():
                    current = self.db.get("draft", "handoff:" + module)
                    if current["cohort_id"] != pointer["cohort_id"]:
                        raise ValueError("待處理清單已變更，請重新整理。")
                    group = self.db.get("set", pointer["set_id"])
                    if removed - {member["mrn"] for member in group["members"]}:
                        raise ValueError("病人不在此待處理清單。")
                    group["members"] = [member for member in group["members"] if member["mrn"] not in removed]
                    group = self.db.save("set", group)
                    cohort = self.app.analysis.store.document("analysis_cohorts", pointer["cohort_id"])
                    cohort.update(members=self._cohort_members(group), updated_at=timestamp())
                    self.app.analysis.store.save_document("analysis_cohorts", cohort)
                if module == "cataract":
                    self.app.analysis.biometry.invalidate(mrns=removed, cohort=cohort["id"])
                elif module == "glaucoma":
                    self.app.glaucoma_capture.invalidate(mrns=removed, cohort=cohort["id"])
                return public_document({"worklist": group, "cohort": cohort,
                        "focus_mrn": group["members"][0]["mrn"] if group["members"] else ""})

        if module == "cataract":
            return self.app.analysis.cataract_queue.remove_members(pointer["cohort_id"], removed, update)
        if module == "glaucoma":
            return self.app.analysis.glaucoma_queue.remove_members(pointer["cohort_id"], removed, update)
        result = update()
        if module == "retina":
            for mrn in removed:
                self.app.retina.capture.stop(pointer["cohort_id"], mrn)
        return result

    def save_set(self, values):
        if values.get("id"):
            old = self.db.get("set", values["id"])
            name = str(values.get("name", "")).strip()
            if not name or len(name) > 100:
                raise ValueError("集合名稱需為 1–100 字。")
            return public_document(self.db.save("set", {**old, "name": name}))
        members = {}
        requested_mrns = parse_mrns(values["mrns"], limit=20000) if values.get("mrns") else []
        source_set_id = values.get("source_set_id")
        if source_set_id:
            if not isinstance(source_set_id, str):
                raise ValueError("來源集合識別碼不正確。")
            source_set = self.db.get("set", source_set_id)
            requested = set(requested_mrns)
            for member in source_set["members"]:
                if member["mrn"] in requested:
                    members[member["mrn"]] = copy.deepcopy(member)

        def add(mrn, name="", registration=None, record=None, origin="manual", demographics=None):
            mrn = normalize_mrn(mrn)
            profile = self.db.get("profile", mrn, required=False) or {}
            if profile.get("status") != "resolved" or profile.get("mrn") != mrn:
                profile = {}
            member = members.setdefault(mrn, {"mrn": mrn, "name": name or profile.get("name", ""),
                "sex": profile.get("sex", ""), "age": profile.get("age", ""), "birthday": profile.get("birthday", ""),
                "registrations": [], "source_records": [], "origins": []})
            if registration and registration not in member["registrations"]:
                member["registrations"].append(registration)
                for key in ("name", "sex", "age"):
                    member[key] = member[key] or registration.get(key, "")
            if record and record not in member["source_records"]:
                member["source_records"].append(record)
            if origin not in member["origins"]:
                member["origins"].append(origin)
            if demographics:
                member.update(merge_demographics(member, member, demographics))

        refs = values.get("registrations", [])
        if not isinstance(refs, list) or len(refs) > 20000:
            raise ValueError("門診選取格式不正確。")
        cached_days = {}
        for ref in refs:
            day = ref.get("day", "")
            if day not in cached_days:
                cache = self.app.store.library.cached_list(self.app.username, day, allow_stale=True)
                cached_days[day] = {registration_id(r): r for r in cache["rows"]} if cache else {}
            row = cached_days[day].get(ref.get("id"))
            if not row:
                raise ValueError("門診清單已變動，請重新載入。")
            add(row["mrn"], row.get("name", ""), registration=row, origin="registration")
        for mrn in requested_mrns:
            if mrn in members:
                continue
            profile = self.db.get("profile", mrn, required=False)
            if not profile or profile.get("status") != "resolved" or profile.get("mrn") != mrn:
                raise ValueError("手動病人須先取得基本資料並核對。")
            add(mrn)
        source = values.get("source")
        if source == "tags":
            patients = self.app.tag_patients(values.get("filters", {})) if not values.get("all") else self.app.store.library.tag_patients(values.get("filters", {}), self.app.settings, all_results=True)
            selected = set(values.get("selected", []))
            for patient in patients["patients"]:
                if values.get("all") or patient["mrn"] in selected:
                    add(patient["mrn"], patient["name"], origin="tag")
        elif source == "library":
            records = self.app.store.library.search(values.get("filters", {}), self.app.settings, all_results=True)["records"]
            if values.get("filters", {}).get("task_id"):
                source_task = values["filters"]["task_id"]
                self.db.get("task", source_task)
                allowed = {r["id"] for p in self.db.items(source_task) for r in p.get("records", [])}
                records = [r for r in records if r["id"] in allowed]
            selected = set(values.get("selected", []))
            for record in records:
                if values.get("all") or record["id"] in selected:
                    add(record["mrn"], record.get("name", ""), record=record["id"], origin="library", demographics=record)
        elif source == "review":
            result = self.results({"id": values.get("task_id"), **values.get("filters", {})})
            selected = set(values.get("selected", []))
            for patient in result["patients"]:
                if values.get("all") or patient["mrn"] in selected:
                    add(patient["mrn"], patient.get("name", ""), origin="review", demographics=patient)
                    for registration in patient.get("registrations", []):
                        add(patient["mrn"], registration=registration, origin="registration")
                    for record in patient.get("records", []):
                        add(patient["mrn"], record=record["id"], origin="review")
        if not 1 <= len(members) <= 20000:
            raise ValueError("請選取 1–20000 位已確認的病人。")
        name = str(values.get("name") or f"{today().isoformat()} 病人集合 · {len(members)} 位")[:100]
        return public_document(self.db.save("set", {"name": name, "members": [without_profile_contacts(self.member_demographics(m)) for m in members.values()], "created_at": timestamp(),
            "source_range": values.get("source_range", {}), "account_id": self.app.account_id}))

    def start(self, values, *, foreground=False):
        from .task_manager import bot_task_kind, request_key

        with self.app.root.lock:
            request = self.db.get("task", values["resume"]) if values.get("resume") else values
            kind = request.get("kind", "review")
            foreground = (bot_task_kind(request) not in {"eye_export", "eye_resolve"}
                          and (foreground or kind in FOREGROUND_KINDS or kind == "review" and "refresh_mrn" in request))
            key = request_key(values) if foreground else ""
            if key and (existing := self.app.task_manager.existing(key)):
                return {"task_id": existing}
            with self.app.lock, self.app.task_manager.admission(foreground=foreground):
                if kind == "eye_export":
                    if existing := self.app.eye_export.existing(request, resume=bool(values.get("resume"))):
                        return {"task_id": existing}
                return self._start(values, foreground=foreground, request_key=key)

    def _start(self, values, *, foreground=False, request_key=""):
        base = None
        if self.app.root.read_only:
            raise ValueError("唯讀資料庫不能啟動網路任務。")
        if self.app.closing:
            raise ValueError("程式正在結束。")
        if not self.app.gateway.online:
            raise ValueError("請先登入此帳號再啟動網路任務。")
        if values.get("resume"):
            task = self.db.get("task", values["resume"])
            if task["status"] in {"queued", "running", "cancelling"}:
                raise ValueError("此任務仍在執行。")
            if task.get("sheet_sync"):
                raise ValueError("請從更新刀表重新取得當日 SOAP，或在待確認項目接續已保存的批次。")
            if task["kind"] in {"approval_refresh", "approval_sync"}:
                self.app.approvals.tracker.require_idle()
            elif task["kind"] in EARNINGS_KINDS:
                self.app.earnings.require_idle()
                self.app.earnings.check_task_identity(task)
            elif task["kind"] == SURGERY_KIND:
                self.app.surgery_schedule.require_idle()
            elif task["kind"] == "eye_export":
                self.app.eye_export.validate(task)
            task.pop("retry_only", None)
            if "retry_only" in values:
                retry = values["retry_only"]
                known = task.get("identifiers", []) if task["kind"] == "resolve" else [m["mrn"] for m in task.get("members", [])]
                if task["kind"] not in {"resolve", "review"} or not isinstance(retry, list) or not retry or any(i not in known for i in retry):
                    raise ValueError("請選擇原任務中的識別碼重試。")
                task["retry_only"] = retry
        else:
            kind = values.get("kind", "review")
            if kind not in {"review", "resolve", "numeric", "registrations", "profile", "history", "eye_export", SURGERY_KIND} | APPROVAL_KINDS | EARNINGS_KINDS:
                raise ValueError("工具類型不正確。")
            task = {"id": uuid.uuid4().hex, "kind": kind, "created_at": timestamp(), "account_id": self.app.account_id,
                    "force": values.get("force") is True, "refresh": values.get("refresh") is True}
            if kind == "review":
                base = source_task(self, values)
                single = base is not None and "refresh_mrn" in values
                group = ({"id": base["set_id"], "name": base["name"], "members": base["members"]}
                         if single else self.db.get("set", values.get("set_id")))
                mode = base["mode"] if single else values.get("mode", "latest")
                if mode not in {"latest", "registration"}:
                    raise ValueError("SOAP 模式不正確。")
                cutoff = base["cutoff"] if single else values.get("cutoff") or today().isoformat()
                parse_range({"start": cutoff, "end": cutoff})
                preferred = self.preferences().get("review_options", {})
                if single:
                    department = {key: copy.deepcopy(base[key]) for key in (
                        "department_keywords", "department_keyword", "department_filter", "department") if key in base}
                    task["refresh_mrn"] = normalize_mrn(values["refresh_mrn"])
                elif "department_keywords" in values:
                    department = {"department_keywords": checked_department_keywords(values["department_keywords"])}
                elif "department_keyword" in values:
                    department = {"department_keyword": checked_department_keyword(values["department_keyword"])}
                elif "department_keywords" in preferred:
                    department = {"department_keywords": checked_department_keywords(preferred["department_keywords"])}
                else:
                    department = {"department_keyword": checked_department_keyword(preferred.get("department_keyword", "眼科"))}
                task.update(name=group["name"], members=[without_profile_contacts(self.member_demographics(m)) for m in group["members"]], set_id=group["id"],
                    **department, mode=mode, cutoff=cutoff,
                    categories=self.app.settings.public()["categories"])
            elif kind == "eye_export":
                task = self.app.eye_export.prepare(task, values)
            elif kind in APPROVAL_KINDS:
                foreground = kind in FOREGROUND_KINDS
                task = self.app.approvals.prepare(task, values)
            elif kind in EARNINGS_KINDS:
                foreground = kind in FOREGROUND_KINDS
                task = self.app.earnings.prepare(task, values)
            elif kind == SURGERY_KIND:
                task = self.app.surgery_schedule.prepare(task, values)
            elif kind == "resolve":
                if values.get("batch_tool") == "eyeExport":
                    task["batch_tool"] = "eyeExport"
                input_kind = values.get("identifier_kind", "mrn")
                if input_kind not in {"mrn", "national_id", "auto"}:
                    raise ValueError("請選擇病歷號或身分證字號。")
                identifiers = parse_mrns(values.get("identifiers"))
                task.update(name="病人基本資料", identifier_kind=input_kind, identifiers=identifiers)
            elif kind == "history":
                task.update(self.history.prepare(values))
                foreground = True
            else:
                mrn = normalize_mrn(values.get("mrn"))
                names = {"numeric": "本次數值報告", "registrations": "掛號紀錄", "profile": "病人基本資料"}
                task.update(name=names[kind], mrn=mrn)
                parent = self.extension_scope(values, mrn)
                if parent:
                    task["review_task_id"] = parent["id"]
                    if kind == "profile":
                        task["patient_name"] = next(member.get("name", "") for member in parent["members"]
                                                    if member["mrn"] == mrn)
                if kind == "numeric":
                    record = self.app.library_record(values.get("record_id"))
                    if record["mrn"] != mrn:
                        raise ValueError("病人與就診不符。")
                    task["record_id"] = record["id"]
                foreground = True
        task.update(status="queued", message="等待處理", error="", finished_at="")
        with self.app.store.library.batch():
            inherit(self, task, base)
            task["progress"] = self.task_progress(task)
            self.db.save("task", task)
        if task["kind"] in EARNINGS_KINDS:
            self.app.earnings.monitor.started(task)
        self.app.approvals.tracker.started(task)
        state = ScanState(today(), today(), id=task["id"], kind="bot", account_id=self.app.account_id,
                          account=self.app.username, status="queued")
        if foreground:
            with self.lock:
                self.foreground[task["id"]] = state
            def launch():
                with self.lock:
                    thread = threading.Thread(target=self._foreground, args=(state, task), daemon=True)
                    self.threads[task["id"]] = thread
                    thread.start()

            def cancel():
                state.cancel.set()
                state.update(status="cancelled", message="已暫停，待續跑")
                self.finish(state)
                with self.lock:
                    self.foreground.pop(task["id"], None)

            self.app.task_manager.submit(task["id"], request_key, launch, cancel)
        else:
            with self.app.lock:
                self.app.states[state.data["id"]] = state
                self.app.idle.clear()
                self.app.queue.put((state, self.app.settings, {"bot_task": task}))
        return {"task_id": task["id"]}

    def _foreground(self, state, task):
        try:
            with self.app.gateway.foreground(), self.app.gateway.task_context(task["id"], task["kind"], state.cancel):
                self.execute(state, task)
        except Cancelled:
            state.update(status="cancelled", message="已暫停，待續跑")
        except Exception as exc:
            message, code = safe_failure(exc)
            state.issue("查詢", message, code=code)
            state.update(status="paused" if should_pause(exc) else "failed", message=message)
        finally:
            try:
                self.finish(state)
            except StorageError:
                self.app._storage_failure(state)
            finally:
                with self.lock:
                    self.foreground.pop(task["id"], None)
                    self.threads.pop(task["id"], None)
                self.app.task_manager.complete(task["id"])

    def finish(self, state):
        task = self.db.get("task", state.data["id"], required=False)
        if task:
            status = state.data["status"]
            if status in {"cancelled", "cancelling"} or not self.app.gateway.online and status == "failed":
                status = "paused"
            self.db.save("task", {**task, "status": status, "message": state.data.get("message", ""),
                                 "error_code": next((i["code"] for i in reversed(state.data.get("issues", [])) if i.get("code")), ""),
                                 "finished_at": state.data.get("finished_at") or timestamp(),
                                 "progress": self.task_progress(task, stage=state.data.get("message", ""))})

    def task_progress(self, task, *, stage=None):
        kind, unit, counter = task["kind"], "項", "default"
        if (kind == "history" and task.get("resource") == "order_report"
                and task.get("progress", {}).get("unit") == "份附件"):
            value = dict(task["progress"])
            if stage is not None:
                value["stage"] = stage
            return value
        total, checked_at, failed_counted = 1, None, False

        def count(field):
            return len(task[field]) if field in task else task.get(field + "_count", 0)

        if kind in {"review", "resolve", "eye_export"}:
            total, unit = count("identifiers" if kind == "resolve" else "members"), "位病人"
        elif kind == "approval_refresh":
            total, unit = count("references"), "件"
        elif kind == "approval_sync":
            total = task["case_total"] + task["order_total"] if "case_total" in task and "order_total" in task else None
            unit, checked_at, failed_counted = "項作業", task.get("sync_checked_at"), True
        elif kind == "approval_case":
            total = count("parts")
        elif kind == "earnings_options":
            total, unit, counter = count("report_kinds"), "種報表", "ready"
        elif kind == "earnings_capture":
            total, unit, counter = count("reports"), "份報表", "period"
            discovered = (set(task.get("discovered", [])) != set(task["report_kinds"]) if "report_kinds" in task else
                          count("discovered") != count("report_kinds"))
            if task.get("all_available") and discovered:
                total = None
        elif kind == "history" and task.get("resource") == "scans" and task.get("backfill"):
            unit, counter = "次眼科就診", "reference"
            try:
                total = len(self.app.scans._eye_cases(task["mrn"]))
            except (ValueError, TypeError, KeyError):
                total = None
        done, failed = self.db.item_counts(task["id"], counter=counter, checked_at=checked_at,
                                           check_current=kind == "approval_sync", failed_counted=failed_counted)
        return progress(done, total, unit=unit, failed=failed,
                        stage=task.get("message", "") if stage is None else stage)

    def report(self, state, task, *, stage):
        value = self.task_progress(task, stage=stage)
        self.db.update_task(task["id"], {"progress": value, "message": stage})
        state.update(progress=value, message=stage)

    def stop(self, key):
        if self.app.task_manager.cancel(key):
            return {"ok": True}
        with self.lock:
            state = self.foreground.get(key)
        # Launch takes the application lock before the foreground lock. Release
        # the latter before delegating to the sequential queue's stop path.
        if state:
            state.cancel.set()
        else:
            self.app.stop(key)
        return {"ok": True}

    def execute(self, state, task):
        state.check_cancel()
        task = self.db.save("task", {**task, "status": "running", "message": "正在取得資料"})
        state.update(status="running")
        self.report(state, task, stage="正在取得資料")
        if task["kind"] == "review":
            pending = deque((member, None) for member in ordered_members(task))
            while pending:
                state.check_cancel()
                member, repair = pending.popleft()
                if task.get("retry_only") and member["mrn"] not in task["retry_only"]:
                    continue
                old = self.db.item(task["id"], member["mrn"])
                if old and old["status"] not in {"error", "partial", "forbidden"}:
                    continue
                self.report(state, task, stage=("補查病歷 " if repair else "檢閱病人 ") + member["mrn"])
                gaps = set() if repair is None else None
                try:
                    selected = ({**task, "force": True, "refresh": True}
                                if task.get("refresh_mrn") == member["mrn"] else task)
                    result = self.patient(selected, member, state, repair=repair, gaps=gaps)
                    if repair and self.app.store.library.performance:
                        resolved = {a["record_id"] for a in result["attempts"] if a["status"] in {"ready", "empty"}}
                        if "index_cases" in result:
                            resolved.add("visits")
                        self.app.store.library.performance.count("repairs", len(repair & resolved), tool="review")
                except (Cancelled, StorageError):
                    raise
                except Exception as exc:
                    if not self.app.gateway.online or should_pause(exc):
                        raise
                    if gaps is not None and retryable(exc):
                        gaps.add("visits")
                    message, code = safe_failure(exc)
                    status = failure_status(exc)
                    result = {**member, "status": status, "message": "此帳號沒有讀取權限" if status == "forbidden" else message, "code": code, "records": []}
                    if code == "PRQ_CASE_PATIENT_MISMATCH":
                        result["message"] = "就診索引的病人身分不符；重新核對後仍未確認。可單獨重試，或到爬蟲紀錄查看 DEBUG 資訊。"
                result.update(checked_at=result.get("index_checked_at") or timestamp(),
                              source_task_id=task["id"], reused=False)
                self.db.item(task["id"], member["mrn"], result)
                if gaps:
                    pending.append((member, gaps))
                self.report(state, task, stage="病歷已處理")
        elif task["kind"] == "eye_export":
            self.app.eye_export.execute(state, task)
        elif task["kind"] in APPROVAL_KINDS:
            self.app.approvals.execute(state, task)
        elif task["kind"] in EARNINGS_KINDS:
            self.app.earnings.execute(state, task)
        elif task["kind"] == SURGERY_KIND:
            self.app.surgery_schedule.execute(state, task)
        elif task["kind"] == "resolve":
            for identifier in task["identifiers"]:
                state.check_cancel()
                if task.get("retry_only") and identifier not in task["retry_only"]:
                    continue
                old = self.db.item(task["id"], identifier)
                if old and old["status"] in {"resolved", "deleted"}:
                    continue
                self.report(state, task, stage="核對病人基本資料")
                input_kind = task["identifier_kind"]
                if input_kind == "auto":
                    input_kind = "national_id" if identifier[:1].isascii() and identifier[:1].isalpha() else "mrn"
                try:
                    mrn = self.app.gateway.resolve_identity(identifier) if input_kind == "national_id" else normalize_mrn(identifier)
                    result = self.profile(mrn, force=task["force"],
                        verified_national_id=identifier if input_kind == "national_id" else "")
                except StorageError:
                    raise
                except Exception as exc:
                    message, code = safe_failure(exc)
                    result = {"status": "error", "message": message, "code": code}
                    if not self.app.gateway.online or should_pause(exc):
                        self.db.item(task["id"], identifier, {**result, "input": identifier, "identifier_kind": input_kind})
                        raise
                self.db.item(task["id"], identifier, {**result, "input": identifier, "identifier_kind": input_kind})
                self.report(state, task, stage="病人資料已處理")
        elif task["kind"] == "history":
            state.check_cancel()
            result = self.history.execute(task, state)
            self.db.item(task["id"], task["mrn"], result)
        else:
            state.check_cancel()
            result = self.extension(task)
            self.db.item(task["id"], task["mrn"], result)
        state.check_cancel()
        partial = any(r.get("status") in {"error", "partial", "forbidden"} for r in self.db.items(task["id"]))
        self.report(state, task, stage="部分資料未取得，可續跑" if partial else "完成，資料已保存")
        state.update(status="partial" if partial else "completed", message="部分資料未取得，可續跑" if partial else "完成，資料已保存")

    def profile(self, mrn, *, force=False, verified_national_id=""):
        """Reuse typed lookup fields; an ID may follow only a verified PRQ lookup."""
        mrn = normalize_mrn(mrn)
        identifier = normalize_national_id(verified_national_id) if verified_national_id else ""
        cached = self.db.get("profile", mrn, required=False)
        if not self.valid_profile(cached, mrn):
            cached = None
        if (cached and cached.get("status") == "resolved" and cached.get("mrn") == mrn
                and cached.get("name", "").strip() and not force and fresh(cached["updated_at"], 86400)):
            if not identifier:
                return merge_demographics(cached)
            with self.app.store.library.batch():
                latest = self.db.get("profile", mrn, required=False)
                if not self.valid_profile(latest, mrn):
                    raise ValueError("已存病人基本資料無法核對，請重新查詢。")
                result = self._verified_profile_identity(latest, identifier)
                if result == latest:
                    return merge_demographics(latest)
                return self.db.save("profile", merge_demographics(result))
        with self.app.sdk_factory(self.app.settings) as sdk:
            value = clean(sdk.patients.get_demographics(mrn))
        validate_patient(value, mrn)
        if value.get("mrn") != mrn or not value.get("name", "").strip():
            raise ValueError("未取得可確認的病人基本資料。")
        with self.app.store.library.batch():
            latest = self.db.get("profile", mrn, required=False)
            if not self.valid_profile(latest, mrn):
                latest = {}
            if identifier:
                self._verified_profile_identity(latest, identifier)
            result = merge_demographics({**latest, "id": mrn, "mrn": mrn, "status": "resolved"}, value, latest)
            if identifier:
                result = self._verified_profile_identity(result, identifier)
            return self.db.save("profile", result)

    @staticmethod
    def _verified_profile_identity(profile, identifier):
        current = profile.get("national_id")
        if current:
            try:
                matches = normalize_national_id(current) == identifier
            except Exception:
                matches = False
            if not matches:
                raise ParseError("verified national ID conflicts with the saved patient profile",
                                 code="DEMOGRAPHICS_ID_MISMATCH")
        return {**profile, "national_id": identifier}

    @staticmethod
    def valid_profile(value, mrn):
        return bool(value and value.get("status") == "resolved" and value.get("mrn") == mrn
                    and isinstance(value.get("name"), str) and value["name"].strip())

    def extension_scope(self, values, mrn):
        """Keep optional review context confined to this account and patient."""
        if "review_task_id" not in values:
            return None
        parent_id = values["review_task_id"]
        if not isinstance(parent_id, str) or not parent_id:
            raise ValueError("檢閱任務代碼不正確。")
        parent = self._note_task({"task_id": parent_id})
        if mrn not in {member["mrn"] for member in parent["members"]}:
            raise ValueError("病人不在此檢閱任務中。")
        return parent

    def read_profile(self, values):
        """Read saved verified fields, including while offline or read-only."""
        mrn = normalize_mrn(values.get("mrn"))
        self.extension_scope(values, mrn)
        cached = self.db.get("profile", mrn, required=False)
        return merge_demographics(cached) if self.valid_profile(cached, mrn) else None

    def read_numeric(self, values):
        """Read the shared per-case snapshot without creating a network task."""
        from .clinical_resources import ClinicalResources

        mrn = normalize_mrn(values.get("mrn"))
        self.extension_scope(values, mrn)
        record = self.app.library_record(values.get("record_id"))
        if record["mrn"] != mrn:
            raise ValueError("病人與就診不符。")
        case = record_case(record, mrn)
        cached = ClinicalResources.cached_numeric(self.app, mrn, case, allow_stale=True)
        if not cached:
            return None
        return {"id": record["id"], "mrn": mrn, "record_id": record["id"], "status": "ready",
                "payload": cached.value, "updated_at": cached.saved_at, "cached": True}

    def basic_info(self, task, *, checkpoint=None):
        """Fetch QUY15 for explicit profile and eye archive requests."""
        mrn = task["mrn"]
        cached = self.db.get("profile", mrn, required=False)
        if not self.valid_profile(cached, mrn):
            cached = None
        if cached and cached.get("basic_info_at") and not task["force"]:
            return {**merge_demographics(cached), "cached": True}
        with self.app.sdk_factory(self.app.settings) as sdk:
            value = clean(sdk.patients.get_basic_info(mrn))
        if checkpoint:
            checkpoint()
        validate_patient(value, mrn)
        if (not isinstance(value, dict) or value.get("mrn") != mrn
                or not isinstance(value.get("name"), str) or not value["name"].strip()):
            raise ValueError("未取得可確認的病人基本資料。")
        fields = {key: value.get(key, "") for key in (
            "mrn", "name", "birthday", "sex", "age", "national_id", "mobile_phone", "home_phone", "phone", "contact")}
        # Save only the displayed profile fields, never QUY15's raw HTML or
        # unrelated inpatient encounter details. Empty fields preserve prior data.
        with self.app.store.library.batch():
            latest = self.db.get("profile", mrn, required=False)
            if not self.valid_profile(latest, mrn):
                latest = {}
            known_name = latest.get("name") or task.get("patient_name", "")
            if known_name.strip() and "".join(known_name.split()) != "".join(value["name"].split()):
                raise ValueError("回傳病人姓名不符，這筆基本資料未保存。")
            if fields["national_id"]:
                identifier = normalize_national_id(fields["national_id"])
                self._verified_profile_identity(latest, identifier)
                fields["national_id"] = identifier
            result = merge_demographics({**latest, "id": mrn, "mrn": mrn,
                                        "status": "resolved"}, fields)
            result.update(basic_info_at=timestamp(), cached=False)
            return self.db.save("profile", result)

    def member_demographics(self, member):
        profile = self.db.get("profile", member["mrn"], required=False) or {}
        if profile.get("status") != "resolved" or profile.get("mrn") != member["mrn"]:
            profile = {}
        return merge_demographics(without_profile_contacts(member), profile)

    def cases(self, mrn, force=False):
        if resources := getattr(self.app, "resources", None):
            result = resources.visits(mrn, force=force)
            return [model(VisitCase, case) for case in result.value], result.saved_at
        cached = self.db.get("visits", mrn, required=False)
        if cached and not force and fresh(cached["updated_at"], CACHE.profile_seconds):
            return [model(VisitCase, c) for c in cached["cases"]], cached["updated_at"]
        with self.app.sdk_factory(self.app.settings) as sdk:
            cases = sdk.records.get_visit_cases(mrn)
        if not isinstance(cases, list) or any(not isinstance(c, VisitCase) or c.patient_mrn != mrn for c in cases):
            raise ValueError("就診索引病人不符或格式不正確。")
        saved = self.db.save("visits", {"id": mrn, "cases": clean(cases)})
        return cases, saved["updated_at"]

    def patient(self, task, member, state, *, repair=None, gaps=None):
        member = without_profile_contacts(self.member_demographics(member))
        mrn = member["mrn"]
        result = {**member, "records": [], "attempts": [], "status": "ready", "message": ""}
        if task["mode"] == "registration" and not member["registrations"]:
            return {**result, "status": "no_source", "message": "未指定掛號來源，請改用最新 SOAP 或從門診清單選取。"}
        if task["mode"] == "registration" and all(r["visit_date"] > today().isoformat() for r in member["registrations"]):
            return {**result, "status": "future", "message": "尚未到診，可使用最新 SOAP 模式。"}
        checkpoint = self.db.item(task["id"], mrn) or {}
        if "index_cases" in checkpoint:
            cases = [model(VisitCase, c) for c in checkpoint["index_cases"]]
            checked = checkpoint["index_checked_at"]
        else:
            cases, checked = self.cases(mrn, task["force"] or task["refresh"] or mrn in task.get("recheck_mrns", []))
        result["index_cases"] = clean(cases)
        result["index_checked_at"] = checked
        if not repair:
            self.db.item(task["id"], mrn, {**result, "status": "partial", "processing": True})
        adopted = {r["id"]: r for r in checkpoint.get("records", [])}
        # A second pass is scoped to failed, retryable reads only. Preserve
        # denials, empty notes, permanent failures and the previous fallback.
        settled = {a["record_id"]: a for a in checkpoint.get("attempts", [])
                   if repair and a.get("record_id") and a["record_id"] not in repair}
        keyword = task.get("department_keyword")
        keywords = task.get("department_keywords")
        needles = keywords if keywords is not None else [keyword] if keyword is not None else []
        legacy_all = not needles and task.get("department_filter", "same") == "all"
        def same_section(case):
            if needles:
                name, code = case.section_name.casefold(), case.section_code.casefold()
                return any(needle.casefold() in name or needle.casefold() in code for needle in needles)
            if legacy_all:
                return True
            group = task["department"]
            return case.section_code.strip() in group["codes"] or case.section_name.strip() in group["names"]
        eligible = [c for c in cases if c.case_type == "O" and c.visit_date and c.visit_date.isoformat() <= task["cutoff"]]
        ambiguous = any(c.case_type == "O" and (not c.visit_date or not legacy_all and not c.section_code and not c.section_name) for c in cases)
        if task["mode"] == "registration":
            keys = {(r["visit_date"], r["section_code"]) for r in member["registrations"] if r["visit_date"] <= today().isoformat()}
            eligible = [c for c in eligible if (c.visit_date.isoformat(), c.section_code) in keys]
        if needles or task["mode"] != "registration" and not legacy_all:
            eligible = [c for c in eligible if same_section(c)]
        if not eligible:
            message = ("索引日期或科別不完整，無法判定" if ambiguous else
                "查無符合科別篩選的掛號當次就診" if task["mode"] == "registration" and needles else
                "查無掛號當次就診" if task["mode"] == "registration" else
                "查無科別含任一關鍵字（" + "、".join(needles) + "）的門診歷史（可能初診）" if keywords is not None else
                f"查無科別含「{keyword}」的門診歷史（可能初診）" if keyword is not None else
                "查無門診歷史（可能初診）" if legacy_all else "查無同科歷史（可能初診）")
            return {**result, "status": "unknown" if ambiguous else "no_visit", "message": message}
        by_day = defaultdict(list)
        for case in {c.identity: c for c in eligible}.values():
            by_day[case.visit_date].append(case)
        settings = self.app.settings.update({"categories": task["categories"]})
        for day in sorted(by_day, reverse=True):
            found_day = False
            for case in by_day[day]:
                state.check_cancel()
                key = case_key(case)
                attempt = {"date": day.isoformat(), "case_no": case.case_no, "section": case.section_name, "record_id": key}
                deleted_after = "" if task.get("base_task_id") and not task["force"] else task["created_at"]
                if self.db.deleted_since(key, deleted_after):
                    result["attempts"].append({**attempt, "status": "deleted"})
                    continue
                try:
                    if key in adopted:
                        result["records"].append(adopted[key])
                        result["attempts"].append({**attempt, "status": "ready"})
                        found_day = True
                        if not repair:
                            self.db.item(task["id"], mrn, {**result, "status": "partial", "processing": True})
                        continue
                    if key in settled:
                        result["attempts"].append(settled[key])
                        continue
                    record = None if task["force"] or getattr(self.app, "resources", None) else self.app.store.library.get_record(key)
                    cache_hit = bool(record and encounter_cache(day.isoformat(), record["updated_at"]))
                    if not cache_hit:
                        if resources := getattr(self.app, "resources", None):
                            acquired = resources.soap(mrn, case, member, force=task["force"])
                            if acquired.value["empty"]:
                                result["attempts"].append({**attempt, "status": "empty", "message": "SOAP 尚無內容"})
                                continue
                            record = acquired.value["record"]
                            cache_hit = acquired.source != "network"
                        else:
                            with self.app.sdk_factory(self.app.settings) as sdk:
                                soap = sdk.records.get_soap(case)
                            if (not isinstance(soap, SoapRecord) or soap.case.identity != case.identity
                                    or soap.case.patient_mrn != mrn):
                                from vghks_sdk import ParseError

                                raise ParseError("SOAP identity mismatch", code="BOT_SOAP_CASE_MISMATCH")
                            if not soap.full_text.strip():
                                result["attempts"].append({**attempt, "status": "empty", "message": "SOAP 尚無內容"})
                                continue
                            record = {"id": key, "mrn": mrn, "name": member.get("name", ""), "sex": member.get("sex", ""),
                                "age": member.get("age", ""), "birthday": member.get("birthday", ""),
                                "birthday_raw": member.get("birthday_raw", ""), "date": day.isoformat(), "section": case.section_name,
                                "section_code": case.section_code, "case_no": case.case_no,
                                "source_mrn": case.mrn, "case_index": case.index, "doctor": case.doctor_name,
                                "doctor_card": case.doctor_card, **soap_snapshot(soap)}
                            if params := visit_detail_params(case.detail_params):
                                record["detail_params"] = params
                            self.app.store.library.save_record(record, self.app.username, task["id"])
                            record = self.app.store.library.get_record(key)
                    record = {k: v for k, v in record.items() if k not in {"versions", "matches", "manual_tags"}}
                    record.update(case=clean(case), cached=cache_hit,
                                  version=digest([record["soap"], record.get("soap_structure")]),
                                  **classification(record, settings))
                    result["records"].append(record)
                    result["attempts"].append({**attempt, "status": "ready"})
                    found_day = True
                    # Checkpoint after each SOAP, including all same-day entries.
                    if not repair:
                        self.db.item(task["id"], mrn, {**result, "status": "partial", "processing": True})
                except (Cancelled, StorageError):
                    raise
                except Exception as exc:
                    if not getattr(self.app.gateway.local, "diagnostic_emitted", False):
                        self.app.diagnostics.failure(exc, task_id=task["id"], mrn=mrn,
                            phase="soap_validation", visit=attempt)
                    if not self.app.gateway.online or should_pause(exc):
                        raise
                    if gaps is not None and retryable(exc):
                        gaps.add(key)
                    message, code = safe_failure(exc)
                    status = failure_status(exc)
                    result["attempts"].append({**attempt, "status": status, "message": "此帳號沒有讀取權限" if status == "forbidden" else message, "code": code})
            if found_day and task["mode"] == "latest":
                break
        failed = any(a["status"] in {"error", "forbidden"} for a in result["attempts"])
        result["status"] = "partial" if failed else "ready" if result["records"] else "missing"
        result["fallback"] = bool(result["records"] and result["records"][0]["date"] < max(by_day).isoformat())
        result["message"] = "較新 SOAP 未取得，顯示上一份可讀病歷" if result["fallback"] else "" if result["records"] else "有就診，但未取得非空 SOAP"
        return result

    def extension(self, task):
        mrn, kind = task["mrn"], task["kind"]
        if kind == "profile":
            if self.app.library_data.cleared(mrn, category="profile", since=task["created_at"]):
                return {"status": "deleted", "mrn": mrn, "message": "本機資料已清除"}
            return self.basic_info(task)
        key = task.get("record_id", mrn)
        cached = self.db.get(kind, key, required=False)
        if kind == "numeric":
            record = self.app.library_record(key)
            if self.db.deleted_since(key, task["created_at"]):
                return {"status": "deleted", "record_id": key}
            valid = bool(cached and encounter_cache(record["date"], cached["updated_at"]))
        else:
            valid = bool(cached and cached.get("registration_schema") == REGISTRATION_SCHEMA
                         and fresh(cached["updated_at"], CACHE.today_seconds))
        if kind == "numeric" and (resources := getattr(self.app, "resources", None)):
            case = record_case(record, mrn)
            acquired = resources.case_numeric(mrn, case, force=task["force"])
            return {"id": key, "mrn": mrn, "record_id": key, "status": "ready", "payload": acquired.value,
                    "cached": acquired.source != "network", "updated_at": acquired.saved_at}
        if valid and not task["force"]:
            return {**cached, "cached": True}
        with self.app.sdk_factory(self.app.settings) as sdk:
            if kind == "numeric":
                case = record_case(record, mrn)
                report = sdk.records.get_numeric_report(case)
                if report.case.identity != case.identity or report.case.patient_mrn != mrn:
                    raise ValueError("數值報告就診不符。")
                payload = clean(report)
            else:
                payload = clean(sdk.patients.get_registration_history(mrn))
                validate_patient(payload, mrn)
        metadata = {"registration_schema": REGISTRATION_SCHEMA, "sdk_version": sdk_version} if kind == "registrations" else {}
        return self.db.save(kind, {"id": key, "mrn": mrn, "record_id": key if kind == "numeric" else "", "status": "ready", "payload": payload, "cached": False, "queried_on": today().isoformat(), **metadata})

    def task(self, key, *, summary=False):
        with self.app.store.library.read_snapshot():
            return self._task(key, summary=summary)

    def _task(self, key, *, summary=False):
        if summary:
            rows = self.db.task_summaries(key=key)
            if not rows:
                raise ValueError("資料不存在於此帳號工作區。")
            task = rows[0]
            value = self.task_progress(task)
            return {**task, "progress": value, "done": value["done"], "total": value["total"]}
        task = self.db.get("task", key)
        if task["kind"] in EARNINGS_KINDS:
            self.app.earnings.check_task_identity(task)
            task.pop("earnings_scope", None)
        items = self.db.items(key)
        value = self.task_progress(task)
        return {**task, "items": items, "progress": value, "done": value["done"], "total": value["total"]}

    def results(self, values):
        with self.app.store.library.read_snapshot():
            return self._results(values)

    def _results(self, values):
        task = self.db.get("task", values.get("id"))
        if task["kind"] != "review":
            raise ValueError("此任務不是病歷檢閱。")
        saved = {p["mrn"]: p for p in self.db.items(task["id"])}
        patients = [self.member_demographics(saved.get(m["mrn"], {**m, "status": "pending", "records": [], "message": "待處理"})) for m in task["members"]]
        manual = self.app.store.library.manual_tags(self.app.settings, mrns=[p["mrn"] for p in patients])
        query, mode, tag = values.get("q", ""), values.get("search_mode", "text"), values.get("tag", "")
        if not isinstance(query, str) or len(query) > 500 or mode not in {"text", "regex"}:
            raise ValueError("搜尋格式不正確。")
        texts, refs = [], []
        for patient in patients:
            patient["manual_tags"] = manual.get(patient["mrn"], [])
            for record in patient.get("records", []):
                texts.append(record["soap"])
                refs.append(record)
        matches = regex_search(query, texts) if query and mode == "regex" else {}
        if query and mode == "text":
            for index, text in enumerate(texts):
                offset = text.casefold().find(query.casefold())
                if offset >= 0:
                    matches[index] = [[offset, offset + len(query)]]
        for index, record in enumerate(refs):
            record["highlights"] = matches.get(index, [])
            record["search_hit"] = not query or index in matches
        counts = defaultdict(int)
        filtered = []
        for patient in patients:
            ids = {t["id"] for t in patient["manual_tags"]} | {m["category"] for r in patient.get("records", []) for m in r.get("matches", [])}
            for tag_id in ids:
                counts[tag_id] += 1
            if tag and tag not in ids:
                continue
            if query and not any(r["search_hit"] for r in patient.get("records", [])):
                continue
            filtered.append(patient)
        return {"task": task, "patients": filtered, "total": len(filtered), "all_total": len(task["members"]), "tag_counts": dict(counts),
                "scope_issue_count": sum(bool(record.get("tag_scope_issues")) for record in refs),
                "incremental": {"new": task.get("new_count", 0), "reused": task.get("reused_count", 0),
                    "pending": sum(m["mrn"] not in saved or bool(saved[m["mrn"]].get("processing"))
                                   for m in task["members"])} if task.get("base_task_id") else None}

    def _note_task(self, values):
        task = self.db.get("task", values.get("task_id"))
        if task["kind"] != "review":
            raise ValueError("此任務不是病歷檢閱。")
        return task

    def _registration_sequence(self, member, *, registrations=None):
        sources = [row for row in member.get("registrations", []) if isinstance(row, dict) and row.get("visit_date")]
        if not sources:
            return ""
        latest = max(row["visit_date"] for row in sources)
        sources = [row for row in sources if row["visit_date"] == latest]
        if len(sources) != 1:
            return ""
        source = sources[0]
        if (source.get("mrn") and source["mrn"] != member["mrn"]) or not source.get("room") or not (
            source.get("section_code") or source.get("section_name")
        ):
            return ""
        if source.get("sequence_no"):
            return str(source["sequence_no"])
        saved = ((registrations.get(member["mrn"]) or {}) if registrations is not None else
                 self.db.get("registrations", member["mrn"], required=False) or {})
        numbers = set()
        history = saved.get("payload")
        if not isinstance(history, list):
            return ""
        for row in history:
            if not isinstance(row, dict):
                continue
            if row.get("mrn") and row["mrn"] != member["mrn"]:
                continue
            if row.get("visit_date") != latest or row.get("room") != source["room"]:
                continue
            source_code, row_code = source.get("section_code"), row.get("section_code")
            if source_code and row_code:
                same_section = source_code == row_code
            else:
                same_section = bool(source.get("section_name") and source["section_name"] == row.get("section_name"))
            if same_section and row.get("sequence_no"):
                numbers.add(str(row["sequence_no"]))
        return next(iter(numbers)) if len(numbers) == 1 else ""

    def read_notes(self, values):
        with self.app.store.library.batch():
            return self._read_notes(values)

    def _read_notes(self, values):
        task = self._note_task(values)
        patients = []
        for member in task["members"]:
            mrn = member["mrn"]
            note = self.db.get("review_note", task["id"] + ":" + mrn, required=False) or {}
            patients.append({"mrn": mrn, "name": member.get("name", ""),
                "sequence_no": self._registration_sequence(member), "text": note.get("text", ""),
                "updated_at": note.get("updated_at", "")})
        return {"task_id": task["id"], "patients": patients}

    def search_notes(self, values):
        mrn = normalize_mrn(values.get("mrn", ""))
        try:
            offset, limit = int(values.get("offset", 0)), int(values.get("limit", 40))
        except (TypeError, ValueError):
            raise ValueError("分頁不正確。") from None
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("分頁不正確。")
        with self.app.store.library.batch() as db:
            query = """FROM bot_documents n JOIN bot_documents t ON t.kind='task'
                AND t.id=substr(n.id,1,instr(n.id,':')-1)
                WHERE n.kind='review_note' AND substr(n.id,instr(n.id,':')+1)=?
                AND json_extract(t.payload,'$.kind')='review'"""
            total = db.execute("SELECT count(*) " + query, (mrn,)).fetchone()[0]
            rows = db.execute("SELECT t.id AS task_id,json_extract(t.payload,'$.name') AS task_name,"
                "json_extract(t.payload,'$.created_at') AS created_at,json_extract(n.payload,'$.text') AS text,"
                "n.updated_at " + query + " ORDER BY n.updated_at DESC,t.id LIMIT ? OFFSET ?",
                (mrn, limit, offset)).fetchall()
        return {"mrn": mrn, "notes": [dict(row) for row in rows], "total": total, "offset": offset, "limit": limit}

    def save_note(self, values):
        task = self._note_task(values)
        mrn = normalize_mrn(values.get("mrn", ""))
        if mrn not in {member["mrn"] for member in task["members"]}:
            raise ValueError("病人不在此檢閱任務中。")
        text = values.get("text")
        if not isinstance(text, str) or len(text) > 2000:
            raise ValueError("備註需為 2,000 字以內的文字。")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        key = task["id"] + ":" + mrn
        if not text.strip():
            self.db.delete("review_note", key)
            return {"task_id": task["id"], "mrn": mrn, "text": "", "updated_at": ""}
        saved = self.db.save("review_note", {"id": key, "text": text})
        return {"task_id": task["id"], "mrn": mrn, "text": saved["text"], "updated_at": saved["updated_at"]}

    def clear_notes(self, values):
        with self.app.root.lock:
            if self.app.root.read_only:
                raise ValueError("目前是唯讀檢閱；請建立可編輯副本後操作。")
            task = self._note_task(values)
            keys = [task["id"] + ":" + member["mrn"] for member in task["members"]]
            cleared = self.db.delete_many("review_note", keys)
            return {"task_id": task["id"], "cleared_count": cleared}

    def reclassify(self, key):
        task = self.db.get("task", key)
        if task["status"] in {"running", "queued"}:
            raise ValueError("請等待目前任務完成，再套用新規則。")
        for patient in self.db.items(key):
            for record in patient.get("records", []):
                record.update(classification(record, self.app.settings))
            self.db.item(key, patient["mrn"], patient)
        self.db.save("task", {**task, "categories": self.app.settings.public()["categories"]})
        return {"ok": True}

    def _cohort_members(self, group):
        return [{**{key: m.get(key, "") for key in ("mrn", "name", "sex", "age", "birthday", "birthday_raw")}, "account_id": self.app.account_id,
                    "accounts": [self.app.username], "source_records": m["source_records"],
                    "source_registrations": m["registrations"], "origins": m["origins"],
                    **({"handoff_sources": copy.deepcopy(m["handoff_sources"])} if "handoff_sources" in m else {})}
                   for m in map(self.member_demographics, group["members"])]

    def cohort(self, values):
        group = self.db.get("set", values.get("set_id"))
        if values.get("module") == "eyeExport":
            if existing := self.app.eye_export.for_set(group):
                return public_document(existing)
        for module in ("retina", "glaucoma", "cataract", "surgery", "eyeExport"):
            pointer = self.db.get("draft", "handoff:" + module, required=False) or {}
            if pointer.get("set_id") == group["id"]:
                try:
                    return public_document(self.app.analysis.store.document("analysis_cohorts", pointer["cohort_id"]))
                except ValueError:
                    break
        members = self._cohort_members(group)
        value = {"id": uuid.uuid4().hex, "name": group["name"], "members": members, "created_at": timestamp(),
                 "source_set": group["id"]}
        self.app.analysis.store.save_document("analysis_cohorts", value)
        return public_document(value)
