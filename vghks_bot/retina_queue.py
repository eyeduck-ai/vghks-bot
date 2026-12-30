"""One resumable IVI intake per account. All state transitions use the workbench lock."""
from __future__ import annotations

import sqlite3
import threading
import uuid
from contextlib import ExitStack, suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from time import time

from vghks_sdk.core.errors import SDKError

from .connection_state import should_pause
from .resource_gaps import GapLedger
from .retina_case import default_period
from .retina_download.job import Stopped
from .retina_download.portal import SkipPatient
from .scanner import Cancelled
from .storage import StorageError
from .tool_policy import CACHE, ORDER_SCOPE, checked_today


class Reprioritized(Exception):
    """A completed resource is checkpointed. A different patient should go next."""


@dataclass
class Item:
    period: tuple[str, str] | None
    mode: str = "auto"
    extra_periods: tuple[tuple[str, str], ...] = ()
    checked_at: float = 0
    order_scope: str = ""
    covered_start: str = ""
    today_first: bool = False
    history_partial: bool = False
    state: str = "pending"
    message: str = "等待中"
    revision: int = 0
    images: int = 0
    soap: int = 0
    requests: int = 0
    cached: int = 0

    @property
    def request(self):
        return self.period, self.mode, self.today_first, self.extra_periods

    def add_period(self, period):
        """Keep all pending dates in one patient pass without filling gaps."""
        self.history_partial = False
        if self.mode == "today":
            # The latest-visit shortcut has no pending 18-month history of its own.
            self.mode, self.today_first, self.period = "full", True, period
            return
        self.mode = "full"
        if self.period is None or period is None:
            self.period, self.extra_periods = None, ()
            return
        spans = []
        for start, end in sorted((self.period, period, *self.extra_periods)):
            if spans and (date.fromisoformat(start) - date.fromisoformat(spans[-1][1])).days <= 1:
                spans[-1] = (spans[-1][0], max(spans[-1][1], end))
            else:
                spans.append((start, end))
        self.period, self.extra_periods = spans[-1], tuple(spans[:-1])

    @classmethod
    def restore(cls, row):
        return cls(**{**row, "period": tuple(row["period"]) if row["period"] else None,
                      "extra_periods": tuple(tuple(p) for p in row.get("extra_periods", ()))})

    def covers(self, period):
        return self.period is None or (period is not None
                                       and self.period[0] <= period[0] and self.period[1] >= period[1])

    def fresh(self, now, period):
        if self.order_scope != ORDER_SCOPE or not checked_today(self.checked_at, now=now):
            return False
        if self.state == "partial":
            return self.covers(period) and now - self.checked_at < CACHE.today_seconds
        return self.state == "done" and bool(self.covered_start) and self.covered_start <= period[0]

    def record_check(self, day, state):
        self.checked_at = time()
        self.order_scope = ORDER_SCOPE
        if state == "partial":
            self.covered_start = ""
        elif self.mode != "today":
            # Only count a contiguous range through the batch date. A short
            # manual update must not erase an earlier complete automatic pass.
            for start, end in ((self.period or (date.min.isoformat(), day)), *self.extra_periods):
                if start <= day <= end:
                    self.covered_start = min(self.covered_start or start, start)

    def accepts(self, source):
        """Never discard an explicit range, shortcut or running collection."""
        return (self.state == "pending" and (self.mode == "auto" or self.history_partial)
                and not self.today_first and not self.extra_periods
                and (source.mode != "today" or source.history_partial) and source.covers(self.period))

    def progress(self, live):
        current = live["patients"][0]
        return dict(images=max(self.images, current["images"]), soap=max(self.soap, current["soap"]),
                    requests=self.requests + live["requests"], cached=self.cached + live["cached"])

    def snapshot(self, paused, live=None):
        data = asdict(self)
        if live:
            data.update(self.progress(live), message=live["patients"][0]["status"])
        if paused and self.state == "pending":
            data.update(state="paused", message="已暫停")
        return data


@dataclass
class Batch:
    cohort: str
    day: str
    items: dict[str, Item] = field(default_factory=dict)
    priority: str = ""
    paused: bool = False
    reason: str = ""

    def __post_init__(self):
        self._poll_token = ""
        self._rows = {}

    def next_mrn(self):
        if self.paused:
            return ""
        if self.priority in self.items and self.items[self.priority].state in {"pending", "running"}:
            return self.priority
        # Reopening can requeue an expired row above the running patient.
        running = next((m for m, item in self.items.items() if item.state == "running"), "")
        return running or next((m for m, item in self.items.items() if item.state == "pending"), "")

    def snapshot(self, live, cursor=None):
        # An interrupted request or another client invalidates only the cursor.
        # The caller receives a full snapshot on the next miss.
        delta = bool(cursor and cursor == self._poll_token and self.items.keys() == self._rows.keys())
        items, signatures = {}, {}
        done = 0
        for mrn, item in self.items.items():
            running = item.state == "running"
            done += item.state not in {"running", "pending"}
            signature = (self.paused, *vars(item).values())
            signatures[mrn] = signature
            if not delta or running or signature != self._rows[mrn]:
                items[mrn] = item.snapshot(self.paused, live if running else None)
        result = dict(cohort=self.cohort, paused=self.paused, reason=self.reason, priority=self.priority,
                      items=items, done=done, total=len(self.items))
        if cursor is not None:
            self._rows = signatures
            self._poll_token = uuid.uuid4().hex
            result.update(cursor=self._poll_token, delta=delta)
        return result


class RetinaQueue:
    def __init__(self, work):
        self.work = work
        self.batches = {}
        self.current = ""
        self.gaps = GapLedger(work.library, "retina")
        self.repairs = {}
        self.timer = None

    def stop_timer(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def idle(self):
        """Drain deferred intake before scheduling lookups and bounded repairs."""
        self.stop_timer()
        work = self.work
        if work.state["active"] or not work.online() or work.cancel.is_set():
            return
        if self._next()[0]:
            self._start()
            return
        work.lookups.idle()
        day = default_period()["end"]
        eligible = {mrn: batch for batch in self.batches.values() if not batch.paused and batch.day == day
                    for mrn, item in batch.items.items() if item.state == "partial"}
        if not eligible:
            return
        try:
            pending = self.gaps.earliest(eligible)
        except (OSError, sqlite3.Error, StorageError, ValueError):
            return
        if not pending:
            return
        mrn, due = pending
        batch = eligible[mrn]
        session = work.app.gateway.session_id

        def wake():
            with work.lock, suppress(OSError, sqlite3.Error, StorageError, ValueError):
                if self.timer is not threading.current_thread():
                    return
                self.timer = None
                if work.cancel.is_set() or not work.online() or session != work.app.gateway.session_id:
                    return
                if work.state["active"] or default_period()["end"] != day:
                    return
                item = batch.items.get(mrn)
                if not item or item.state != "partial" or batch.paused or self.batches.get(batch.cohort) is not batch:
                    self.idle()
                    return
                if not any(m["mrn"] == mrn for m in work._members(batch.cohort)):
                    self.gaps.suspend(mrn)
                    self.idle()
                    return
                self.repairs = self.gaps.claim(mrn)
                if not self.repairs:
                    self.idle()
                    return
                item.mode, item.state, item.message = "repair", "pending", "等待補查"
                self._start()

        self.timer = threading.Timer(max(.1, due - time()), wake)
        self.timer.daemon = True
        self.timer.start()

    def _save(self, batch, mrn=None):
        # No passwords, portal responses, or access prompts in the queue journal.
        if mrn is None:
            self.work.library.save_intake(batch.cohort, batch.day, asdict(batch))
        else:
            metadata = {k: getattr(batch, k) for k in ("cohort", "day", "paused", "reason", "priority")}
            self.work.library.save_intake(batch.cohort, batch.day, metadata, changes={mrn: asdict(batch.items[mrn])})

    def pause_all(self, reason):
        for batch in self.batches.values():
            if batch.next_mrn():
                batch.paused, batch.reason = True, reason
                self.work.capture.stop(batch.cohort, pause=True)
                # Even a disk-full error must stop the worker.
                with suppress(OSError, sqlite3.Error):
                    self._save(batch)

    def _open(self, cohort, members, *, background=False):
        dates = default_period()
        default = (dates["start"], dates["end"])
        batch = self.batches.get(cohort)
        if not batch or (batch.day != default[1] and not background):
            saved = self.work.library.intake(cohort, default[1])
            batch = Batch(cohort, default[1], priority=saved.get("priority", ""),
                          paused=saved.get("paused", False), reason=saved.get("reason", ""))
            for m, row in saved.get("items", {}).items():
                item = Item.restore(row)
                if item.mode == "repair":
                    item.mode, item.state, item.message = "auto", "partial", "歷史資料仍有缺漏"
                if item.state == "running":
                    item.state, item.message = "pending", "等待續抓"
                batch.items[m] = item
            self.batches[cohort] = batch
        # A saved journal is never authority to read a patient.
        batch.items = {m: batch.items.get(m, Item(default)) for m in members}
        if batch.priority not in batch.items:
            batch.priority = ""
        return batch

    def _schedule(self, batch, target=None):
        """Check freshness once on entry or resume, never on a worker iteration."""
        dates = default_period()
        default = (dates["start"], dates["end"])
        now = time()
        members = batch.items if target is None else (target,)
        # Check durable progress even after a restart or a manual update in a
        # different list. Never use the journal itself to determine membership.
        saved = self.work.library.intake_results(default[1], members)
        for mrn in members:
            item = batch.items[mrn]
            if item.state not in {"done", "partial"} and not (
                    item.state == "pending" and item.mode == "auto" and not item.today_first):
                continue
            source = Item.restore(saved[mrn]) if mrn in saved else None
            if source and source.fresh(now, default):
                if item.checked_at != source.checked_at or item.state != source.state:
                    batch.items[mrn] = replace(source, revision=max(item.revision + 1, source.revision))
                if batch.priority == mrn:
                    batch.priority = ""
            elif item.state in {"done", "partial"}:
                # A partial chart may contain years of custom history. Recheck
                # just the latest visit until an explicit request fills gaps.
                partial = item.state == "partial" and item.order_scope == ORDER_SCOPE
                batch.items[mrn] = Item(
                    default, mode="today" if partial else "auto", history_partial=partial,
                    revision=item.revision, images=item.images, soap=item.soap)

    def _reuse(self, batch, mrn, item):
        for other in self.batches.values():
            wanted = other.items.get(mrn)
            if other is not batch and not other.paused and other.day == batch.day and wanted and wanted.accepts(item):
                other.items[mrn] = replace(item, revision=wanted.revision + 1)
                if other.priority == mrn:
                    other.priority = ""
                self._save(other, mrn)

    def _next(self):
        # A new cohort goes first. Unfinished cohorts stay in original order.
        for key in dict.fromkeys([self.current, *self.batches]):
            batch = self.batches.get(key)
            if batch and (mrn := batch.next_mrn()):
                return batch, mrn
        return None, ""

    def command(self, cohort, members, command, mrn=None, period=None, *, background=False):
        work = self.work
        if not isinstance(background, bool) or background and (command != "start" or mrn is not None):
            raise ValueError("背景加入僅能安排整份 IVI 清單。")
        allowed = dict.fromkeys(m["mrn"] for m in members if isinstance(m.get("mrn"), str) and m["mrn"].isdigit())
        with work.lock:
            if (not work.online() or not isinstance(cohort, str) or not cohort or not allowed
                    or mrn is not None and (not isinstance(mrn, str) or mrn not in allowed)):
                raise ValueError("請確認已選取門診清單病人且帳號可連線。")
            if work.state["active"] and work.state["kind"] != "queue" and not background:
                raise ValueError("請等待目前的作業完成。")
            ahead = self._next()[0] if background else None
            if command == "start":
                # A previously completed worklist may still be first in the
                # insertion order. New background work must not jump the line.
                if ahead and cohort in self.batches and not self.batches[cohort].next_mrn():
                    self.batches[cohort] = self.batches.pop(cohort)
                batch = self._open(cohort, allowed, background=background)
            elif command in {"pause", "resume", "select", "refresh", "today"} and cohort in self.batches:
                batch = self.batches[cohort]
            else:
                raise ValueError("請先開啟本次清單。")
            if command in {"select", "refresh", "today"} and mrn not in batch.items:
                raise ValueError("請選取本次清單的病人。")
            if command == "today" and batch.paused:
                raise ValueError("請先繼續下載。")
            # The tab may stay open through midnight. Preserve paused/manual
            # work and let a selection recheck just one member of the list.
            dates = default_period()
            new_day = batch.day != dates["end"]
            if new_day:
                batch.day = dates["end"]
                for item in batch.items.values():
                    item.covered_start = ""
                    if item.state == "pending" and item.mode == "auto":
                        item.period = (dates["start"], dates["end"])
            if command == "pause":
                batch.paused, batch.reason = True, "已暫停，可繼續未完成的病人。"
                work.capture.stop(cohort, pause=True)
                # Do not revoke the account token. Let the in-flight resource
                # reach the shared cache, then stop before sending another.
                if work.live and work.state.get("cohort") == cohort:
                    work.live.action("exit", {})
            else:
                if command == "resume":
                    batch.paused, batch.reason = False, ""
                    work.capture.resume(cohort)
                if command == "refresh":
                    item = batch.items[mrn]
                    if item.state in {"pending", "running"}:
                        item.add_period(period)
                    else:
                        batch.items[mrn] = Item(period, mode="full", revision=item.revision,
                                                covered_start=item.covered_start)
                if command in {"start", "resume", "select"} and not batch.paused:
                    self._schedule(batch, mrn if command == "select" else None)
                if command == "today":
                    item = batch.items[mrn]
                    if item.mode == "repair":
                        item.mode, item.history_partial = "today", True
                    elif item.state in {"running", "pending"}:
                        # Do not lose an outstanding history load.
                        item.today_first = item.mode != "today"
                    else:
                        batch.items[mrn] = Item((dates["start"], dates["end"]), mode="today",
                                                revision=item.revision, history_partial=item.state == "partial",
                                                covered_start=item.covered_start)
                self.current = ahead.cohort if ahead else cohort
                if mrn and batch.items[mrn].state in {"pending", "running"}:
                    batch.priority = mrn
            self._save(batch, mrn if not new_day and command in {"select", "refresh", "today"} else None)
            if not work.state["active"] and self._next()[0]:
                self._start()
            elif not work.state["active"]:
                self.idle()
            return work.status(cohort)

    def _start(self):
        work = self.work
        self.stop_timer()
        work.state = {"active": True, "kind": "queue", "message": "準備中", "mrn": ""}
        work.cancel = threading.Event()
        work.worker = threading.Thread(target=self._run, name="retina-intake", daemon=True)
        work.worker.start()

    def _check(self, batch, mrn, item, request):
        with self.work.lock:
            if self.work.cancel.is_set() or not self.work.online():
                raise Stopped()
            target, selected = self._next()
            shared = (target is not None and selected == mrn and target.day == batch.day
                      and not batch.paused and target.items[mrn].accepts(item))
            if ((target is not batch and not shared) or selected != mrn or batch.items.get(mrn) is not item
                    or item.request != request):
                raise Reprioritized()

    def _collect(self, session, batch, mrn, item, request):
        work = self.work
        job, sdk, cache = session
        period, mode, today_first, extra_periods = request
        job.before_read = lambda: self._check(batch, mrn, item, request)
        job.before_read()
        member = next((m for m in work._members(batch.cohort) if m["mrn"] == mrn), None)
        if member is None:
            raise SkipPatient()

        def publish(patient, *, partial=True):
            job.before_read()
            if not any(m["mrn"] == mrn for m in work._members(batch.cohort)):
                raise SkipPatient()
            if work.publish(patient, cache, partial=partial):
                with work.lock:
                    item.revision += 1

        patient = work.collect(job, sdk, cache, mrn, period, member, mode=mode, publish=publish,
                               today_first=today_first, extra_periods=extra_periods)
        publish(patient, partial=False)
        if mode == "repair":
            if patient.issues or work.library.read(mrn, lazy_evidence=True)["partial"]:
                return "partial", "歷史資料仍有缺漏"
            return "done", "已補查缺漏"
        if item.history_partial:
            return "partial", "已更新最近就診，歷史資料仍有缺漏" if not patient.issues else "已取得部分資料"
        if patient.recent_only and patient.latest_day and not patient.issues:
            return "done", f"最近就診 {patient.latest_day} · 已更新"
        return ("partial", "已取得部分資料") if patient.issues else ("done", "已完成")

    def _run(self):
        work = self.work
        session = None
        batch = item = None
        message = "本次清單已處理。"
        try:
            with ExitStack() as stack:
                while True:
                    with work.lock:
                        if work.cancel.is_set() or not work.online():
                            raise Stopped()
                        batch, mrn = self._next()
                        if not batch:
                            break
                        item = batch.items[mrn]
                        request = item.request
                        repair = item.mode == "repair"
                        work.state["repair"] = repair
                        item.state, item.message = "running", "準備中"
                        work.state.update(mrn=mrn, cohort=batch.cohort)
                        if session:
                            session[0].begin_patient(mrn)
                            session[0].repair = repair
                    if not session:
                        session = stack.enter_context(work.session([mrn, *(m for m in batch.items if m != mrn)]))
                    try:
                        state, label = self._collect(session, batch, mrn, item, request)
                    except Reprioritized:
                        state, label = "pending", "等待續抓"
                    except SkipPatient:
                        state, label = "skipped", "已略過"
                        self.gaps.suspend(mrn)
                    except (Stopped, Cancelled, OSError, sqlite3.Error):
                        raise
                    except Exception as exc:
                        if isinstance(exc, SDKError) and should_pause(exc):
                            if repair:
                                self.gaps.suspend(mrn)
                            raise
                        state, label = "failed", "未完成，可單獨重試"
                    with work.lock:
                        snapshot = session[0].action("state", {})
                        for key, value in item.progress(snapshot).items():
                            setattr(item, key, value)
                        if request != item.request:
                            state, label = "pending", "等待續抓"
                        elif repair:
                            item.mode = "auto"
                            item.history_partial = state != "done"
                            if state != "done":
                                state, label = "partial", "歷史資料仍有缺漏"
                        if state in {"done", "partial"} and (not repair or state == "done"):
                            item.record_check(batch.day, state)
                        if state != "pending":
                            item.today_first = False
                        item.state, item.message = state, label
                        # A handoff may have reconciled a removal during this read.
                        if self.batches.get(batch.cohort) is batch and batch.items.get(mrn) is item:
                            if not repair and state in {"done", "partial"}:
                                self._reuse(batch, mrn, item)
                            if state != "pending" and batch.priority == mrn:
                                batch.priority = ""
                            self._save(batch, mrn)
                        item = None
                        if repair:
                            # Restore normal pacing and access handling before
                            # a newly arrived clinical task starts.
                            break
        except (Stopped, Cancelled):
            message = "已停止，完成的資料仍保留。"
            with work.lock:
                if (batch and not work.cancel.is_set() and work.online()
                        and work.live and not work.live.stopping.is_set()):
                    batch.paused, batch.reason = True, "工作階段或資料已變更，請繼續以重新核對。"
                    work.capture.stop(batch.cohort, pause=True)
        except Exception:
            message = "下載中斷，請檢查院內連線與本機儲存空間後繼續。"
            with work.lock:
                self.pause_all(message)
        finally:
            with work.lock:
                if item and item.state == "running":
                    item.state, item.message = "pending", "等待續抓"
                    if item.mode == "repair":
                        item.state, item.mode, item.message = "partial", "auto", "歷史資料仍有缺漏"
                work.live = None
                self.repairs = {}
                work.state.update(active=False, message=message)
                # A command can arrive during connection teardown.
                self.idle()
