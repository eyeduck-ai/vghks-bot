"""Local preview of verified glaucoma and optional IVI archives. No hospital connection."""
from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__, glaucoma_capture, glaucoma_manual
from .downloads import filename as download_filename
from .glaucoma import annotate
from .glaucoma_archive import GlaucomaArchive
from .retina_workbench import RetinaWorkbench
from .server import STATIC, WORKSPACE_ASSETS, Handler, LocalServer
from .settings import today

ASSETS = frozenset({
    *WORKSPACE_ASSETS, "/favicon.svg", "/app-design.css", "/local-session.js",
    "/clinical-ui.js", "/clinical-ui.css", "/file-compare.js", "/file-compare.css",
    "/utility-dock.js", "/utility-dock.css", "/clinical-image-viewer.js", "/clinical-timeline.js",
    "/retina.js", "/retina-shell.js", "/retina-export.js", "/retina.css", "/retina-gallery.css",
    "/retina-paper.css", "/retina-trend.css", "/retina-trend.js",
    "/soap-view.js", "/retina-shell.css", "/glaucoma-events.js", "/glaucoma.js", "/glaucoma.css",
    "/clinical-time-window.js", "/clinical-time-window.css", "/clinical-export.js", "/clinical-paper.css",
    "/glaucoma-export.js", "/glaucoma-paper.css", "/glaucoma-capture.js",
    "/glaucoma-trend.js", "/glaucoma-trend.css", "/glaucoma-workspace.js",
})


def pick_archive():
    """Ask Windows for an existing ZIP. The loopback API never accepts a local path."""
    import ctypes as c
    from ctypes import wintypes as w

    class OpenFileName(c.Structure):
        _fields_ = [
            ("lStructSize", w.DWORD), ("hwndOwner", w.HWND), ("hInstance", w.HINSTANCE),
            ("lpstrFilter", w.LPCWSTR), ("lpstrCustomFilter", w.LPWSTR), ("nMaxCustFilter", w.DWORD),
            ("nFilterIndex", w.DWORD), ("lpstrFile", w.LPWSTR), ("nMaxFile", w.DWORD),
            ("lpstrFileTitle", w.LPWSTR), ("nMaxFileTitle", w.DWORD), ("lpstrInitialDir", w.LPCWSTR),
            ("lpstrTitle", w.LPCWSTR), ("Flags", w.DWORD), ("nFileOffset", w.WORD),
            ("nFileExtension", w.WORD), ("lpstrDefExt", w.LPCWSTR), ("lCustData", w.LPARAM),
            ("lpfnHook", c.c_void_p), ("lpTemplateName", w.LPCWSTR), ("pvReserved", c.c_void_p),
            ("dwReserved", w.DWORD), ("FlagsEx", w.DWORD),
        ]

    dialog = OpenFileName()
    buf = c.create_unicode_buffer(32768)
    dialog.lStructSize = c.sizeof(dialog)
    dialog.lpstrFile = c.cast(buf, w.LPWSTR)
    dialog.nMaxFile = len(buf)
    dialog.lpstrFilter = "青光眼資料包 (*.zip)\0*.zip\0\0"
    dialog.lpstrTitle = "開啟青光眼下載器匯出的 ZIP"
    # Explorer, existing path/file, keep cwd, hide read-only checkbox, no Recent Files entry.
    dialog.Flags = 0x80000 | 0x1000 | 0x800 | 0x8 | 0x4 | 0x02000000
    library = c.WinDLL("comdlg32")
    if library.GetOpenFileNameW(c.byref(dialog)):
        return Path(buf.value)
    if library.CommDlgExtendedError():
        raise ValueError("無法開啟選檔視窗。可將 ZIP 直接拖到檢閱器 EXE。")
    return None


class Offline:
    def __init__(self, path, *, picker=pick_archive, retina_path=None):
        self.picker = picker
        self.stopped = threading.Event()
        self.lock = threading.RLock()
        self.switching = threading.Lock()
        self.launch_token, self.session_token, self.csrf_token = (secrets.token_urlsafe(32) for _ in range(3))
        self.archive = self.retina = None
        self.retina_count = 0
        self.replace(path)
        if retina_path is not None:
            try:
                self.retina = RetinaWorkbench(None)
                library = self.retina.library
                members = library.import_zip(retina_path)
                self.retina_count = len(members)
                # Quick laterality only. CST recognition stays an explicit user action.
                for mrn in members:
                    library.analyze(mrn, ocr=False, progress=lambda *_: None, cancel=self.stopped)
            except Exception:
                self.close()
                raise

    def replace(self, path):
        new = GlaucomaArchive(path)
        with self.lock:
            if self.stopped.is_set():
                new.close()
                raise ValueError("檢閱器已結束。")
            if self.archive:
                self.archive.close()
            self.archive = new
            self.manual = {}
            self.captures = {}
            self.context = secrets.token_urlsafe(24)
            self.account = secrets.token_hex(16)
            self.cohort = secrets.token_hex(16)
            self.base = f"/api/accounts/{self.account}"
            self.last_seen = time.monotonic()

    def bootstrap(self):
        self.last_seen = time.monotonic()
        return {"version": __version__, "account": self.account, "cohort": self.cohort,
                "context": self.context, "csrf": self.csrf_token, "read_only": True, "online": False,
                "today": today().isoformat(), "count": len(self.archive.members), "demo": self.archive.demo,
                "retina_count": self.retina_count,
                "partial": sum(p["status"] != "completed" for p in self.archive.members)}

    def close(self):
        with self.lock:
            self.stopped.set()
            self.manual.clear()
            self.captures.clear()
            self.archive.close()
        if self.retina:
            self.retina.stop(wait=True)
            self.retina.library.close()


class ViewerHandler(Handler):
    def do_GET(self):
        if not self.local_request():
            return
        url = urlsplit(self.path)
        params = {k: v[0] for k, v in parse_qs(url.query).items() if len(v) == 1}
        path = url.path
        app = self.server.application
        if path == "/":
            return self.reply(200, (STATIC / "glaucoma-workspace.html").read_bytes(), mime="text/html; charset=utf-8")
        if path == "/glaucoma-workspace.js":
            return self.reply(200, (STATIC / path[1:]).read_bytes(), mime="text/javascript; charset=utf-8")
        if path in ASSETS:
            return super().do_GET()
        if path == "/tools" and url.query == "module=retina" and app.retina:
            return self.reply(200, (STATIC / "retina.html").read_bytes(), mime="text/html; charset=utf-8",
                              same_origin_frame=True)
        if path == "/api/analysis/asset":
            if (not app.retina or params.get("retina") != "1" or "glaucoma" in params
                    or params.get("context") != app.context):
                return self.reply(404, {})
            return super().do_GET()
        if path == "/tools" and params.get("module") == "glaucoma":
            page = (STATIC / "glaucoma.html").read_bytes().replace(b"<body>", b'<body class="tool-embedded tool-starting">')
            return self.reply(200, page, mime="text/html; charset=utf-8", same_origin_frame=True)
        with app.lock:
            resource = path == app.base + "/analysis/asset"
            if not self.authorized(resource=resource):
                return
            if path in {"/api/bootstrap", app.base + "/bootstrap"}:
                return self.reply(200, app.bootstrap())
            if (not resource or params.get("glaucoma") != "1" or params.get("context") != app.context
                    or params.get("cohort_id") != app.cohort):
                return self.reply(404, {})
            try:
                data, mime = app.archive.asset(params.get("mrn"), params.get("report_id"), params.get("id"))
                app.last_seen = time.monotonic()
            except ValueError:
                return self.reply(404, {"error": "無法核對附件。"})
        if mime == "application/pdf" and ("page" in params or params.get("preview") == "1"):
            return self.glaucoma_pdf_reply(data, params.get("page", "1"))
        self.asset_reply(data, mime, filename=download_filename(params.get("name", "附件"), mime),
                         download=params.get("download") == "1")

    def dispatch_post(self, app, path, values):
        if path == "/api/session":
            return self.establish_session(app, values)
        if path == "/api/open":
            if app.retina:
                return self.reply(404, {})
            if values or not app.switching.acquire(blocking=False):
                raise ValueError("請使用檔案選擇視窗，每次只開啟一份 ZIP。")
            try:
                if self.headers.get("X-Database-Context") != app.context:
                    raise ValueError("資料包已切換。")
                path = app.picker()
                if path is not None:
                    app.replace(path)
                with app.lock:
                    return self.reply(200, app.bootstrap())
            finally:
                app.switching.release()
        base = app.base + "/analysis/glaucoma/"
        if path == base + "extract" or (app.retina and path == base + "verify"):
            result = glaucoma_capture.offline(app, path.rsplit("/", 1)[1], values,
                                              self.headers.get("X-Database-Context"))
            return self.reply(200, result)
        with app.lock:
            if self.headers.get("X-Database-Context") != app.context:
                return self.reply(409, {"error": "資料包已切換，請重新整理。"})
            app.last_seen = time.monotonic()
            if path == "/api/shutdown":
                self.reply(200, {"ok": True})
                app.stopped.set()
                return
            if app.retina and path.startswith("/api/analysis/retina/"):
                action = path.removeprefix("/api/analysis/retina/")
                if action not in {"list", "status", "read", "records", "save", "analyze", "stop"} or values.get("cohort"):
                    return self.reply(404, {})
                return self.reply(200, app.retina.handle(action, values))
            if not path.startswith(base) or values.get("cohort_id") != app.cohort:
                return self.reply(404, {})
            mrn = values.get("mrn")
            if path == base + "status":
                members = [{**row, "data_revision": app.manual[row["mrn"]]["version"]}
                           if row["mrn"] in app.manual else row for row in app.archive.members]
                self.reply(200, {"members": members, "online": False,
                                 "queue": {"state": "idle", "pending": []}})
            elif path == base + "read" or (app.retina and path == base + "save"):
                course = app.archive.read(mrn)
                scope = (app.context, app.account, app.cohort, mrn)
                document = app.manual.get(mrn, {})
                if path == base + "save":
                    document = glaucoma_manual.changed(scope, document, values)
                    app.manual[mrn] = document
                glaucoma_capture.project(course, scope, app.retina is not None, cache=app.captures.get(mrn, {}))
                self.reply(200, annotate(course, scope, document, app.retina is not None))
            elif path == base + "soap":
                self.reply(200, app.archive.soap(mrn, values.get("visit_id"), values.get("updated_at")))
            else:
                self.reply(404, {})


class ViewerServer(LocalServer):
    def __init__(self, app):
        super().__init__(0, app)
        self.RequestHandlerClass = ViewerHandler

    def run(self):
        self.timeout = 0.5
        app = self.application
        while not app.stopped.is_set() and (app.switching.locked() or time.monotonic() - app.last_seen < 900):
            self.handle_request()
