"""Cooperative eye analysis prefetch. Delays never occupy the account worker."""
from __future__ import annotations

import random
import threading
import time
from contextlib import nullcontext

from .analysis_fetch import AnalysisRepair, AnalysisYield, PatientCollector, RunSessions
from .analysis_numeric import MODULES
from .connection_state import should_pause
from .scanner import Cancelled, safe_failure
from .storage import ACTIVE, StorageError


class EyeAnalysisQueue:
    module: str
    # Manual analysis and legacy patient workflows can write the same cache.
    # Keep them serial even while an eye analysis page has focus.
    COMPATIBLE = {"review", "approval_refresh", "approval_sync", "earnings_capture", "surgery_schedule"}

    def __init__(self, analysis, *, clock=time.monotonic, delay=random.uniform):
        self.analysis, self.app = analysis, analysis.app
        self.key = self.module + "_queue"
        self.clock, self.delay = clock, delay
        self.condition = threading.Condition(threading.RLock())
        self.cohort_id, self.pending, self.jobs = "", [], {}
        self.deferred_handoff = ""
        self.active, self.priority, self.next_at = "", "", 0.0
        self.paused, self.closed, self.reason = True, False, ""
        self.thread = None
        self.rebase = set()
        # Restart only restores a paused queue; opening a cached page does not restart it.
        for cohort in analysis.store.documents("analysis_cohorts"):
            saved = cohort.get(self.key)
            if saved and saved.get("state") != "completed":
                saved.update(state="paused", reason="程式重啟，請按繼續背景抓取。", active_mrn="")
                if not getattr(getattr(self.app, "root", None), "read_only", False):
                    analysis.store.save_document("analysis_cohorts", cohort)

    def online(self):
        return not hasattr(self.app, "gateway") or self.app.gateway.online

    def snapshot(self, cohort_id=None):
        with self.condition:
            if cohort_id and cohort_id != self.cohort_id:
                cohort = self.analysis.store.document("analysis_cohorts", cohort_id)
                saved = cohort.get(self.key, {"state": "idle", "pending": [], "active_mrn": ""})
                if saved.get("state") not in {"idle", "completed"}:
                    saved.update(state="paused", active_mrn="", reason="請按繼續背景抓取。")
                return saved
            state = ("paused" if self.paused else "running" if self.active else
                     "waiting" if self.pending and self.next_at > self.clock() else
                     "queued" if self.pending else "completed")
            return {"state": state, "pending": list(self.pending), "active_mrn": self.active,
                    "priority_mrn": self.priority, "wait_seconds": max(0, round(self.next_at - self.clock(), 1)),
                    "reason": self.reason}

    def persist(self):
        with self.condition:
            key, value = self.cohort_id, self.snapshot()
        if key and not self.closed:
            try:
                with self.app.lock, self.analysis.store.library.batch():
                    cohort = self.analysis.store.document("analysis_cohorts", key)
                    cohort[self.key] = value
                    self.analysis.store.save_document("analysis_cohorts", cohort)
            except StorageError:
                with self.condition:
                    self.paused, self.reason = True, "保存失敗，已停止背景抓取。"

    def finish(self, state):
        try:
            self.analysis.finish(state)
        except StorageError:
            self.app._storage_failure(state)
            with self.condition:
                self.paused, self.reason = True, "保存失敗，已停止背景抓取。"

    def handle(self, values):
        action = values.get("action", "start")
        if action not in {"start", "prioritize", "selected", "pause", "resume"}:
            raise ValueError("背景抓取操作不正確。")
        if getattr(getattr(self.app, "root", None), "read_only", False):
            raise ValueError("目前是唯讀檢閱，無法啟動背景抓取。")
        self.app._available()
        cohort = self.analysis.store.document("analysis_cohorts", values.get("cohort_id"))
        account = getattr(self.app, "account_id", None)
        members = [row for row in cohort["members"] if not account or row["account_id"] == account]
        mrn = values.get("mrn", "")
        background = values.get("background", False)
        if not isinstance(background, bool) or background and (
                action != "start" or mrn or cohort.get("worklist_module") != self.module):
            raise ValueError("背景加入僅適用於本工具的待處理清單。")
        if not isinstance(mrn, str) or mrn and mrn not in {row["mrn"] for row in members}:
            raise ValueError("病人不在此帳號的分析清單。")
        if action == "selected" and not mrn:
            raise ValueError("請指定要處理的病人。")
        if not members:
            raise ValueError("清單沒有此帳號可抓取的病人。")
        saved = cohort.get(self.key, {})
        states = {row["mrn"]: row for row in self.status({"cohort_id": cohort["id"]})["members"]}
        previous = None
        retired = []
        with self.condition:
            if self.closed or action != "pause" and not self.online():
                raise ValueError("請先登入此帳號，再繼續背景抓取。")
            if any(member["mrn"] not in states for member in members):
                raise ValueError("分析清單已變更，請重新開啟。")
            switching = self.cohort_id != cohort["id"]
            if background and switching:
                if saved.get("state") == "paused":
                    return self.snapshot(cohort["id"])
                if self.pending and not self.paused:
                    # Each tool has one handoff list. Re-read its members when the
                    # current collection finishes, including any later appends.
                    self.deferred_handoff = cohort["id"]
                    return {"state": "queued"}
            if self.deferred_handoff == cohort["id"]:
                self.deferred_handoff = ""
            if switching:
                if self.cohort_id and (self.pending or self.active):
                    previous = self.cohort_id, self.snapshot()
                    previous[1].update(state="paused", active_mrn="", reason="已更換集合，請按繼續背景抓取。")
                self.cohort_id, self.pending = cohort["id"], []
                for key in list(self.jobs):
                    if key[0] != self.cohort_id and key[1] != self.active:
                        retired.append(self.jobs.pop(key))
                self.priority, self.next_at, self.reason = "", self.next_at if background else 0.0, ""
                # Existing segments belong to the previous collection, and stop at the next boundary.
                self.paused = False
                if saved.get("state") == "paused" and action != "resume":
                    self.paused = True
                    self.reason = saved.get("reason", "請按繼續背景抓取。")
            if switching or action in {"start", "resume"}:
                pending = set(self.pending)
                resume = set(saved.get("pending", [])) if switching and saved.get("state") == "paused" else set()
                for member in members:
                    patient = member["mrn"]
                    if patient in pending or action == "selected" and patient != mrn:
                        continue
                    status = states[patient]
                    if not status["ready"] and not status["cache_cleared"] and (not status["attempted"] or patient in resume):
                        self.pending.append(patient)
            if action == "pause":
                self.paused, self.reason = True, "背景抓取已暫停。"
            elif action == "resume":
                self.paused, self.reason, self.next_at = False, "", 0.0
            elif action in {"prioritize", "selected"} and mrn:
                status = states[mrn]
                if not status["ready"] and not status["cache_cleared"]:
                    if mrn not in self.pending and not status["attempted"]:
                        self.pending.append(mrn)
                    if mrn in self.pending:
                        self.priority, self.next_at = mrn, 0.0
            elif action == "start" and mrn in self.pending and mrn != self.active and not self.paused:
                self.priority = mrn
            self.condition.notify_all()
            if self.thread is None:
                self.thread = threading.Thread(target=self.work, daemon=True, name=self.module + "-prefetch")
                self.thread.start()
        if previous:
            with self.app.lock, self.analysis.store.library.batch():
                old = self.analysis.store.document("analysis_cohorts", previous[0])
                old[self.key] = previous[1]
                self.analysis.store.save_document("analysis_cohorts", old)
        for state, _, collector, sessions in retired:
            state.update(status="interrupted", message="已更換集合；已保存資料保留。")
            self.finish(state)
            collector.stack.close()
            sessions.close()
        self.persist()
        return self.snapshot(cohort["id"])

    def blocked(self):
        if self.app.queue.blocks_prefetch(self.module, self.COMPATIBLE):
            return True
        # Only a scheduling hint. The shared lock below protects all writes,
        # even if focus or the other queue's pending list changes meanwhile.
        focused = self.app.queue.focused_kinds()
        return self.module not in focused and any(
            other.module in focused and not other.paused and not other.closed
            and other.pending and (other.priority or other.next_at <= other.clock())
            for other in self.analysis.eye_queues)

    def status(self, values):
        raise NotImplementedError

    def period(self):
        return {}

    def checkpoint(self, cohort_id, mrn):
        with self.condition:
            if self.closed or self.app.closing or self.paused or cohort_id != self.cohort_id:
                raise AnalysisYield()
            if not self.online():
                self.paused, self.reason = True, "帳號離線，請重新連線後按繼續。"
                raise AnalysisYield()
            if self.priority and self.priority != mrn or self.blocked():
                raise AnalysisYield()

    def notify(self):
        with self.condition:
            self.condition.notify_all()

    def invalidate(self, mrn):
        with self.condition:
            self.rebase.add((self.cohort_id, mrn))

    def pause(self, reason, *, drain_timeout=0):
        with self.condition:
            self.paused, self.reason = True, reason
            self.condition.notify_all()
        self.persist()
        if drain_timeout:
            with self.condition:
                self.condition.wait_for(lambda: not self.active, timeout=drain_timeout)

    def discard(self, cohort_id):
        with self.condition:
            if cohort_id == self.deferred_handoff:
                self.deferred_handoff = ""
            if self.cohort_id != cohort_id:
                return
            if self.active:
                raise ValueError("請先暫停並等待正在進行的讀取完成。")
            jobs = list(self.jobs.values())
            self.jobs.clear()
            self.cohort_id, self.pending, self.priority = "", [], ""
            self.paused, self.next_at = True, 0.0
            self.condition.notify_all()
        for state, _, collector, sessions in jobs:
            state.update(status="interrupted", message="分析清單已移除；已保存資料保留。")
            self.finish(state)
            collector.stack.close()
            sessions.close()

    def remove_members(self, cohort_id, mrns, callback):
        """Commit worklist removal before retiring only its inactive segments."""
        retired = []
        with self.condition:
            if self.cohort_id == cohort_id and self.active in mrns:
                raise ValueError("此病人正在抓取；請先暫停並等待讀取結束，再移除。")
            result = callback()
            if self.cohort_id == cohort_id:
                self.pending = [mrn for mrn in self.pending if mrn not in mrns]
                if self.priority in mrns:
                    self.priority = ""
                for key in list(self.jobs):
                    if key[0] == cohort_id and key[1] in mrns:
                        retired.append(self.jobs.pop(key))
                self.condition.notify_all()
        for state, _, collector, sessions in retired:
            state.update(status="interrupted", message="病人已從待處理清單移除；已保存資料保留。")
            self.finish(state)
            collector.stack.close()
            sessions.close()
        self.persist()
        return result

    def work(self):
        while True:
            with self.condition:
                if self.closed:
                    break
                if not self.online():
                    self.paused, self.reason = True, "帳號離線，請重新連線後按繼續。"
                if self.deferred_handoff and not self.pending and not self.paused:
                    cohort_id, self.deferred_handoff = self.deferred_handoff, ""
                    try:
                        self.handle({"cohort_id": cohort_id, "action": "start", "background": True})
                    except ValueError:
                        # The handoff may have been emptied or removed in the meantime.
                        pass
                    except StorageError:
                        self.paused, self.reason = True, "保存失敗，已停止背景抓取。"
                    continue
                if self.paused or not self.pending or self.blocked():
                    self.condition.wait(.25)
                    continue
                if self.priority not in self.pending:
                    self.priority = ""
                wait = self.next_at - self.clock()
                if wait > 0 and not self.priority:
                    self.condition.wait(min(wait, 1))
                    continue
                if not self.analysis.prefetch_lock.acquire(blocking=False):
                    self.condition.wait(.2)
                    continue
                mrn = self.priority if self.priority in self.pending else self.pending[0]
                cohort_id = self.cohort_id
                self.active, self.priority = mrn, ""
            try:
                self.run_patient(cohort_id, mrn)
            finally:
                self.analysis.prefetch_lock.release()
        for state, _, collector, sessions in self.jobs.values():
            state.update(status="interrupted", message="背景抓取已中斷；已保存資料保留。")
            self.finish(state)
            collector.stack.close()
            sessions.close()
        self.jobs.clear()

    def run_patient(self, cohort_id, mrn):
        key = (cohort_id, mrn)
        state = None
        completed = False
        try:
            if key in self.jobs:
                state = self.jobs[key][0]
            status = next(row for row in self.status({"cohort_id": cohort_id, "mrn": mrn})["members"]
                          if row["mrn"] == mrn)
            if status["ready"] or status["cache_cleared"]:
                if state:
                    state.update(status="completed" if status["ready"] else "cancelled", stage="done",
                                 message="已重用保存結果。" if status["ready"] else "本機資料已清除，等待主動更新。")
                completed = True
                return
            if key in self.jobs and key in self.rebase:
                old = self.jobs.pop(key)
                old[2].stack.close()
                old[3].close()
                old[0].update(status="interrupted", message="已保存讀取進度，改用更新後的本機資料。")
                self.finish(old[0])
                self.rebase.discard(key)
            if key not in self.jobs:
                state, _, source = self.analysis.start(
                    {"cohort_id": cohort_id, "modules": [self.module], "mrn": mrn, **self.period()}, enqueue=False)
                sessions = RunSessions(self.app.sdk_factory, state)
                member = source["analysis"]["members"][0]
                collector = PatientCollector(self.analysis.store, state, member,
                    source["settings"][member["account_id"]], self.app.sdk_factory,
                    source["analysis"]["options"], sessions, getattr(self.app, "review", None),
                    checkpoint=lambda: self.checkpoint(cohort_id, mrn))
                self.jobs[key] = state, source, collector, sessions
            state, source, collector, sessions = self.jobs[key]
            with self.app.lock:
                self.app.states[state.data["id"]] = state
                self.app.idle.clear()
            context = (self.app.gateway.task_context(state.data["id"], self.module, state.cancel)
                       if hasattr(self.app, "gateway") else nullcontext())
            state.update(status="running", stage="analysis", message=f"{mrn} · 背景取得歷年資料…")
            with context:
                collector.run()
            state.count(patients_done=1)
            state.update(status="partial" if state.data["counts"]["errors"] else "completed", stage="done",
                         message="部分查詢未完成，請查看 DEBUG 後續跑。" if state.data["counts"]["errors"] else "分析完成；資料已保存。")
            completed = True
        except AnalysisRepair:
            # Leave completed resources in the existing collector. Cooperate
            # with the same inter-patient delay, priority and pause controls.
            state.update(status="paused", message="暫時讀取失敗，已排入本批末尾補查。")
            with self.condition:
                if cohort_id == self.cohort_id and mrn in self.pending:
                    self.pending.remove(mrn)
                    self.pending.append(mrn)
                    self.next_at = self.clock() + self.delay(10, 20)
        except AnalysisYield:
            if state:
                state.update(status="paused", message="已保存讀取進度，等待背景續接。")
        except Cancelled:
            # A session reset can invalidate an in-flight shared read after
            # pause. Rebuild from durable steps on resume, with a fresh session.
            with self.condition:
                interrupted = self.paused and state is not None and not state.cancel.is_set()
                if interrupted and cohort_id == self.cohort_id:
                    self.rebase.add(key)
            if interrupted:
                state.update(status="paused", message="讀取已中斷，繼續時將補查未完成資料。")
            elif state:
                state.update(status="cancelled", message="已停止，先前資料已保留。")
            completed = not interrupted
        except StorageError:
            if state:
                self.app._storage_failure(state)
            completed = True
            with self.condition:
                self.paused, self.reason = True, "保存失敗，已停止背景抓取。"
        except Exception as exc:
            disconnected = not self.online() or should_pause(exc)
            if state:
                message, code = safe_failure(exc)
                state.issue(MODULES[self.module]["name"] + "背景抓取", message, code=code, mrn=mrn)
                state.update(status="paused" if disconnected else "failed", message=message)
            completed = not disconnected
            if disconnected:
                self.pause(safe_failure(exc)[0])
        finally:
            if state:
                self.finish(state)
            with self.condition:
                self.active = ""
                self.condition.notify_all()
                if completed and cohort_id == self.cohort_id:
                    if mrn in self.pending:
                        self.pending.remove(mrn)
                    if self.priority == mrn:
                        self.priority = ""
                    self.next_at = self.clock() + self.delay(10, 20)
                if completed or cohort_id != self.cohort_id:
                    job = self.jobs.pop(key, None)
                    if job:
                        if not completed:
                            job[0].update(status="interrupted", message="已更換病人集合；已保存資料保留。")
                            self.finish(job[0])
                        job[2].stack.close()
                        job[3].close()
            if state:
                with self.app.lock:
                    if state.data["status"] not in ACTIVE:
                        self.app.states.pop(state.data["id"], None)
                    if not any(row.data["status"] in ACTIVE for row in self.app.states.values()):
                        self.app.idle.set()
            self.persist()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        if self.thread:
            self.thread.join()


class CataractQueue(EyeAnalysisQueue):
    module = "cataract"

    def status(self, values):
        return self.analysis.cataract_status(values)
