"""Application boundary for cohorts, serial analysis jobs and reviewable Sheets writes."""
from __future__ import annotations

import copy
import json
import threading
import uuid
from collections import Counter, deque
from dataclasses import replace
from datetime import date

from .analysis_fetch import (
    AnalysisRepair,
    PatientCollector,
    RunSessions,
    order_identity,
    validate_patient,
)
from .analysis_numeric import MODULES, term_match
from .analysis_store import AnalysisStore, digest, identifier
from .cataract_biometry import CataractBiometry
from .connection_state import should_pause
from .demographics import merge_demographics, without_profile_contacts
from .google_sheets import SheetError, SheetUncertain
from .ophthalmic_orders import SCOPE_KEY, is_eye_visit, order_in_context, patient_visits
from .patient_handoff import public_document
from .report_cache import current_reports, result_complete
from .scanner import Cancelled, ScanState, safe_failure
from .sdk_orders import order_index_complete
from .settings import parse_mrns, timestamp, today
from .sheet_journal import OPD_KEY, confirm, reclaim
from .sheet_plan import fingerprint, verify
from .sheet_schema import HOSPITALS
from .sheet_service import SheetService, account_hospital
from .storage import ACTIVE, StorageError
from .surgery_candidates import FIELD_NAMES, candidates, enrich, followup_candidates
from .tool_policy import ORDER_SCOPE, checked_today


def _cataract_numeric_ready(step):
    """Only SDK-aligned eye headers may bypass the stricter shared cache policy."""
    if not step:
        return False
    assessment = step.get("assessment") or {}
    if assessment.get("issues"):
        return False
    if assessment.get("complete") is not False:
        return True
    # Status polling has the SDK assessment, not the original table. A span
    # mismatch in issues (as opposed to warnings) is never safe to waive.
    warnings = assessment.get("warnings")
    return (assessment.get("availability") == "AVAILABLE" and assessment.get("issues") == []
            and isinstance(warnings, list) and bool(warnings)
            and all(isinstance(item, dict) and item.get("code") == "NUMERIC_HEADER_SPAN_MISMATCH"
                    for item in warnings))


class Analysis:
    def __init__(self, app):
        self.app = app
        self.store = AnalysisStore(app.store.library)
        self.sheets = app.sheets = SheetService(app)
        self.google = self.sheets.google
        self.sheets.receipt_sources.append(self._marker_receipts)
        from .cataract_queue import CataractQueue
        from .glaucoma_queue import GlaucomaQueue

        self.prefetch_lock = threading.Lock()
        self.cataract_queue = CataractQueue(self)
        self.glaucoma_queue = GlaucomaQueue(self)
        self.eye_queues = (self.cataract_queue, self.glaucoma_queue)
        self.biometry = CataractBiometry(self)

    # Compatibility for callers that configure analysis clients in offline tests.
    @property
    def client_factory(self):
        return self.sheets.client_factory

    @client_factory.setter
    def client_factory(self, value):
        self.sheets.client_factory = value

    @client_factory.deleter
    def client_factory(self):
        del self.sheets.client_factory

    @property
    def sheet_lock(self):
        return self.sheets.lock

    @sheet_lock.setter
    def sheet_lock(self, value):
        self.sheets.lock = value

    @property
    def sheet_busy(self):
        return self.sheets.busy

    @sheet_busy.setter
    def sheet_busy(self, value):
        self.sheets.busy = value

    def _marker_receipts(self, spreadsheet_id):
        return [(p, OPD_KEY, [p["id"]], lambda p: self.store.save_document("sheet_previews", p))
                for p in self.store.marker_receipts(spreadsheet_id)]

    def handle(self, path, values):
        routes = {
            "cohorts": self.overview, "cohorts/save": self.save_cohort,
            "cohorts/delete": self.delete_cohort, "start": self.start, "results": self.results,
            "raw": self.raw_data, "cataract/status": self.cataract_status,
            "cataract/queue": self.cataract_queue.handle,
            "glaucoma/queue": self.glaucoma_queue.handle,
            "glaucoma/status": self.glaucoma_queue.status,
            "cataract/biometry": self.biometry.handle,
            "delete": self.delete_data, "google": lambda _: self.google.public(),
            "google/save": self.google.save, "google/remove": lambda _: self.google.remove_key(),
            "google/test": self.test_google,
            "google/sources": self.sheets.connection_sources, "google/copy": self.sheets.copy_connection,
            "surgery/candidates": self.surgery_candidates, "surgery/preview": self.preview,
            "surgery/locations": self.surgery_locations,
            "surgery/drafts": self.surgery_draft,
            "surgery/apply": self.apply, "surgery/check": self.reconcile,
            "surgery/history": self.sheet_history,
        }
        if path not in routes:
            raise ValueError("分析功能不存在。")
        return routes[path](values)

    def overview(self, values):
        summary = str(values.get("summary", "")) == "1"
        runs = self.store.run_summaries(values.get("cohort_id")) if summary else self.store.documents("analysis_runs", cohort_id=values.get("cohort_id"))
        for run in runs:
            if "members" in run:
                run["members"] = [without_profile_contacts(member) for member in run["members"]]
            state = self.app.states.get(run["id"])
            if state is not None and run["status"] in ACTIVE:
                live = state.snapshot(detail=False)
                run.update({k: live[k] for k in ("status", "message", "counts")})
        cohorts = self.store.documents("analysis_cohorts")
        with self.store.library.read_snapshot():
            for cohort in cohorts:
                cohort["members"] = [self.member_demographics(m) for m in cohort["members"]]
        return {"cohorts": public_document(cohorts), "modules": MODULES,
                "runs": public_document(runs), "google": self.google.public()}

    def label_history(self, rows):
        analyses = [row for row in rows if row.get("kind") == "analysis"]
        if not analyses:
            return
        # Legacy run journals did not store the selected modules. Read only
        # the module column once, rather than loading each patient's results.
        missing = {row["id"] for row in analyses if not row.get("modules")}
        modules = {}
        if missing:
            with self.store.library.connect() as db:
                modules = {row[0]: json.loads(row[1] or "[]") for row in db.execute(
                    "SELECT id,json_extract(payload,'$.options.modules') FROM analysis_runs") if row[0] in missing}
        for row in analyses:
            selected = row.get("modules") or modules.get(row["id"], [])
            if not isinstance(selected, list):
                selected = []
            row["modules"] = [key for key in selected if key in MODULES]
            row["analysis_name"] = "／".join(MODULES[key]["name"] for key in row["modules"]) or "歷年檢查分析（模組未記錄）"

    def resolve_members(self, values):
        grouped = {}

        def add(mrn, name, usernames, record_ids=(), selected="", registration=None, demographics=None):
            item = grouped.setdefault(mrn, {"mrn": mrn, "name": name, "accounts": [],
                                           "source_records": [], "source_registrations": [], "account_id": selected})
            item["accounts"] = sorted(set(item["accounts"]) | set(usernames))
            item["source_records"] = sorted(set(item["source_records"]) | set(record_ids))
            if registration and registration not in item["source_registrations"]:
                item["source_registrations"].append(registration)
            if not item["account_id"]:
                item["account_id"] = next((a.id for a in self.app.accounts.values()
                                          if a.username in item["accounts"]), "")
            if demographics:
                item.update(merge_demographics(item, item, demographics))

        if values.get("source") == "library":
            if values.get("all"):
                records = self.app.store.library.search(values.get("filters", {}), self.app.settings,
                                                        all_results=True)["records"]
            else:
                ids = values.get("record_ids", [])
                if not isinstance(ids, list) or len(ids) > 20000:
                    raise ValueError("勾選病歷格式不正確。")
                records = [self.app.store.library.get_record(key) for key in dict.fromkeys(ids)]
                if any(r is None for r in records):
                    raise ValueError("部分病歷已刪除，請重新選取。")
            for record in records:
                add(record["mrn"], record.get("name", ""), record.get("accounts", []), [record["id"]], demographics=record)
        elif values.get("source") == "list":
            account = self.app._account(values.get("account_id"))
            refs = values.get("rows", [])
            if not isinstance(refs, list) or len(refs) > 20000:
                raise ValueError("門診清單格式不正確。")
            for ref in refs:
                if not isinstance(ref, dict):
                    raise ValueError("門診選取格式不正確。")
                day = ref.get("day", "")
                cached = self.app.store.library.cached_list(account.username, day, allow_stale=True)
                from .clinical_identity import classify_opd_registration
                from .library import registration_id
                from .workflow import patient_model

                row = next((r for r in (cached or {}).get("rows", []) if registration_id(r) == ref.get("id")), None)
                if not row or classify_opd_registration(patient_model(row), doctor_card=account.username) != "DEDICATED":
                    raise ValueError("門診清單已變更或病人不屬於所選帳號，請重新載入。")
                add(row["mrn"], row.get("name", ""), [account.username], selected=account.id,
                    registration={"account": account.username, "day": day, "id": ref["id"]}, demographics=row)
        elif values.get("source") == "manual":
            account = self.app._account(values.get("account_id"))
            for mrn in parse_mrns(values.get("mrns")):
                records = self.app.store.library.search({"mrn": mrn}, self.app.settings, all_results=True)["records"]
                add(mrn, next((r["name"] for r in records if r.get("name")), ""),
                    {a for r in records for a in r.get("accounts", [])}, [r["id"] for r in records], account.id)
                grouped[mrn]["origin"] = "manual"
        elif values.get("source") == "tags":
            records = self.app.store.library.tag_patients(values.get("filters", {}), self.app.settings,
                                                           all_results=True)["patients"]
            if not values.get("all"):
                ids = parse_mrns(values.get("mrns"), limit=20000)
                if set(ids) - {r["mrn"] for r in records}:
                    raise ValueError("tag 群組已變更，請重新選取病人。")
                records = [r for r in records if r["mrn"] in set(ids)]
            for record in records:
                add(record["mrn"], record["name"], record["accounts"], record["source_records"])
                grouped[record["mrn"]]["origin"] = "tags"
        else:
            raise ValueError("請輸入病歷號，或從門診清單、病歷資料庫選取病人。")
        if not grouped:
            raise ValueError("請至少選取一位病人。")
        return [self.member_demographics(m) for m in grouped.values()]

    def test_google(self, _):
        client = self.client_factory()
        try:
            return client.connection_info()
        finally:
            client.close()

    def save_cohort(self, values):
        with self.app.lock:
            self.app._available()
            name = values.get("name", "").strip()
            if not name or len(name) > 100:
                raise ValueError("分析清單名稱需為 1–100 字。")
            previous = {}
            if values.get("id"):
                cohort = self.store.document("analysis_cohorts", values["id"])
                previous = {member["mrn"]: member.get("account_id") for member in cohort["members"]}
                assignments = values.get("assignments", {})
                if not isinstance(assignments, dict):
                    raise ValueError("抓取帳號格式不正確。")
                removed = values.get("remove_mrns", [])
                cohort["members"] = [m for m in cohort["members"] if m["mrn"] not in removed]
                if not cohort["members"]:
                    raise ValueError("分析清單至少需保留一位病人。")
                for member in cohort["members"]:
                    key = assignments.get(member["mrn"], member["account_id"])
                    if key and key not in self.app.accounts:
                        raise ValueError("所選抓取帳號已刪除。")
                    member["account_id"] = key
            else:
                cohort = {"id": uuid.uuid4().hex, "members": self.resolve_members(values),
                          "created_at": timestamp(), "selection": values.get("filters", {})}
                if values.get("account_id") and values.get("source") == "tags":
                    account = self.app._account(values["account_id"])
                    for member in cohort["members"]:
                        member["account_id"] = account.id
            cohort.update(name=name, updated_at=timestamp(),
                          members=[without_profile_contacts(member) for member in cohort["members"]])
            assignments = {member["mrn"]: member["account_id"] for member in cohort["members"]}
            revoked = {mrn for mrn, account in previous.items() if mrn not in assignments or assignments[mrn] != account}
            if revoked:
                self.glaucoma_queue.check_removal(cohort["id"], revoked)
                if hasattr(self.app, "eye_export"):
                    self.app.eye_export.check_removal(cohort_id=cohort["id"])
            saved = self.store.save_document("analysis_cohorts", cohort)
            if revoked:
                self.biometry.invalidate(mrns=revoked, cohort=saved["id"])
                if hasattr(self.app, "glaucoma_capture"):
                    self.app.glaucoma_capture.invalidate(mrns=revoked, cohort=saved["id"])
        if revoked and hasattr(self.app, "retina"):
            for mrn in revoked:
                self.app.retina.capture.stop(saved["id"], mrn)
        return public_document(saved)

    def delete_cohort(self, values):
        key = identifier(values.get("id"))
        with self.cataract_queue.condition, self.glaucoma_queue.condition, self.app.lock:
            if hasattr(self.app, "eye_export"):
                self.app.eye_export.check_removal(cohort_id=key)
            if any(r.get("cohort_id") == key and r.get("status") in ACTIVE for r in self.store.documents("analysis_runs")):
                raise ValueError("請先停止此清單的分析。")
            for queue in self.eye_queues:
                queue.discard(key)
            self.biometry.invalidate(cohort=key)
            if hasattr(self.app, "glaucoma_capture"):
                self.app.glaucoma_capture.invalidate(cohort=key)
            with self.store.library.connect() as db:
                db.execute("DELETE FROM analysis_cohorts WHERE id=?", (key,))
        if hasattr(self.app, "retina"):
            self.app.retina.capture.stop(key)
        return {"ok": True}

    @staticmethod
    def options(values):
        modules = values.get("modules", [])
        if not isinstance(modules, list) or not modules or any(m not in MODULES for m in modules):
            raise ValueError("請選擇分析模組。")
        result = {"modules": list(dict.fromkeys(modules))}
        if "glaucoma" in result["modules"] and len(result["modules"]) != 1:
            raise ValueError("青光眼分析需獨立執行。")
        for key in ("start", "end"):
            value = values.get(key, "")
            if not isinstance(value, str):
                raise ValueError("分析日期格式不正確。")
            if value:
                day = date.fromisoformat(value)
                if not date(1912, 1, 1) <= day <= today():
                    raise ValueError("檢查分析日期需介於 1912 年與今天。")
            result[key] = value
        if result["start"] and result["end"] and result["end"] < result["start"]:
            raise ValueError("結束日期不可早於開始日期。")
        for key in ("refresh", "force"):
            if type(values.get(key, False)) is not bool:
                raise ValueError("更新選項不正確。")
            result[key] = values.get(key, False)
        if "mrn" in values:
            mrn = values["mrn"]
            if result["modules"] not in (["cataract"], ["glaucoma"]) or not isinstance(mrn, str) or not mrn.strip():
                raise ValueError("請在白內障術前分析或青光眼分析指定單一病人。")
            result["mrn"] = mrn.strip()
        return result

    def start(self, values, *, enqueue=True):
        if enqueue:
            with self.cataract_queue.condition, self.glaucoma_queue.condition, self.app.lock, self.app.task_manager.admission():
                return self._start(values, enqueue=enqueue)
        return self._start(values, enqueue=enqueue)

    def _start(self, values, *, enqueue=True):
        with self.app.lock:
            self.app._available()
            if values.get("resume"):
                original = self.store.document("analysis_runs", values["resume"])
                if original["status"] in ACTIVE:
                    raise ValueError("此分析仍在執行。")
                cohort = {"id": original["cohort_id"], "name": original["name"],
                          "members": original["members"]}
                current = next((c for c in self.store.documents("analysis_cohorts")
                                if c["id"] == original["cohort_id"]), None)
                if current:
                    assignments = {m["mrn"]: m["account_id"] for m in current["members"]}
                    for member in cohort["members"]:
                        member["account_id"] = assignments.get(member["mrn"], member["account_id"])
                options = {**original["options"], "refresh": False, "force": False}
            else:
                cohort = self.store.document("analysis_cohorts", values.get("cohort_id"))
                options = self.options(values)
                if options.get("mrn"):
                    cohort = {**cohort, "members": [member for member in cohort["members"]
                                                   if member["mrn"] == options["mrn"]]}
                    if not cohort["members"]:
                        raise ValueError("病人不在此分析清單。")
                    if (getattr(self.app, "account_id", None)
                            and cohort["members"][0]["account_id"] != self.app.account_id):
                        raise ValueError("此病人未指定給目前登入帳號。")
            if options["modules"] == ["glaucoma"]:
                if not self.glaucoma_queue.online() or not options.get("mrn"):
                    raise ValueError("請從目前帳號的青光眼分析清單指定病人。")
            if options.get("mrn") and getattr(self.app, "account_id", None):
                # A resumed task is never proof that a member is still assigned.
                member = self.cohort_member({"cohort_id": cohort["id"], "mrn": options["mrn"]})
                if member.get("account_id") != self.app.account_id:
                    raise ValueError("此病人未指定給目前登入帳號。")
                cohort = {**cohort, "members": [member]}
            settings = {}
            for member in cohort["members"]:
                account = self.app._account(member.get("account_id"))
                settings[account.id] = replace(self.app.settings, username=account.username,
                                              password=account.password)
            run_id = uuid.uuid4().hex
            state = ScanState(today(), today(), id=run_id, kind="analysis", account=cohort["name"],
                              account_label="", account_id="", status="queued", stage="queued",
                              categories=[], message="等待分析…", cohort_id=cohort["id"],
                              modules=options["modules"],
                              name="／".join(MODULES[key]["name"] for key in options["modules"]),
                              analysis_background=not enqueue)
            state.data["counts"].update(patients_total=len(cohort["members"]), analysis_cached=0, analysis_fetched=0)
            state.journal = self.app.store.create(state.snapshot(detail=False))
            run = {"id": run_id, "cohort_id": cohort["id"], "name": cohort["name"],
                   "members": [without_profile_contacts(member) for member in cohort["members"]],
                   "options": options, "created_at": timestamp(), "status": "queued", "message": "等待分析…",
                   "counts": state.data["counts"], "issues": [], "resume_of": values.get("resume", "")}
            self.store.save_document("analysis_runs", run)
            self.app.states[run_id] = state
            self.app.idle.clear()
            source = {"analysis": run, "settings": settings}
            if not enqueue:
                return state, self.app.settings, source
            if options.get("mrn"):
                queue = self.glaucoma_queue if options["modules"] == ["glaucoma"] else self.cataract_queue
                queue.invalidate(options["mrn"])
            self.app.queue.put((state, self.app.settings, source))
            return {"run_ids": [run_id]}

    def execute(self, state, source):
        # Wait only for an in-flight prefetch read to reach its checkpoint.
        # A queued manual analysis blocks new prefetch segments at admission.
        with self.prefetch_lock:
            self._execute(state, source)

    def _execute(self, state, source):
        run = source["analysis"]
        state.update(status="running", stage="analysis", message="正在整理分析資料…")
        sessions = RunSessions(self.app.sdk_factory, state)
        try:
            remaining = deque((member, None) for member in run["members"])
            while remaining:
                state.check_cancel()
                member, retry = remaining.popleft()
                collector = retry or PatientCollector(
                    self.store, state, member, source["settings"][member["account_id"]],
                    self.app.sdk_factory,
                    {**run["options"], "lazy_cataract_orders":
                     run["options"]["modules"] == ["cataract"] and hasattr(self.app, "review")
                     and not run["options"].get("mrn")},
                    sessions, getattr(self.app, "review", None))
                try:
                    collector.run()
                except AnalysisRepair:
                    remaining.append((member, collector))
                    state.update(message="部分讀取暫時失敗，將於本批末尾補查。")
                    continue
                except (Cancelled, StorageError):
                    raise
                except Exception as exc:
                    if should_pause(exc):
                        raise
                    message, code = safe_failure(exc)
                    state.issue("病人分析", message, code=code, mrn=member["mrn"])
                state.count(patients_done=1)
                self.finish(state)
        finally:
            sessions.close()
        state.check_cancel()
        state.update(status="partial" if state.data["counts"]["errors"] else "completed",
                     stage="done", message="分析完成；資料已保存。" if not state.data["counts"]["errors"]
                     else "部分查詢未完成；已保存資料可先檢閱，請查看 DEBUG 後續跑補抓。")

    def finish(self, state):
        if state.data.get("kind") != "analysis":
            return
        run = self.store.document("analysis_runs", state.data["id"])
        run.update({k: copy.deepcopy(state.data[k]) for k in ("status", "message", "counts", "issues")})
        self.store.save_document("analysis_runs", run)

    def cohort_member(self, values):
        cohort = self.store.document("analysis_cohorts", values.get("cohort_id"))
        member = next((m for m in cohort["members"] if m["mrn"] == values.get("mrn")), None)
        if not member:
            raise ValueError("病人不在此分析清單。")
        return member

    def member(self, values):
        return public_document(self.member_demographics(self.cohort_member(values)))

    def member_demographics(self, member):
        review = getattr(self.app, "review", None)
        return review.member_demographics(member) if review else merge_demographics(member)

    def cataract_status(self, values):
        # Queue locks are acquired before the library transaction, matching the
        # scheduler's lock order. The summary never reads SOAP version payloads.
        queue = self.cataract_queue.snapshot(values.get("cohort_id"))
        with self.store.library.read_snapshot():
            return self._cataract_status(values, queue)

    def _cataract_status(self, values, queue):
        cohort = self.store.document("analysis_cohorts", values.get("cohort_id"))
        runs = [run for run in self.store.run_summaries(cohort["id"])
                if run["options"]["modules"] == ["cataract"]]
        with self.store.status_cache(member["mrn"] for member in cohort["members"]):
            return self._cataract_members_status(cohort, runs, queue)

    def _cataract_members_status(self, cohort, runs, queue):
        members = []
        online = self.cataract_queue.online() and not getattr(getattr(self.app, "root", None), "read_only", False)
        for member in cohort["members"]:
            mrn = member["mrn"]
            soap = self.store.step(mrn, "cataract-soap")
            soap_status = soap["payload"].get("status") if soap else "pending"
            soap_record = None
            if soap_status == "ready":
                soap_record = True if self.store.record_exists(mrn, soap["payload"].get("record_id")) else None
            visits = self.store.step(mrn, "visits")
            scope = self.store.step(mrn, SCOPE_KEY)
            history = self.store.step(mrn, "orders-history:*")
            legacy = bool(scope and scope["payload"].get("scope") != ORDER_SCOPE)
            if scope:
                indexed = (not legacy and order_index_complete(history) and visits is not None
                           and scope["payload"].get("complete")
                           and scope["payload"].get("visit_signature") == digest(visits["payload"]))
            else:
                indexed = order_index_complete(history) and order_index_complete(self.store.step(mrn, "orders-history:OR"))
            numeric = self.store.step(mrn, "numeric-history")
            coverage = self.store.step(mrn, "coverage")
            pending = []
            if visits is None:
                pending.append("就診清單")
            elif not indexed:
                pending.append("歷年醫囑索引")
            if not _cataract_numeric_ready(numeric):
                pending.append("歷年數值")
            if coverage and coverage["payload"].get("numeric_cases_complete") is False:
                pending.append("單次數值")
            if soap_status not in {"ready", "missing", "no_visit"} or (soap_status == "ready" and not soap_record):
                pending.append("眼科 SOAP")
            orders = self.cataract_orders(mrn) if not pending else []
            if any(not order["report_complete"] for order in orders):
                pending.append("檢查報告或附件")
            if not pending and online and not checked_today((scope or history)["saved_at"]):
                pending.append("今日歷年資料")
            ready = not pending
            related = [run for run in runs if mrn in run["member_mrns"]]
            active = next((run for run in related if run["status"] in ACTIVE), None)
            cleared = self.store.cleared(mrn)
            latest = next((run for run in related if run["options"].get("mrn") == mrn), None)
            attempted = bool(latest and not legacy and checked_today(latest.get("created_at")))
            resumable = (latest and not ready and not cleared and not active
                         and latest["status"] in {"paused", "partial", "failed", "cancelled", "interrupted"})
            members.append({"mrn": mrn, "ready": ready, "attempted": cleared or attempted,
                            "pending_items": pending,
                            "cache_cleared": cleared and not ready,
                            "active_run_id": active["id"] if active else "",
                            "resume_run_id": latest["id"] if resumable else "",
                            "orders_total": len(orders),
                            "orders_complete": sum(order["report_complete"] for order in orders),
                            "soap_status": soap_status,
                            "data_revision": self.store.patient_revision(mrn)})
        current = next((run for run in runs if run["status"] in ACTIVE), None)
        return {"members": members, "ready": all(row["ready"] for row in members),
                "active_run_id": current["id"] if current else "",
                "resume_run_id": "", "queue": queue}

    def cataract_orders(self, mrn, start="", end=""):
        with self.store.library.batch():
            return self._cataract_orders(mrn, start, end)

    def cataract_sources(self, mrn):
        history = self.app.review.history
        visit_step = self.store.step(mrn, "visits")
        visits = visit_step["payload"] if visit_step else history._visits(mrn)[0] or []
        scope = self.store.step(mrn, SCOPE_KEY)
        categories, case_keys = ("*", "OR"), None
        if scope:
            # A partial history can still supply individually verified reports.
            categories = ("*",)
            case_keys = set(scope["payload"]["case_keys"]) if "case_keys" in scope["payload"] else None
        sources = history._order_sources(mrn, visits=visits, categories=categories, case_keys=case_keys)
        if getattr(self.app, "eye_offline", False):
            # Extended ZIPs also contain other clinics and admissions. Only
            # unambiguous eye outpatient encounters feed this portable view.
            contexts = {}
            for case in patient_visits(visits, mrn):
                if case.get("case_type") == "O":
                    for source in {case["mrn"], mrn}:
                        contexts.setdefault((source, "O", case["case_no"]), set()).add(is_eye_visit(case))
            allowed = {key for key, flags in contexts.items() if flags == {True}}
            sources = [order for order in sources if order_in_context(order, allowed)]
        return [order for order in sources if any(term_match(order.get("name", ""), term)
                                                  for term in MODULES["cataract"]["orders"])], visits

    def _cataract_orders(self, mrn, start="", end=""):
        history = self.app.review.history
        available_assets = {}

        def available(sha):
            if not isinstance(sha, str):
                return False
            if sha not in available_assets:
                try:
                    self.store.asset(sha)
                    available_assets[sha] = True
                except ValueError:
                    available_assets[sha] = False
            return available_assets[sha]

        sources, visits = self.cataract_sources(mrn)
        allowed = history._allowed_mrns(mrn, visits=visits)
        groups = {}
        for order in sources:
            if not isinstance(order, dict) or order.get("mrn") not in allowed:
                continue
            groups.setdefault(order_identity(order), []).append(order)
        rows = []
        keys = [prefix + key for key in groups for prefix in ("history-order:", "collected-order:")]
        saved_steps = self.store.steps_for(mrn, keys)
        for order in history._public_orders(groups):
            if order["date"] and ((start and order["date"] < start)
                                  or (end and order["date"] > end)):
                continue
            saved_history, saved_collected = current_reports(saved_steps, order["id"], groups[order["id"]])
            def complete(step):
                return bool(step and result_complete(step["payload"], self.store, asset_available=available))

            saved = next((step for step in (saved_history, saved_collected) if complete(step)),
                         saved_collected or saved_history)
            payload = saved["payload"] if saved else {}
            assets = payload.get("assets") or []
            assets_ready = bool(saved and complete(saved))
            attachments = []
            seen = set()
            for asset in assets:
                if not isinstance(asset, dict) or not asset.get("digest") or not asset.get("mime") or asset["digest"] in seen:
                    continue
                seen.add(asset["digest"])
                attachments.append({"digest": asset["digest"], "mime": asset["mime"],
                                    "size": asset.get("size", 0), "name": f"檔案 {len(attachments) + 1}",
                                    "available": available(asset["digest"])})
            rows.append({**order, "exams": [term for term in MODULES["cataract"]["orders"]
                                           if term_match(order["name"], term)],
                         "execution_status": order["status"], "status": payload.get("status", "indexed"),
                         "report_loaded": bool(saved),
                         "report_complete": assets_ready,
                         "asset_count": len(attachments), "attachments": attachments,
                         "saved_at": saved["saved_at"] if saved else ""})
        return rows

    def cataract_soap(self, mrn):
        marker = self.store.step(mrn, "cataract-soap")
        record = None
        if marker and marker["payload"].get("record_id"):
            record = self.store.library.get_record(marker["payload"]["record_id"], include_versions=False)
        elif not marker:
            cached = next((row for row in self.store.records(mrn)
                           if "眼科" in (row.get("section", "") + " " + row.get("section_code", ""))), None)
            record = self.store.library.get_record(cached["id"], include_versions=False) if cached else None
        if record and record["mrn"] == mrn:
            keys = ("id", "mrn", "name", "date", "section", "case_no", "soap", "soap_structure")
            return {"status": marker["payload"]["status"] if marker else "cached",
                    "record": {key: record.get(key) for key in keys}, "updated_at": record["updated_at"]}
        return {"status": marker["payload"].get("status", "pending") if marker else "pending",
                "record": None, "updated_at": ""}

    def results(self, values):
        with self.store.library.batch():
            return self._results(values)

    def _results(self, values):
        member = self.member(values)
        module = values.get("module", "retina")
        if module not in MODULES or module == "glaucoma":
            raise ValueError("分析模組不正確。")
        start, end = values.get("start", ""), values.get("end", "")
        self.options({"modules": [module], "start": start, "end": end})
        steps = self.store.steps(member["mrn"])
        numeric_rows = []
        saved = {step["key"]: step for step in steps if step["kind"] == "numeric"}
        # An extended portable chart also contains non-eye encounters. Keep
        # all-department history, but verify each single-visit source below.
        offline = getattr(self.app, "eye_offline", False)
        numeric_steps = {k: v for k, v in saved.items() if k == "numeric-history"} if offline else saved
        history = getattr(getattr(self.app, "review", None), "history", None)
        if history and (module == "cataract" or offline):
            for source, _, _, acquired in history.saved_eye_numeric_cases(member["mrn"], saved):
                # Older review versions persisted a single-visit document only.
                if source not in numeric_steps:
                    numeric_steps[source] = saved.get(source) or {
                        "key": source, "mrn": member["mrn"], "payload": acquired.value, "saved_at": acquired.saved_at}
        # A table row repeated in a history and a case view is the same source
        # observation; preserve the greatest multiplicity within any one source.
        seen_counts = Counter()
        for step in sorted(numeric_steps.values(),
                           key=lambda s: (s["key"] != "numeric-history", s["key"])):
            local_counts = Counter()
            writable = not getattr(getattr(self.app, "root", None), "read_only", False)
            for row in self.store.numeric_rows(step, persist=writable and "account" in step):
                key = digest([row["title"], row["headers"], row["values"], row["date"]])
                local_counts[key] += 1
                if local_counts[key] <= seen_counts[key]:
                    continue
                if not any(exam in MODULES[module]["numeric"] for exam in row["exams"]):
                    continue
                if row["date"] and ((start and row["date"] < start) or (end and row["date"] > end)):
                    continue
                row["cells"] = [c for c in row["cells"] if c["exam"] in MODULES[module]["numeric"]]
                row["measurements"] = [m for m in row.get("measurements", [])
                                       if m["exam"] in MODULES[module]["numeric"]]
                numeric_rows.append(row)
            seen_counts |= local_counts
        coverage = next((s["payload"] for s in steps if s["kind"] == "coverage"), None)
        if module == "cataract" and history:
            orders = self.cataract_orders(member["mrn"], start, end)
        else:
            orders = []
            visits = next((s["payload"] for s in steps if s["key"] == "visits"), [])
            contexts = {(raw["mrn"], raw.get("case_type"), raw["case_no"]) for raw in visits if raw.get("case_no")
                        and (raw.get("lookup_mrn") or raw.get("mrn")) == member["mrn"]}
            for step in steps:
                row = step["payload"]
                if step["kind"] != "order" or not any(term_match(row["name"], t) for t in MODULES[module]["orders"]):
                    continue
                if row["date"] and ((start and row["date"] < start) or (end and row["date"] > end)):
                    continue
                order = row.get("order")
                if not order_in_context(order, contexts, history_mrn=member["mrn"]):
                    continue
                try:
                    validate_patient(order, order["mrn"])
                except (TypeError, ValueError):
                    continue
                orders.append({**row, "saved_at": step["saved_at"],
                               "exams": [t for t in MODULES[module]["orders"] if term_match(row["name"], t)]})
        return {"member": member, "module": module, "numeric": sorted(numeric_rows, key=lambda r: (r["date"], r["id"])),
                "orders": sorted(orders, key=lambda r: (r["date"], r["id"]), reverse=module == "cataract"),
                "latest_soap": self.cataract_soap(member["mrn"]) if module == "cataract" else None,
                "coverage": coverage,
                "data_revision": self.store.patient_revision(member["mrn"]) if module == "cataract" else "",
                "updated_at": max((s["saved_at"] for s in steps), default="")}

    def raw_data(self, values):
        member = self.member(values)
        return {"member": member, **self.store.raw_data(member["mrn"])}

    def delete_data(self, values):
        with self.app.lock:
            if not self.app.idle.is_set() or self.sheet_busy:
                raise ValueError("請先等待或停止目前作業，再刪除分析資料。")
            member = self.member(values)
            return self.app.library_data.delete({"mrns": [member["mrn"]],
                "categories": ["numeric", "orders", "scans", "visits", "analysis"]}, compatibility=True)

    def surgery_candidates(self, values):
        cohort = self.store.document("analysis_cohorts", values.get("cohort_id"))
        hospital = account_hospital(self.app)
        result = []
        for member in cohort["members"]:
            records = self.candidate_records(member)
            rows = enrich(candidates(records, structured_only=bool(member.get("handoff_sources")), default_hospital=hospital),
                          self.store.steps(member["mrn"]))
            rows.extend(followup_candidates(records, self.app.settings, default_hospital=hospital))
            versions = {r["id"]: digest([r.get("soap"), r.get("soap_structure")])
                        for r in records}
            for row in rows:
                row["source_stale"] = any(
                    (current := self.store.library.get_record(s["record_id"])) is None
                    or versions.get(s["record_id"]) != digest([current.get("soap"), current.get("soap_structure")])
                    for s in row["sources"])
                for source in row["sources"]:
                    source["version"] = versions.get(source["record_id"], "")
            result.extend(rows)
        result.extend(self.store.documents("surgery_drafts", cohort_id=cohort["id"]))
        return {"candidates": result, "fields": FIELD_NAMES, "google": self.google.public(), "default_hospital": hospital}

    def surgery_locations(self, _):
        from .sheet_identity import MONTH_PATTERN
        from .sheet_plan import entries, row_label
        from .sheet_sync_core import SheetSyncCore

        def read(client):
            blocks = []
            for sheet in SheetSyncCore.read(client)["sheets"]:
                if not MONTH_PATTERN.fullmatch(sheet["properties"]["title"]):
                    continue
                for entry in entries(sheet):
                    if entry["kind"] != "day" or not entry["date"] or not entry["hospital"]:
                        continue
                    ref = row_label(sheet, entry["index"])
                    blocks.append({"date": entry["date"], "hospital": entry["hospital"],
                                   "block_sync_id": entry["sync_id"] or "ref:" + ref,
                                   "ref": ref, "label": f"{entry['date']} {entry['hospital']} · {ref}"})
            return {"blocks": blocks}
        return self.sheet_operation(read)

    def candidate_records(self, member):
        if "handoff_sources" in member:
            latest = {}
            for source in member["handoff_sources"]:
                record = source.get("record")
                if record and record.get("mrn") == member["mrn"]:
                    latest[record["id"]] = copy.deepcopy(record)
            return list(latest.values())
        records = self.store.records(member["mrn"])
        selected = member.get("source_records", [])
        return [r for r in records if r["id"] in selected] if selected else records

    def surgery_draft(self, values):
        member = self.member(values)
        fields_ = {key: "" for key in FIELD_NAMES}
        fields_.update(mrn=member["mrn"], name=member.get("name", ""), hospital=account_hospital(self.app))
        row = {"id": uuid.uuid4().hex, "cohort_id": values["cohort_id"],
               "manual": True, "fields": fields_, "sources": [], "evidence": {},
               "differences": {}, "ambiguities": {}, "schedules": [],
               "cancelled_hint": False, "date_conflict": False, "created_at": timestamp()}
        self.store.save_document("surgery_drafts", row)
        return {"candidate": row, "candidates": self.surgery_candidates(values)["candidates"]}

    def proposals(self, values):
        offered = {c["id"]: c for c in self.surgery_candidates(values)["candidates"]}
        supplied = values.get("proposals", [])
        if not isinstance(supplied, list) or not 1 <= len(supplied) <= 200:
            raise ValueError("每次請選擇 1–200 筆刀表項目預覽。")
        result = []
        for proposal in supplied:
            row = offered.get(proposal.get("id")) if isinstance(proposal, dict) else None
            if not row:
                raise ValueError("刀表項目來源已變更或刪除，請重新載入。")
            if row.get("source_stale"):
                raise ValueError("轉送來源 SOAP 版本已變更或刪除，請重新檢閱並轉送。")
            if row.get("kind") == "fu":
                updates = proposal.get("fields", {})
                if (not isinstance(updates, dict) or set(updates) - set(row["fields"])
                        or any(value != row["fields"][key] for key, value in updates.items() if key != "hospital")
                        or proposal.get("clear_fields") or proposal.get("destination")
                        or proposal.get("target") or proposal.get("new_event")):
                    raise ValueError("FU 只新增病歷號、姓名、院區與 FU 分類；只有院區可在預覽前修改。")
                fields_ = {**row["fields"], **updates}
                if not isinstance(fields_["hospital"], str) or fields_["hospital"] not in HOSPITALS:
                    raise ValueError("請選擇 FU 院區：高榮或聯醫。")
                result.append({"id": row["id"], "kind": "fu", "fields": fields_,
                               "selected_fields": list(row["fields"]), "clear_fields": [],
                               "source_records": [s["record_id"] for s in row["sources"]],
                               "source_versions": [{"record_id": s["record_id"], "version": s["version"]}
                                                   for s in row["sources"]],
                               "source_bindings": [{"record_id": s["record_id"], "source_version": s["version"]}
                                                   for s in row["sources"]], "manual_draft_id": ""})
                continue
            if row["cancelled_hint"] and not proposal.get("reviewed"):
                raise ValueError("含取消文字的手術需先勾選「已核對來源」。")
            if row["date_conflict"] and not proposal.get("reviewed"):
                raise ValueError("SOAP 與院內排程日期不同，請核對後勾選「已核對來源」。")
            updates = proposal.get("fields", {})
            if not isinstance(updates, dict) or set(updates) - set(FIELD_NAMES):
                raise ValueError("手術欄位格式不正確。")
            fields_ = {**row["fields"], **updates}
            if any(not isinstance(v, str) or len(v) > 4000 or "\x00" in v for v in fields_.values()):
                raise ValueError("手術欄位內容不正確或過長。")
            if fields_["mrn"] != row["fields"]["mrn"]:
                raise ValueError("不可修改來源病歷號。")
            if fields_["hospital"] not in HOSPITALS:
                raise ValueError("請選擇手術院區：高榮或聯醫。")
            if not fields_["date"] or not fields_["procedure"] or fields_["side"] not in {"OD", "OS", "OU"}:
                raise ValueError("請填妥刀日、側別與術式。")
            date.fromisoformat(fields_["date"])
            selected = proposal.get("selected_fields", list(FIELD_NAMES))
            clear = proposal.get("clear_fields", [])
            if not isinstance(selected, list) or not isinstance(clear, list) or set(selected + clear) - set(FIELD_NAMES):
                raise ValueError("勾選欄位不正確。")
            result.append({**proposal, "fields": fields_, "selected_fields": selected, "clear_fields": clear,
                           "hospital_default": row.get("hospital_default", False),
                           "source_fields": copy.deepcopy(row["fields"]),
                           "source_records": [s["record_id"] for s in row["sources"]],
                           "source_versions": [{"record_id": s["record_id"], "version": s.get("version", "")}
                                               for s in row["sources"]],
                           "source_bindings": [{k: s[k] for k in ("record_id", "field", "source_key", "block_count", "ordinal", "block_hash", "event_hash", "source_version") if k in s}
                                               for s in row["sources"]],
                           "manual_draft_id": row["id"] if row.get("manual") else ""})
        return result

    def source_digest(self, mrns):
        return digest({mrn: self.store.records(mrn) for mrn in mrns})

    def scoped_digest(self, scope):
        if not scope:
            return ""
        records = {}
        for key in scope.get("records", []):
            record = self.store.library.get_record(key)
            records[key] = digest([record.get("soap"), record.get("soap_structure")]) if record else None
        drafts = {key: self.store.document("surgery_drafts", key) for key in scope.get("drafts", [])}
        return digest({"records": records, "drafts": drafts})

    @staticmethod
    def public_preview(preview):
        return {k: v for k, v in preview.items() if k not in {
            "requests", "expectations", "baseline", "source_digest", "confirmed_markers", "retired_markers"}}

    def sheet_operation(self, callback):
        return self.sheets.sheet_operation(callback)

    def preview(self, values):
        proposals = self.proposals(values)

        def work(client):
            scope = {"records": sorted({key for p in proposals for key in p["source_records"]}),
                     "drafts": [p["manual_draft_id"] for p in proposals if p["manual_draft_id"]]}
            before = self.scoped_digest(scope)
            from .sheet_sync_core import SheetSyncCore

            core = SheetSyncCore(self)
            preview = core.build_manual(core.read(client), client.key, proposals)
            preview["source_digest"] = before
            preview["source_scope"] = scope
            preview["cohort_id"] = values["cohort_id"]
            self.store.save_document("sheet_previews", preview)
            return self.public_preview(preview)
        return self.sheet_operation(work)

    def _check(self, client, preview):
        from .sheet_sync_core import SheetSyncCore
        from .sheet_sync_state import read_sync_state

        book = SheetSyncCore.read(client)
        outcome = verify(book, preview)
        if outcome == "verified" and any(read_sync_state(book)["states"].get(uid) != state
                                         for uid, state in preview.get("sync_states", {}).items()):
            outcome = "changed"
        if outcome == "verified":
            confirm(preview, preview["id"])
            preview.update(status="applied", message="已寫入並核對。", applied_at=timestamp())
        elif outcome == "changed":
            confirm(preview, preview["id"])
            preview.update(status="applied_changed", message="更新已送達，但部分內容之後有變動，請檢查刀表。")
        elif preview["status"] in {"applying", "uncertain"}:
            message = ("尚未找到此排程批次的寫入證明，請先核對刀表及來源。" if preview.get("automatic") else
                       "尚未找到此批更新；可重試原預覽，系統以同一批次代碼防止重複新增。")
            preview.update(status="uncertain", message=message)
        self.store.save_document("sheet_previews", preview)
        if outcome in {"verified", "changed"} and not getattr(getattr(self.app, "root", self.app), "read_only", False):
            reclaim(client, book, [(preview, OPD_KEY, [preview["id"]], lambda p: self.store.save_document("sheet_previews", p))])
        return book, outcome

    def reconcile(self, values):
        preview = self.store.document("sheet_previews", values.get("id"))

        def work(client):
            if client.key != preview["spreadsheet_id"]:
                raise ValueError("刀表設定已改變，請切回此預覽的刀表。")
            self._check(client, preview)
            return self.public_preview(preview)
        return self.sheet_operation(work)

    def apply(self, values):
        if not self.app.idle.is_set():
            raise ValueError("請等待目前抓取作業結束，再套用刀表更新。")
        preview = self.store.document("sheet_previews", values.get("id"))
        if preview.get("automatic"):
            raise ValueError("排程批次只支援核對結果，請重新取得當日 SOAP 或建立手動預覽。")
        if not preview.get("can_apply"):
            raise ValueError("請先處理預覽中的衝突。")

        def work(client):
            if client.key != preview["spreadsheet_id"]:
                raise ValueError("刀表設定已改變，請重新預覽。")
            book, outcome = self._check(client, preview)
            if outcome != "not_found":
                return self.public_preview(preview)
            if preview["status"] in {"applied", "applied_changed"}:
                raise ValueError("此批更新曾完成，禁止重送；請檢查刀表。")
            current_digest = (self.scoped_digest(preview["source_scope"]) if preview.get("source_scope")
                              else self.source_digest(preview["mrns"]))
            if current_digest != preview["source_digest"]:
                raise ValueError("來源 SOAP 已變更或刪除，請重新預覽。")
            if fingerprint(book) != preview["baseline"]:
                raise ValueError("刀表內容、位置或格式已變更，請重新產生預覽。")
            preview.update(status="applying", message="正在套用已預覽的更新…")
            self.store.save_document("sheet_previews", preview)
            try:
                client.write(preview["requests"])
            except SheetUncertain:
                preview.update(status="uncertain", message="回應中斷，請先核對更新結果。")
                self.store.save_document("sheet_previews", preview)
                return self.public_preview(preview)
            except SheetError:
                # A concurrent retry may have committed our unique metadata ID.
                try:
                    _, outcome = self._check(client, preview)
                    if outcome != "not_found":
                        return self.public_preview(preview)
                except SheetError:
                    pass
                preview.update(status="failed", message="Google 拒絕更新，原預覽保留。")
                self.store.save_document("sheet_previews", preview)
                raise
            try:
                self._check(client, preview)
            except SheetError:
                preview.update(status="uncertain", message="已送出更新，讀回核對失敗；請核對更新結果。")
                self.store.save_document("sheet_previews", preview)
            return self.public_preview(preview)
        return self.sheet_operation(work)

    def sheet_history(self, _):
        return {"previews": self.store.preview_summaries()}

    def automatic_sheet_sync(self, records, cohort_id, state, *, expected_spreadsheet_id=None, default_hospital=None):
        from .sheet_sync_core import SheetSyncCore

        def work(client):
            # A deferred intent belongs to the sheet selected when its SOAP
            # was saved. Check the actual client after acquiring the shared
            # lock; a settings change can race the caller's early validation.
            if expected_spreadsheet_id is not None and client.key != expected_spreadsheet_id:
                raise ValueError("刀表設定已改變，請切回原刀表再核對已保存候選。")
            options = {} if default_hospital is None else {"default_hospital": default_hospital}
            return SheetSyncCore(self).automatic(client, records, cohort_id, state, **options)

        return self.sheet_operation(work)
