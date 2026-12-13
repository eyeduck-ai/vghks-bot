"""Read-only local workspace over a single verified glaucoma archive."""
from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .downloads import filename as download_filename
from .glaucoma import preview_pdf
from .glaucoma_archive import GlaucomaArchive
from .server import STATIC, WORKSPACE_ASSETS, Handler, LocalServer
from .settings import today

ASSETS = frozenset({
    *WORKSPACE_ASSETS, "/favicon.svg", "/app-design.css", "/local-session.js",
    "/clinical-ui.js", "/clinical-ui.css", "/file-compare.js", "/file-compare.css",
    "/utility-dock.js", "/utility-dock.css", "/report-gallery.js", "/report-gallery.css",
    "/soap-view.js", "/retina-shell.css", "/glaucoma.js", "/glaucoma.css",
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
    def __init__(self, path, *, picker=pick_archive):
        self.picker = picker
        self.stopped = threading.Event()
        self.lock = threading.RLock()
        self.switching = threading.Lock()
        self.launch_token, self.session_token, self.csrf_token = (secrets.token_urlsafe(32) for _ in range(3))
        self.archive = None
        self.replace(path)

    def replace(self, path):
        new = GlaucomaArchive(path)
        with self.lock:
            if self.stopped.is_set():
                new.close()
                raise ValueError("檢閱器已結束。")
            if self.archive:
                self.archive.close()
            self.archive = new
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
                "partial": sum(p["status"] != "completed" for p in self.archive.members)}

    def close(self):
        with self.lock:
            self.stopped.set()
            self.archive.close()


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
        if params.get("preview") == "1" and mime == "application/pdf":
            try:
                return self.reply(200, preview_pdf(data), mime="image/png")
            except (ValueError, OSError):
                return self.reply(400, {"error": "無法顯示 PDF 首頁。"})
        self.asset_reply(data, mime, filename=download_filename(params.get("name", "附件"), mime),
                         download=params.get("download") == "1")

    def dispatch_post(self, app, path, values):
        if path == "/api/session":
            return self.establish_session(app, values)
        if path == "/api/open":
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
        with app.lock:
            if self.headers.get("X-Database-Context") != app.context:
                return self.reply(409, {"error": "資料包已切換，請重新整理。"})
            app.last_seen = time.monotonic()
            if path == "/api/shutdown":
                self.reply(200, {"ok": True})
                app.stopped.set()
                return
            base = app.base + "/analysis/glaucoma/"
            if not path.startswith(base) or values.get("cohort_id") != app.cohort:
                return self.reply(404, {})
            mrn = values.get("mrn")
            if path == base + "status":
                self.reply(200, {"members": app.archive.members, "online": False,
                                 "queue": {"state": "idle", "pending": []}})
            elif path == base + "read":
                self.reply(200, app.archive.read(mrn))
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
