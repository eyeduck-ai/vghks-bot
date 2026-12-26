"""One cancellable local image reader per main account, independent of the download queue."""
from __future__ import annotations

import threading
from time import time

from .retina_vision import supports_cst


class RetinaCapture:
    def __init__(self, work):
        self.work = work
        self.worker = None
        self.cancel = threading.Event()
        self.target = None
        self.pending = False
        self.manual = False
        self.state = {}
        self.revision = 0

    def stop(self, cohort=None):
        with self.work.lock:
            if cohort is None or self.target and self.target[0] == cohort:
                self.cancel.set()
                self.pending = False
                self.manual = False
                self.target = None
                self.state = {}
            return self.worker

    def _allowed(self, cohort, mrn):
        app = self.work.app
        if not app or not app.entered or app.root.read_only:
            return False
        return any(row["mrn"] == mrn and row.get("account_id") == app.account_id
                   for row in self.work._members(cohort))

    def request(self, cohort, mrn, *, manual=False):
        if not isinstance(cohort, str) or not cohort or not isinstance(mrn, str) or not mrn:
            raise ValueError("請先選取 IVI 清單中的病人。")
        if not supports_cst() or not self._allowed(cohort, mrn):
            raise ValueError("目前無法為這位病人自動擷取。")
        with self.work.lock:
            batch = self.work.queue.batches.get(cohort)
            if self.target != (cohort, mrn):
                self.stop()
            if not manual and batch and batch.paused:
                return {}
            if self.work.state.get("active") and self.work.state.get("kind") == "analyze":
                raise ValueError("請先等候目前的影像擷取完成。")
            if self.target is None:
                self.target = (cohort, mrn)
                self.cancel = threading.Event()
            self.pending = True
            self.manual |= manual
            if not self.state.get("active"):
                self.state = {"mrn": mrn, "active": True, "revision": self.revision,
                              "started_ms": int(time() * 1000)}
            if self.worker is None:
                self.worker = threading.Thread(target=self._run, name="retina-capture", daemon=True)
                self.worker.start()
            return dict(self.state)

    def _analyze(self, cohort, mrn, cancel, manual):
        def progress(n, total):
            with self.work.lock:
                if not cancel.is_set():
                    self.state.update(count=n, total=total)

        def validate():
            if cancel.is_set() or not self._allowed(cohort, mrn):
                cancel.set()
                raise ValueError("已停止擷取。")

        validate()
        return self.work.library.analyze(mrn, ocr=True, progress=progress, cancel=cancel, validate=validate,
                                         feature_model=self.work.feature_model if manual else None)

    def _run(self):
        while True:
            with self.work.lock:
                if not self.pending:
                    self.worker = None
                    return
                self.pending = False
                cohort, mrn = self.target
                cancel = self.cancel
                manual, self.manual = self.manual, False

            try:
                failed = bool(self._analyze(cohort, mrn, cancel, manual))
            except Exception:
                # Provider and storage exceptions may contain local paths or report data.
                failed = True
            with self.work.lock:
                if cancel is not self.cancel or self.target is None:
                    continue
                if cancel.is_set():
                    self.stop()
                    continue
                self.revision += 1
                self.state.update(active=self.pending, revision=self.revision, failed=failed)
