"""One local IVI image reader per account, independent of the download queue."""
from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field
from time import time
from uuid import uuid4

from .retina_case import all_images
from .retina_download.archive import digest
from .retina_vision import supports_cst


@dataclass
class _Run:
    revision: int
    manual: bool
    context: str
    id: str = field(default_factory=lambda: uuid4().hex)
    cancel: threading.Event = field(default_factory=threading.Event)
    started_ms: int = field(default_factory=lambda: int(time() * 1000))
    state: str = "queued"
    count: int = 0
    total: int = 0
    changed: bool = False
    finished_at: float = 0

    def summary(self):
        # The progress callback precedes inference. Only count finished pages.
        done = self.total if self.state in {"partial", "completed"} else max(0, self.count - 1)
        return dict(id=self.id, state=self.state, done=done, total=self.total, finished_at=self.finished_at)

    def view(self, mrn):
        return dict(mrn=mrn, active=not self.finished_at, revision=self.revision, started_ms=self.started_ms,
                    count=self.count, total=self.total, failed=self.state in {"partial", "failed"},
                    queued=self.state == "queued")


@dataclass
class _Selection:
    context: str
    key: str = ""
    total: int = 0
    paused: bool = False
    resume: bool = False
    latest: _Run | None = None


def _manifest(data):
    # Same content identity as RetinaLibrary._read, even after all pages were read.
    assets = {image["asset"] for image in all_images(data) if image["mime"].startswith("image/")}
    return data.get("capture_key") or (digest(sorted(assets)) if assets else ""), len(assets)


class RetinaCapture:
    def __init__(self, work):
        self.work = work
        self.worker = None
        self.lock = threading.RLock()
        self.selected = {}
        self.current = {}
        self.pending = {}
        self.recent = deque(maxlen=64)
        self.revision = 0

    def background(self):
        """An account summary without patient identifiers or database reads."""
        cutoff = time() - 300
        with self.lock:
            return [dict(row) for row in self.recent if row["finished_at"] >= cutoff] + [
                task.summary() for task in self.pending.values()]

    def status(self, cohort, mrn=None):
        if not isinstance(cohort, str) or mrn is not None and not isinstance(mrn, str):
            raise ValueError("請確認 IVI 清單與病人。")
        with self.lock:
            mrn = mrn or self.current.get(cohort)
            selection = self.selected.get((cohort, mrn))
            return selection.latest.view(mrn) if selection and selection.latest else None

    def _finish(self, target, state):
        task = self.pending.pop(target)
        self.revision += 1
        task.state, task.revision, task.finished_at = state, self.revision, time()
        self.recent.append(task.summary())

    def stop(self, cohort=None, mrn=None, *, pause=False):
        with self.lock:
            for target, selection in list(self.selected.items()):
                group, patient = target
                if cohort is not None and group != cohort or mrn is not None and patient != mrn:
                    continue
                if task := self.pending.get(target):
                    task.cancel.set()
                    self._finish(target, "paused")
                    selection.resume = True
                if pause:
                    selection.paused = True
                    selection.latest = None
                else:
                    del self.selected[target]
                    if self.current.get(group) == patient:
                        del self.current[group]
            if cohort is None:
                self.recent.clear()
            return self.worker

    def resume(self, cohort):
        with self.lock:
            for target, selection in self.selected.items():
                if target[0] == cohort and selection.paused:
                    selection.paused = False
                    if selection.resume:
                        self._enqueue(target, selection)

    def _allowed(self, cohort, mrn):
        app = self.work.app
        if not app or not app.entered or app.root.read_only or app.root.closing:
            return False
        return any(row["mrn"] == mrn and row.get("account_id") == app.account_id
                   for row in self.work._members(cohort))

    def request(self, cohort, mrn, *, manual=False):
        if not isinstance(cohort, str) or not cohort or not isinstance(mrn, str) or not mrn:
            raise ValueError("請先選取 IVI 清單中的病人。")
        if not supports_cst() or not self._allowed(cohort, mrn):
            raise ValueError("目前無法為這位病人自動擷取。")
        target = cohort, mrn
        with self.work.lock, self.lock:
            if self.work.state.get("active") and self.work.state.get("kind") == "analyze":
                raise ValueError("請先等候目前的影像擷取完成。")
            batch = self.work.queue.batches.get(cohort)
            if not manual and batch and batch.paused:
                return {}
            # Subscribe before the first photo arrives, even for an empty chart.
            self.current[cohort] = mrn
            context = self.work.app.root.context_token
            if target in self.selected and self.selected[target].context != context:
                self.stop(*target)
            selection = self.selected.setdefault(target, _Selection(context, paused=bool(batch and batch.paused)))
            before = selection.key
        view = self.work.library.read(mrn, lazy_evidence=True)
        key, total = _manifest(view)
        with self.lock:
            if self.selected.get(target) is not selection:
                return {}
            unchanged = selection.key == before
            if unchanged:
                selection.key, selection.total = key, total
            if manual or view.get("capture_key") and unchanged and (key != before or target not in self.pending):
                self._enqueue(target, selection, manual=manual)
            return selection.latest.view(mrn) if selection.latest else {}

    def published(self, mrn, data):
        """Only a committed image change for a previously viewed patient can enqueue a follow-up."""
        with self.lock:
            targets = [(target, selection) for target, selection in self.selected.items() if target[1] == mrn]
        if not targets:
            return
        key, total = _manifest(data)
        if not total:
            return
        with self.lock:
            for target, selection in targets:
                if self.selected.get(target) is selection and selection.key != key:
                    selection.key, selection.total = key, total
                    self._enqueue(target, selection)

    def _enqueue(self, target, selection, *, manual=False):
        if selection.paused and not manual:
            selection.resume = True
            return
        selection.resume = False
        if task := self.pending.get(target):
            if task.state == "running" and (not manual or not task.manual):
                task.changed = True
            if task.state == "queued":
                task.total = selection.total
            task.manual |= manual
            return
        selection.latest = self.pending[target] = _Run(self.revision, manual, selection.context, total=selection.total)
        if self.worker is None:
            self.worker = threading.Thread(target=self._run, name="retina-capture", daemon=True)
            self.worker.start()

    def _analyze(self, target, task):
        def progress(n, total):
            with self.lock:
                task.count, task.total = n, total

        def validate():
            if (task.cancel.is_set() or self.work.app.root.context_token != task.context
                    or not self._allowed(*target)):
                task.cancel.set()
                raise ValueError("已停止擷取。")

        validate()
        return self.work.library.analyze(target[1], ocr=True, progress=progress, cancel=task.cancel,
                                         validate=validate, feature_model=self.work.feature_model if task.manual else None)

    def _run(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.worker = None
                    return
                target, task = next(iter(self.pending.items()))
                task.state, task.changed = "running", False
            try:
                state = "partial" if self._analyze(target, task) else "completed"
            except Exception:
                # Provider and storage exceptions may contain local paths or report data.
                state = "failed"
            with self.lock:
                if self.pending.get(target) is not task:
                    continue
                if task.cancel.is_set():
                    self.stop(*target)
                elif task.changed:
                    # A second pass picks up new pages. Let other patients go first.
                    task.state = "queued"
                    task.total = self.selected[target].total
                    self.pending[target] = self.pending.pop(target)
                else:
                    self._finish(target, state)
