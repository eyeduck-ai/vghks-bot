"""Account-local OCT/VF capture for patients previously opened in the viewer."""
from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass

from . import glaucoma_capture as capture
from .glaucoma import _member, _reports, _visits


@dataclass
class _Selection:
    context: str
    dirty: bool = True
    paused: bool = False
    batch_paused: bool = False
    failed: bool = False
    job: dict | None = None

    def schedule(self):
        self.dirty = True
        if not self.blocked and not self.job:
            self.job = dict(id=uuid.uuid4().hex, state="queued", done=0, total=0, finished_at=0)

    @property
    def blocked(self):
        return self.paused or self.batch_paused or self.failed

    def state(self):
        if self.failed:
            return "failed"
        if self.blocked:
            return "paused"
        return self.job["state"] if self.job else "idle"


class GlaucomaCapture:
    """A single worker per account. Never hold the scheduling lock during I/O."""

    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.selected = {}
        self.recent = deque(maxlen=40)
        self.worker = None
        self.closed = False

    def background(self):
        with self.lock:
            cutoff = time.time() - 300
            while self.recent and self.recent[0]["finished_at"] < cutoff:
                self.recent.popleft()
            return [dict(s.job, state=s.state()) for s in self.selected.values() if s.job] + [
                dict(job) for job in self.recent]

    def states(self, cohort):
        with self.lock:
            return {mrn: s.state() for (group, mrn), s in self.selected.items() if group == cohort}

    def handle(self, values):
        command = values.get("command")
        if command not in ("select", "pause", "resume"):
            raise ValueError("擷取操作不正確。")
        app, cohort = self.app, values.get("cohort_id")
        queue = app.analysis.glaucoma_queue
        with queue.condition, app.lock:
            app._available()
            if not app.entered or app.root.read_only or app.root.closing or not capture.supports_cst():
                raise ValueError("目前無法擷取資料。")
            key = cohort, _member(app, values)
            batch_paused = queue.snapshot(cohort)["state"] == "paused"
            with self.lock:
                if self.closed:
                    raise ValueError("擷取服務已停止。")
                selection = self.selected.get(key)
                if not selection or selection.context != app.root.context_token:
                    selection = self.selected[key] = _Selection(app.root.context_token)
                selection.batch_paused = batch_paused
                if command == "pause":
                    selection.paused = True
                else:
                    if command == "resume":
                        selection.paused = selection.failed = False
                    selection.schedule()
                self._start()
                return {"state": selection.state()}

    def batch_pause(self, cohort, paused):
        with self.lock:
            for (group, _), selection in self.selected.items():
                if group == cohort:
                    selection.batch_paused = paused
                    if not paused and selection.dirty:
                        selection.schedule()
            self._start()

    def updated(self, mrn):
        # Publication can run on the downloader. Only coalesce a notification
        # here; the worker will reopen a committed snapshot and verify ownership.
        with self.lock:
            for (_, patient), selection in self.selected.items():
                if patient == mrn:
                    selection.schedule()
            self._start()

    def invalidate(self, *, mrns=None, cohort=None):
        with self.app.lock, self.lock:
            for key in list(self.selected):
                if (cohort is None or key[0] == cohort) and (mrns is None or key[1] in mrns):
                    del self.selected[key]
            if mrns is None and cohort is None:
                self.recent.clear()

    def close(self, *, wait=False):
        with self.app.lock, self.lock:
            self.closed = True
            self.selected.clear()
            self.recent.clear()
            worker = self.worker
        if wait and worker:
            worker.join()

    def _next(self):
        return next(((key, s) for key, s in self.selected.items() if s.dirty and not s.blocked), None)

    def _start(self):
        if not self.closed and not self.worker and self._next():
            self.worker = threading.Thread(target=self._run, name="glaucoma-capture", daemon=True)
            self.worker.start()

    def _missing(self, values):
        app = self.app
        store = app.analysis.store
        with store.library.read_snapshot():
            mrn = _member(app, values)
            reports = _reports(app, mrn, _visits(app, mrn), set())
            tasks = {capture._key(report, image): (report, image) for report in reports
                     if report["kind"] in ("oct", "vf") for image in report["images"]
                     if image["mime"] in ("image/jpeg", "image/jpg", "image/png", "application/pdf")}
            saved = store.steps_for(mrn, tasks)
            return [(report["id"], image["digest"]) for key, (report, image) in tasks.items()
                    if key not in saved or saved[key]["payload"].get("processor") != capture._processor(report, image)]

    def _process(self, key, selection):
        def validate():
            with self.lock:
                if (self.selected.get(key) is not selection or self.app.root.closing
                        or selection.context != self.app.root.context_token):
                    raise ValueError("此擷取工作已失效。")

        values = {"cohort_id": key[0], "mrn": key[1]}
        tasks = self._missing(values)
        with self.lock:
            if self.selected.get(key) is not selection:
                return
            selection.job["total"] = selection.job["done"] + len(tasks)
        for report, image in tasks:
            with self.lock:
                if self.selected.get(key) is not selection or selection.blocked:
                    return
                selection.job["state"] = "running"
            capture.handle(self.app, "extract", dict(values, report_id=report, id=image), validate=validate)
            with self.lock:
                selection.job["done"] += 1

    def _run(self):
        while True:
            with self.lock:
                task = self._next()
                if task is None:
                    self.worker = None
                    return
                key, selection = task
                selection.dirty = False
            failed = False
            try:
                self._process(key, selection)
            except Exception:
                # Do not fan out after a rejected source, failed model or lost access.
                failed = True
            with self.lock:
                if self.selected.get(key) is not selection:
                    continue
                selection.failed = failed
                job = selection.job
                if not failed and (selection.dirty or job["done"] < job["total"]):
                    selection.dirty = True
                    job["state"] = "queued"
                    continue
                state = ("partial" if job["done"] else "failed") if failed else "completed"
                # An empty scan is a subscription, not a completed OCR job.
                if job["total"] or failed:
                    self.recent.append(dict(job, state=state, finished_at=time.time()))
                selection.job = None
