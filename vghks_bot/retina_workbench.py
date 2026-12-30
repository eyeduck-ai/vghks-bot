"""Account-local IVI analysis, clinical acquisition and legacy ZIP import."""
from __future__ import annotations

import re
import tempfile
import threading
from contextlib import contextmanager
from datetime import date
from time import perf_counter, time

from vghks_sdk import PortalCredentials

from .connection_state import require_ready, should_pause
from .retina_capture import RetinaCapture
from .retina_download.archive import checkpoints, filtered
from .retina_download.clinic import ClinicPatient
from .retina_download.job import Job, Stopped
from .retina_download.portal import connect
from .retina_library import MAX_BUNDLE, RetinaLibrary
from .retina_queue import RetinaQueue
from .retina_reviews import ReviewLookups
from .retina_vision import supports_cst
from .scanner import Cancelled


def _timeline_summary(view):
    """Keep the timeline light. Full notes and repeated IVI evidence stay on disk."""
    return {
        **view,
        "records": [{k: r[k] for k in ("date", "type", "soap_id") if k in r} | {"lazy": True}
                    for r in view.get("records", [])],
        "soap": {"date": (view.get("soap") or {}).get("date", ""), "lazy": True},
        "events": [{k: value for k, value in event.items() if k != "evidence"}
                   | {"lazy_evidence": bool(event.get("lazy_evidence") or event.get("evidence"))}
                   for event in view.get("events", [])],
    }


def _pdf_page(doc, index):
    from io import BytesIO

    from .biometry import _PDFIUM_LOCK

    with _PDFIUM_LOCK:
        page = doc[index]
        try:
            scale = min(2.5, 3000 / max(page.get_size()))
            bitmap = page.render(scale=scale)
            try:
                # Own the pixels so compression can run outside the PDFium lock.
                image = bitmap.to_pil().copy()
            finally:
                bitmap.close()
        finally:
            page.close()
    with image, BytesIO() as out:
        image.save(out, "PNG")
        return out.getvalue()


def _pdf_stream(body):
    """Page count, then a 4-byte big-endian length and PNG per page."""
    from pypdfium2 import PdfDocument

    from .biometry import _PDFIUM_LOCK

    with _PDFIUM_LOCK:
        doc = PdfDocument(body)
    try:
        with _PDFIUM_LOCK:
            count = len(doc)
        if not 1 <= count <= 200:
            raise ValueError("PDF 頁數超出匯出範圍。")
        yield count.to_bytes(4, "big")
        for index in range(count):
            png = _pdf_page(doc, index)
            yield len(png).to_bytes(4, "big")
            yield png
            del png
    finally:
        with _PDFIUM_LOCK:
            doc.close()


def pdf_asset(body, page):
    """After source authorization, render a count, an individual page or a full export stream."""
    from pypdfium2 import PdfDocument, PdfiumError

    from .biometry import _PDFIUM_LOCK

    if page == "all":
        return _pdf_stream(body), "application/vnd.vghks.pdf-pages"
    index = int(page)
    try:
        with _PDFIUM_LOCK:
            doc = PdfDocument(body)
        try:
            with _PDFIUM_LOCK:
                count = len(doc)
            if index == 0:
                return {"pages": count}, "application/json"
            if not 1 <= index <= count:
                raise ValueError("PDF 頁碼無效。")
            return _pdf_page(doc, index - 1), "image/png"
        finally:
            with _PDFIUM_LOCK:
                doc.close()
    except (PdfiumError, IndexError) as exc:
        raise ValueError("無法讀取 PDF。") from exc


class RetinaWorkbench:
    def __init__(self, directory, app=None, *, feature_model=None):
        self.library = RetinaLibrary(directory)
        self.library.performance = getattr(getattr(app, "gateway", None), "performance", None)
        self.app = app
        self.feature_model = feature_model
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.worker = None
        self.live = None
        self.state = {"active": False, "message": "", "kind": ""}
        self.queue = RetinaQueue(self)
        self.capture = RetinaCapture(self)
        self.lookups = ReviewLookups(self)

    def stop(self, wait=False, *, keep_capture=False):
        with self.lock:
            self.queue.stop_timer()
            self.cancel.set()
            if self.live:
                self.live.action("exit", {})
            worker = self.worker
            reviews = self.lookups.stop()
            capture = None if keep_capture else self.capture.stop()
        for thread in (worker, reviews, capture):
            if wait and thread and thread.is_alive():
                thread.join(timeout=10)

    def busy(self):
        with self.lock:
            return (self.state["active"] or self.capture.worker is not None or
                    bool(self.lookups.worker and self.lookups.worker.is_alive()))

    def _members(self, cohort, *, handoff=False):
        if not self.app or not cohort:
            return []
        source = self.app.analysis.store.document("analysis_cohorts", cohort)
        if handoff and source.get("worklist_module") != "retina":
            raise ValueError("背景加入僅適用於 IVI 待處理清單。")
        owners = (self.app.account_id,) if handoff else (self.app.account_id, "", None)
        return [m for m in source["members"] if m.get("account_id") in owners]

    def online(self):
        return bool(self.app and self.app.entered and self.app.gateway.online and not self.app.offline_mode)

    def status(self, cohort="", cursor=None, mrn=None):
        with self.lock:
            state = dict(self.state)
            if capture := self.capture.status(cohort, mrn):
                state["capture"] = capture
            state["repair_scheduled"] = bool(self.queue.timer)
            snapshot = None
            if self.live:
                snapshot = self.live.action("state", {})
                state.update(prompt=snapshot.get("access"), message=snapshot["patients"][0]["status"],
                             requests=snapshot["requests"], cached=snapshot["cached"],
                             yielding=self.live.yielding.is_set())
            batch = self.queue.batches.get(cohort or self.queue.current)
            if batch:
                state["queue"] = batch.snapshot(snapshot, cursor)
            return state

    def start(self, mrn, operation, *, kind="refresh", cohort=""):
        with self.lock:
            if self.state["active"]:
                raise ValueError("已有作業進行中，請等待或停止。")
            self.state = {"active": True, "kind": kind, "cohort": cohort, "mrn": mrn, "message": "準備中"}
            if kind == "analyze":
                self.state["started_ms"] = int(time() * 1000)
            self.cancel = threading.Event()

            def run():
                pause = False
                try:
                    message = operation()
                    if self.cancel.is_set():
                        message = "已停止，先前完成的資料仍保留。"
                except (Stopped, Cancelled):
                    pause = True
                    message = "已停止，可稍後繼續。"
                except Exception as exc:
                    from vghks_sdk.core.errors import SDKError, error_info
                    pause = isinstance(exc, OSError) or isinstance(exc, SDKError) and should_pause(exc)
                    code = error_info(exc).code if isinstance(exc, SDKError) else type(exc).__name__
                    message = f"未能完成，已保留快取。請核對資料與連線後重試（{code}）。"
                with self.lock:
                    self.live = None
                    self.state.update(active=False, message=message)
                    if pause or self.cancel.is_set():
                        self.queue.pause_all("作業已中斷，請確認連線後繼續背景下載。")
                    else:
                        self.queue.idle()

            self.worker = threading.Thread(target=run, name="retina", daemon=True)
            self.worker.start()
        return {"ok": True}

    def analyze(self, mrn):
        ocr = supports_cst()
        # A manual local chart may follow an in-progress selected-patient job.
        # Finish the reader before starting another one on the same account.
        while worker := self.capture.worker:
            if self.cancel.is_set():
                raise Stopped()
            worker.join(.1)

        def progress(n, total):
            with self.lock:
                self.state.update(message="本機辨識眼別與厚度" if ocr else "本機辨識眼別", count=n, total=total)

        unavailable = self.library.analyze(mrn, ocr=ocr, progress=progress, cancel=self.cancel,
                                           feature_model=self.feature_model)
        if unavailable:
            if not ocr:
                return f"部分影像無法辨識眼別（{unavailable} 張），請核對原圖。"
            return f"部分辨識功能無法使用（{unavailable} 張），請檢查離線 OCR 模型。"
        return "本機辨識結束，請核對候選結果。" if ocr else "眼別辨識結束，請核對結果。"

    @contextmanager
    def session(self, mrns):
        if not self.online():
            raise Stopped()
        account = self.app.accounts[self.app.account_id]
        login = PortalCredentials(account.username, account.password).validate()
        job = Job(self.library.folder / "acquisition", mrns, gateway=self.app.gateway)
        job.repair = bool(self.state.get("repair"))
        with self.lock:
            if self.cancel.is_set():
                raise Stopped()
            self.live = job
        # Share request policy and priority, never cookies or patient context.
        with connect(login, job) as sdk, checkpoints(job.folder, account.username) as cache:
            require_ready(sdk.auth.check(only=("prq",)))
            yield job, sdk, cache

    def collect(self, job, sdk, cache, mrn, period, member, *, mode="full", publish=None, today_first=False,
                extra_periods=()):
        resources = getattr(self.app, "resources", None)
        scope = resources.dedicated(mrn, sdk, self.cancel) if resources else None
        patient = ClinicPatient(job, sdk, cache, 1, mrn, period=period, resources=resources,
                                dedicated=scope, member=member)
        patient.started_at = perf_counter()
        patient.milestones = set()
        patient.repair_targets = self.queue.repairs if mode == "repair" else None
        patient.collect_clinic(mode, self.library.coverage(mrn), publish, today_first=today_first,
                               extra_periods=extra_periods)
        return patient

    def publish(self, patient, cache, *, partial=False):
        patient.controller.checkpoint()
        if patient.dedicated:
            patient.dedicated.check()
        if not self.online() or self.cancel.is_set():
            raise Stopped()
        cohort = self.state.get("cohort") if self.state["kind"] == "refresh" else ""
        if cohort and not any(row["mrn"] == patient.mrn for row in self._members(cohort)):
            raise Stopped()
        projected = None
        def milestones(data):
            nonlocal projected
            projected = data
            meter = self.library.performance
            if not meter or not hasattr(patient, "started_at"):
                return
            for key, found in (
                ("first_ivi", lambda: data["events"]),
                ("first_va", lambda: any(day["acuity"] for day in data["dates"])),
                ("first_oct", lambda: any(r["name"] == "Microsonography" and r["images"]
                                          for d in data["dates"] for r in d["reports"])),
            ):
                if key not in patient.milestones and found():
                    patient.milestones.add(key)
                    meter.observe(key, perf_counter() - patient.started_at, tool="retina")

        options = {"milestones": milestones}
        if getattr(patient, "repair_targets", None):
            options["repaired"] = patient.gaps.attempted - patient.gaps.failed.keys()
        changed = self.library.save_live(filtered(patient.result(), export=True), cache.root, partial=partial,
                                         incremental=patient.recent_only, **options)
        if changed and projected is not None:
            self.capture.published(patient.mrn, projected)
        if not partial and hasattr(patient, "gaps"):
            self.queue.gaps.commit(patient.mrn, patient.gaps)
        if not partial and patient.new_coverage:
            self.library.save_coverage(patient.mrn, patient.new_coverage)
        return changed

    def refresh(self, mrn, period, member=None):
        with self.session([mrn]) as (job, sdk, cache):
            def preview(patient):
                if self.publish(patient, cache, partial=True):
                    with self.lock:
                        self.state["revision"] = self.state.get("revision", 0) + 1
            patient = self.collect(job, sdk, cache, mrn, period, member, publish=preview)
            self.publish(patient, cache)
            return "已更新所選期間及歷史 IVI 文字，請核對資料缺漏。"

    def handle(self, action, values):
        if action == "status":
            return self.status(values.get("cohort", ""), values.get("cursor"), values.get("mrn"))
        if action == "stop":
            with self.lock:
                if self.state["active"] and self.state["kind"] == "queue":
                    self.queue.pause_all("已停止，可繼續未完成的病人。")
                self.stop()
            return {"ok": True}
        if action == "access":
            with self.lock:
                if not self.live:
                    raise ValueError("調閱確認已結束。")
                self.live.action("access", values)
            return {"ok": True}
        if action == "capture":
            return self.capture.request(values.get("cohort"), values.get("mrn"),
                                        manual=values.get("manual") is True)
        if action == "capture_stop":
            cohort = values.get("cohort")
            if not isinstance(cohort, str) or not cohort:
                raise ValueError("請選取 IVI 清單。")
            mrn = values.get("mrn")
            if mrn is not None and (not isinstance(mrn, str) or not mrn):
                raise ValueError("請先選取 IVI 清單中的病人。")
            self.capture.stop(cohort, mrn)
            return {"ok": True}
        members = self._members(values.get("cohort", ""), handoff=action == "queue" and values.get("background") is True)
        if action == "queue":
            return self.queue.command(values.get("cohort"), members, values.get("command"), values.get("mrn"),
                                      background=values.get("background", False))
        cohort = [m["mrn"] for m in members]
        if action == "list":
            stored = self.library.members()
            names = {m["mrn"]: m["name"] for m in members if m.get("name")}
            # Legacy cohorts can be viewed without a stored account id. A transfer
            # requires the same explicit ownership as Review._cohort_handoff_patients.
            handoff = [m["mrn"] for m in members if m.get("account_id") == self.app.account_id]
            demographics = {m["mrn"]: {key: m.get(key, "") for key in ("birthday", "age", "sex")}
                            for m in members if m.get("account_id") == self.app.account_id}
            return {"cohort": cohort, "stored": stored, "names": names, "online": self.online(),
                    "demographics": demographics, "ocr": supports_cst(), "handoff_mrns": handoff}
        mrn = values.get("mrn")
        if not isinstance(mrn, str) or ((mrn not in cohort or action == "analyze") and not self.library.contains(mrn)):
            raise ValueError("請選取工作區中的病人。")
        if action in {"reviews", "reviews_status"} and mrn in cohort:
            return self.lookups.handle(values["cohort"], mrn, start=action == "reviews")
        if action == "records":
            return self._records(mrn, values)
        if action in {"read", "save"}:
            lazy = values.get("lazy_records") is True
            if action == "save":
                view = self.library.annotate(mrn, values.get("version"), values["change"])
            else:
                preview = None
                if mrn in cohort and mrn.isdigit() and not self.online() and hasattr(self.app, "approvals"):
                    preview = self.lookups.local_preview(mrn)
                view = self.library.read(mrn, review_preview=preview, lazy_evidence=lazy)
            return _timeline_summary(view) if lazy else view
        if action == "analyze":
            return self.start(mrn, lambda: self.analyze(mrn), kind="analyze")
        if action == "refresh" and self.online() and mrn in cohort and mrn.isdigit():
            start, end = values["start"], values["end"]
            period = None
            if start or end:
                try:
                    if date.fromisoformat(start) > date.fromisoformat(end):
                        raise ValueError()
                    period = (start, end)
                except (ValueError, TypeError) as exc:
                    raise ValueError("請設定有效的起迄日。") from exc
            member = next(m for m in members if m["mrn"] == mrn)
            with self.lock:
                batch = self.queue.batches.get(values["cohort"])
                if batch and not batch.paused:
                    return self.queue.command(batch.cohort, members, "refresh", mrn, period)
            return self.start(mrn, lambda: self.refresh(mrn, period, member), cohort=values["cohort"])
        raise ValueError("請確認已選取門診清單病人且帳號可連線。")

    def _records(self, mrn, values):
        version = values.get("version")
        if not isinstance(version, str) or not version:
            raise ValueError("請重新載入病人的病程。")
        result = {"mrn": mrn, "version": version}
        if "event_id" in values:
            result["evidence"] = self.library.evidence(mrn, version, values["event_id"])
        elif "report_id" in values:
            result["history"] = self.library.report_history(mrn, values["report_id"], version=version)
        else:
            result["records"] = self.library.records(mrn, version, date=values.get("date", ""),
                                                     soap_id=values.get("soap_id", ""))
        return result

    def upload(self, request):
        length = int(request.headers.get("Content-Length", "0"))
        if (request.headers.get_content_type() != "application/zip" or request.headers.get("Transfer-Encoding")
                or not 0 < length <= MAX_BUNDLE):
            raise ValueError("請選擇不超過 8 GiB 的舊版 IVI ZIP。")
        request._body_consumed = True
        with self.lock:
            if self.busy():
                raise ValueError("請先停止或等候現有作業完成。")
            self.library.folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.library.folder) as tmp:
                from pathlib import Path
                path = Path(tmp) / "input.zip"
                with path.open("wb") as out:
                    while length:
                        block = request.rfile.read(min(length, 1024**2))
                        if not block:
                            raise ValueError("檔案傳輸不完整。")
                        out.write(block)
                        length -= len(block)
                loaded = self.library.import_zip(path)
                self.capture.stop()
                return {"loaded": loaded}

    def asset(self, params):
        key = params.get("id", "")
        if not re.fullmatch("[a-f0-9]{64}", key):
            raise ValueError("附件編號無效。")
        body, mime = self.library.blob(params.get("mrn", ""), key)
        if mime == "application/pdf" and "page" in params:
            return pdf_asset(body, params["page"])
        return body, mime


def dispatch(request, app, path, *, readonly=False):
    action = path.removeprefix("/api/analysis/retina/")
    if readonly and action not in {"list", "read", "records", "status"}:
        raise ValueError("唯讀資料庫無法寫入，請建立可編輯副本。")
    if action == "import":
        result = app.retina.upload(request)
    else:
        result = app.retina.handle(action, request.read_json())
    request.reply(200, result)
