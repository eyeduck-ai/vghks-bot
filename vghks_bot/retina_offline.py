"""Local-only viewer. No clinical credentials or hospital connections."""
from __future__ import annotations

import secrets
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .biometry import biometry_variant
from .retina_workbench import RetinaWorkbench, dispatch
from .server import STATIC, WORKSPACE_ASSETS, Handler, LocalServer
from .settings import today


class Offline:
    def __init__(self, folder):
        self.retina = RetinaWorkbench(folder)
        self.launch_token = secrets.token_urlsafe(32)
        self.session_token = secrets.token_urlsafe(32)
        self.csrf_token = secrets.token_urlsafe(32)
        self.stopped = threading.Event()
        self.last_seen = time.monotonic()

    def bootstrap(self):
        return {"csrf": self.csrf_token, "today": today().isoformat(), "biometry_variant": biometry_variant()}


class ViewerHandler(Handler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            if self.local_request():
                self.reply(200, (STATIC / "retina-workspace.html").read_bytes(), mime="text/html; charset=utf-8")
        elif url.path == "/tools" and url.query == "module=retina":
            if self.local_request():
                self.reply(200, (STATIC / "retina.html").read_bytes(), mime="text/html; charset=utf-8",
                           same_origin_frame=True)
        elif url.path == "/api/analysis/asset" and parse_qs(url.query).get("retina") != ["1"]:
            self.reply(404, {})
        elif url.path in {*WORKSPACE_ASSETS, "/favicon.svg", "/app-design.css", "/retina-workspace.js",
                          "/api/bootstrap", "/api/analysis/asset", "/local-session.js", "/clinical-ui.js", "/clinical-ui.css",
                          "/retina.js", "/retina-shell.js", "/retina-export.js", "/retina.css", "/retina-gallery.css",
                          "/clinical-image-viewer.js", "/clinical-timeline.js", "/clinical-time-window.js", "/clinical-time-window.css", "/clinical-export.js", "/clinical-paper.css",
                          "/retina-paper.css", "/retina-shell.css", "/retina-trend.css", "/retina-trend.js"}:
            super().do_GET()
        else:
            self.reply(404, {})

    def do_POST(self):
        if not self.local_request():
            return
        app = self.server.application
        path = urlsplit(self.path).path
        if path == "/api/session":
            return super().do_POST()
        if not self.authorized(mutation=True):
            return
        app.last_seen = time.monotonic()
        try:
            if path == "/api/shutdown":
                self.reply(200, {"ok": True})
                app.stopped.set()
            elif path.startswith("/api/analysis/retina/"):
                dispatch(self, app, path)
            else:
                self.reply(404, {})
        except (ValueError, KeyError, TypeError) as exc:
            self.reply(400, {"error": str(exc) if type(exc) is ValueError else "請檢查操作內容。"})
        except Exception:
            self.reply(500, {"error": "作業未完成，請確認磁碟空間和權限。"})


def main():
    from contextlib import nullcontext

    folder = (Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd() / "dist")
    folder = folder / "Retina-workspace"
    lock = nullcontext()
    if sys.platform == "win32":
        from tools.retina_downloader import single_instance
        lock = single_instance(folder)
    try:
        with lock, LocalServer(0, Offline(folder)) as server:
            app = server.application
            server.RequestHandlerClass = ViewerHandler
            url = server.origin + "/#" + app.launch_token
            if "--no-browser" in sys.argv:
                if sys.stdout is not None:
                    print(url, flush=True)
                else:
                    with open(1, "w", encoding="ascii", closefd=False) as pipe:
                        print(url, file=pipe, flush=True)
            else:
                webbrowser.open(url)
            server.timeout = 0.5
            try:
                while not app.stopped.is_set():
                    if time.monotonic() - app.last_seen > 900 and not app.retina.status()["active"]:
                        break
                    server.handle_request()
            finally:
                app.retina.stop(wait=True)
    except OSError:
        if sys.platform == "win32" and "--no-browser" not in sys.argv:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "請確認未重複執行，且所在資料夾可寫入。",
                                              "IVI 分析", 48)
        return 1
    return 0
