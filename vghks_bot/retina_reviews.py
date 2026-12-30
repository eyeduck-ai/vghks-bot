"""Reuse account approvals, supplement missing IVI cases when clinical work is idle."""
from __future__ import annotations

import threading
from collections import OrderedDict
from contextlib import contextmanager

from vghks_sdk.core.errors import SDKError, error_info
from vghks_sdk.models.review import ReviewCaseFilter

from .analysis_fetch import ReadinessToken
from .connection_state import should_pause
from .retina_approval_cache import load_approvals
from .retina_download.archive import filtered
from .retina_download.job import Stopped
from .retina_download.special import (
    project_reviews,
    validate_review_detail,
    validate_review_index,
    validate_review_orders,
)
from .settings import today


class _Later(Exception):
    """Yield between resources, after saving the preceding response."""


@contextmanager
def review_source(app, cache, readiness, check):
    """Use the caller's queue and cancellation policy for validated, untracked PCK reads."""
    mrn, gateway = cache.mrn, app.gateway
    with app.sdk_factory(app.settings) as sdk:
        check(yield_to_others=True)
        readiness.ensure(sdk, "review")
        check(yield_to_others=True)
        index = cache.index
        if index is None:
            cases = sdk.reviews.get_cases(ReviewCaseFilter(mrn=mrn))
            at = gateway.response_at()
            index = validate_review_index(cases, mrn)
            check()
            app.approvals.remember_patient_result(mrn, cases, at)
            cache.bind(index)
        decisions = {r["apply_seq"]: r["case"]["verify_code"] for r in index["records"]}

        def part(ref, known_eye=None):
            seq = ref.apply_seq
            if known_eye is None:
                saved = cache.lookup("review_detail", seq)
                name = "detail"
            else:
                saved = cache.lookup("review_orders", [seq, known_eye])
                name = "orders"
            if saved is not None:
                return saved
            check(yield_to_others=True)
            try:
                if known_eye is None:
                    raw = sdk.reviews.get_case(ref)
                    parsed = validate_review_detail(raw, mrn, ref)
                else:
                    raw = sdk.reviews.get_orders(ref)
                    parsed = validate_review_orders(raw, mrn, ref, known_eye)
                check()
                app.approvals.remember_patient_result(mrn, raw, gateway.response_at(), ref=ref,
                                                      part=name, decision=decisions[seq])
                return parsed
            except (SDKError, ValueError, KeyError, TypeError, AttributeError) as exc:
                if should_pause(exc) or error_info(exc).category == "AUTHORIZATION":
                    raise
                return None

        yield index, part


class ReviewLookups:
    def __init__(self, work):
        self.work = work
        self.pending = OrderedDict()
        self.explicit = set()
        self.results = {}
        self.worker = None
        self.cancel = threading.Event()

    def stop(self):
        self.cancel.set()
        self.pending.clear()
        self.explicit.clear()
        self.results.clear()
        return self.worker

    def _enqueue(self, cohort, mrn, day, *, explicit=False):
        status = self.results.get(mrn, {})
        if status.get("state") != "loading":
            self.pending[mrn] = cohort
            self.results[mrn] = {"state": "loading", "day": day, "message": "正在補查事審記錄"}
        if explicit:
            self.explicit.add(mrn)
            if mrn in self.pending:
                self.pending[mrn] = cohort
                self.pending.move_to_end(mrn, last=False)

    def idle(self):
        """Called under the workbench lock, after the last intake has yielded."""
        work = self.work
        if not work.online() or work.state["active"] or getattr(getattr(work.app, "root", None), "read_only", False):
            return
        day = today().isoformat()
        # Prefer the current cohort. A repeated visit, overlap between lists,
        # and a failed automatic attempt must not create a request loop.
        for cohort in dict.fromkeys([work.queue.current, *work.queue.batches]):
            batch = work.queue.batches.get(cohort)
            if not batch or batch.paused or batch.day != day:
                continue
            for mrn, item in batch.items.items():
                if item.state in {"done", "partial"} and self.results.get(mrn, {}).get("day") != day:
                    self._enqueue(cohort, mrn, day)
        self._start()

    def _start(self):
        if self.pending and (self.worker is None or self.cancel.is_set()):
            self.cancel = threading.Event()
            self.worker = threading.Thread(target=self._run, args=(self.cancel,), name="ivi-approvals", daemon=True)
            self.worker.start()

    def local_preview(self, mrn, cache=None):
        cache = cache or load_approvals(self.work.app, mrn)
        preview = cache.preview()
        return dict(preview, observed_at=cache.latest_at) if preview else None

    def _preview(self, mrn, cache):
        preview = self.local_preview(mrn, cache)
        if preview is None:
            return False
        self.work.library.save_reviews(mrn, preview)
        return preview["status"] == "complete"

    def handle(self, cohort, mrn, *, start):
        work = self.work
        if not work.online() or not mrn.isdigit():
            raise ValueError("請登入後選擇院內病人。")
        session = work.app.gateway.session_id
        # Explicit opens also pick up corrections made by the main approval
        # screen since intake. Polling never starts requests or scans the DB.
        cache = load_approvals(work.app, mrn) if start else None
        with work.lock:
            if not work.online() or work.app.gateway.session_id != session:
                raise ValueError("請登入後選擇院內病人。")
            day = today().isoformat()
            status = self.results.get(mrn, {})
            if start:
                complete = self._preview(mrn, cache)
                if complete and status.get("state") != "loading":
                    self.results[mrn] = {"state": "done", "day": day, "message": ""}
                else:
                    self._enqueue(cohort, mrn, day, explicit=True)
                    self._start()
                status = self.results[mrn]
            if not status:
                raise ValueError("請重新開啟事審記錄。")
            result = {"mrn": mrn, **status}
        if start or result["state"] != "loading":
            result["reviews"] = work.library.reviews(mrn)
        return result

    def _run(self, cancel):
        work = self.work
        readiness = ReadinessToken()
        generation = work.app.gateway.auth_generation
        while True:
            with work.lock:
                if cancel.is_set():
                    return
                if not self.pending or (work.state["active"] and not self.explicit):
                    self.worker = None
                    return
                mrn, cohort = self.pending.popitem(last=False)
            try:
                if readiness and generation != work.app.gateway.auth_generation:
                    readiness = ReadinessToken()
                state = self._query(cohort, mrn, cancel, readiness)
                generation = work.app.gateway.auth_generation
            except _Later:
                with work.lock:
                    if cancel.is_set():
                        return
                    self.pending[mrn] = cohort
                continue
            except Exception as exc:
                if isinstance(exc, SDKError) and should_pause(exc):
                    # The SDK has already attempted recovery. Keep processing
                    # local snapshots without retrying a login per patient.
                    readiness = None
                state = "failed"
            with work.lock:
                if cancel.is_set():
                    return
                self.explicit.discard(mrn)
                message = {"done": "", "partial": "部分事審資料未取得，已保留本機記錄。",
                           "failed": "事審查詢未完成，請檢查連線後重試。"}[state]
                self.results[mrn].update(state=state, message=message)

    def _query(self, cohort, mrn, cancel, readiness):
        work, app = self.work, self.work.app
        gateway = app.gateway
        session = gateway.session_id

        def check(*, yield_to_others=False):
            if (cancel.is_set() or not work.online() or gateway.session_id != session
                    or not any(m["mrn"] == mrn for m in work._members(cohort))):
                raise Stopped()
            with work.lock:
                if mrn not in self.explicit:
                    batch = work.queue.batches.get(cohort)
                    if not batch or batch.paused:
                        raise Stopped()
                    if yield_to_others and (work.state["active"] or self.explicit):
                        raise _Later()

        check(yield_to_others=True)
        cache = load_approvals(app, mrn)
        check()
        if self._preview(mrn, cache):
            return "done"
        if readiness is None:
            return "failed"

        # Never reserve the main SDK, check authentication or send a request
        # when the account already has a complete, patient-scoped result.
        with gateway.task_context("", "retina_review_idle", cancel), \
                gateway.query_priority(lambda: False, focused=lambda: mrn in self.explicit), \
                review_source(app, cache, readiness, check) as (index, part):
            result = project_reviews(index, part, part)
        check()
        work.library.save_reviews(mrn, dict(filtered(result, export=True), observed_at=gateway.response_at()))
        return "done" if result["status"] == "complete" else "partial"
