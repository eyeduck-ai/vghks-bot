"""Root account API; all clinical routes require an explicit workspace prefix."""
from __future__ import annotations

import hmac
import re
import secrets
import threading
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .activity import search as search_activity
from .biometry import biometry_variant
from .google_sheets import SheetError, SheetUnavailable
from .jobs import BusyError
from .launcher import CHALLENGE_HEADER, REOPEN_HEADER, REOPEN_PATH, signature, valid_token
from .patient_handoff import public_document
from .request_gate import RequestGate
from .server import RESOURCE_QUERY, STATIC, Handler, LocalServer
from .storage import StorageError
from .surgery_schedule import EBOARD_URL
from .workbench import snapshot, status


class BotServer(LocalServer):
    def __init__(self, port, application, database_manager=None):
        self.variant = biometry_variant()
        super().__init__(port, application)
        self.RequestHandlerClass = BotHandler
        self.database_manager = database_manager
        self.request_gate = RequestGate()
        # This credential follows the server, including when its database changes.
        self.launcher_token = secrets.token_urlsafe(32)


class BotHandler(Handler):
    server_version = "VGHKSBot"

    def send_header(self, keyword, value):
        if keyword == "X-Frame-Options":
            value = "SAMEORIGIN"
        elif keyword == "Content-Security-Policy":
            value = value.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
            if "default-src 'self'" in value and not getattr(self.server.application, "eye_offline", False):
                # Only the intranet board may join our own comparison frames.
                board = urlsplit(EBOARD_URL)
                value += f"; frame-src 'self' {board.scheme}://{board.netloc}"
        super().send_header(keyword, value)

    def scope(self, path):
        found = re.fullmatch(r"/api/accounts/([a-f0-9]{32})(/.*)", path)
        if not found:
            return None
        return self.server.application.workspace(found[1]), "/api" + found[2]

    def failure(self, exc):
        if isinstance(exc, (ValueError, BusyError)):
            self.reply(409 if isinstance(exc, BusyError) else 400, {"error": str(exc)})
        elif isinstance(exc, SheetUnavailable):
            self.reply(503, {"error": str(exc), "code": "sheets_unavailable", "retryable": True})
        elif isinstance(exc, SheetError):
            self.reply(502, {"error": str(exc)})
        elif isinstance(exc, StorageError):
            self.reply(500, {"error": str(exc)})
        else:
            self.reply(500, {"error": "操作未完成，已保存資料保留。"})

    def do_GET(self):
        if not urlsplit(self.path).path.startswith("/api/"):
            self._get()
            return
        try:
            with self.server.request_gate.lease():
                self._get()
        except BusyError as exc:
            self.failure(exc)

    def _get(self):
        if not self.local_request():
            return
        url = urlsplit(self.path)
        if url.path == REOPEN_PATH:
            challenge = self.headers.get(CHALLENGE_HEADER)
            proof = self.headers.get(REOPEN_HEADER, "")
            if (not valid_token(challenge) or not re.fullmatch(r"[a-f0-9]{64}", proof)
                    or not hmac.compare_digest(proof, signature(self.server.launcher_token, challenge))):
                self.reply(401, {"error": "請由 EXE 開啟的頁面進入。"})
                return
            if self.server.application.closing:
                self.reply(503, {"error": "程式正在結束。"})
                return
            launch_token = self.server.application.launch_token
            signed_launch = challenge + ":" + launch_token
            variant = self.server.variant
            self.reply(200, {"application": "VGHKS-bot", "launch_token": launch_token, "variant": variant,
                             "proof": signature(self.server.launcher_token, signed_launch),
                             "variant_proof": signature(self.server.launcher_token, signed_launch + ":" + variant)})
            return
        assets = {"/": ("bot.html", "text/html; charset=utf-8"),
                  "/bot.js": ("bot.js", "text/javascript; charset=utf-8"),
                  "/account-switcher.js": ("account-switcher.js", "text/javascript; charset=utf-8"),
                  "/local-session.js": ("local-session.js", "text/javascript; charset=utf-8"),
                  "/review-history.js": ("review-history.js", "text/javascript; charset=utf-8"),
                  "/review-paging.js": ("review-paging.js", "text/javascript; charset=utf-8"),
                  "/registration-history.js": ("registration-history.js", "text/javascript; charset=utf-8"),
                  "/review-handoff.js": ("review-handoff.js", "text/javascript; charset=utf-8"),
                  "/scan-browser.js": ("scan-browser.js", "text/javascript; charset=utf-8"),
                  "/file-compare.js": ("file-compare.js", "text/javascript; charset=utf-8"),
                  "/utility-dock.js": ("utility-dock.js", "text/javascript; charset=utf-8"),
                  "/capture-progress.js": ("capture-progress.js", "text/javascript; charset=utf-8"),
                  "/utility-dock.css": ("utility-dock.css", "text/css; charset=utf-8"),
                  "/report-gallery.js": ("report-gallery.js", "text/javascript; charset=utf-8"),
                  "/report-gallery.css": ("report-gallery.css", "text/css; charset=utf-8"),
            "/clinical-ui.js": ("clinical-ui.js", "text/javascript; charset=utf-8"),
            "/clinical-ui.css": ("clinical-ui.css", "text/css; charset=utf-8"),
            "/library-data.js": ("library-data.js", "text/javascript; charset=utf-8"),
                  "/cataract-numeric.js": ("cataract-numeric.js", "text/javascript; charset=utf-8"),
                  "/file-compare.css": ("file-compare.css", "text/css; charset=utf-8"),
                  "/adaptive-identifiers.js": ("adaptive-identifiers.js", "text/javascript; charset=utf-8"),
                  "/review-notes.js": ("review-notes.js", "text/javascript; charset=utf-8"),
                  "/task-activity.js": ("task-activity.js", "text/javascript; charset=utf-8"),
                  "/soap-view.js": ("soap-view.js", "text/javascript; charset=utf-8"),
                  "/palette.css": ("palette.css", "text/css; charset=utf-8"),
                  "/app-design.css": ("app-design.css", "text/css; charset=utf-8"),
                  "/entry-layout.css": ("entry-layout.css", "text/css; charset=utf-8"),
                  "/choices.js": ("choices.js", "text/javascript; charset=utf-8"),
                  "/dialog-dismiss.js": ("dialog-dismiss.js", "text/javascript; charset=utf-8"),
                  "/choices.css": ("choices.css", "text/css; charset=utf-8"),
                  "/databases.js": ("databases.js", "text/javascript; charset=utf-8"),
                  "/approvals.js": ("approvals.js", "text/javascript; charset=utf-8"),
                  "/monitor-ui.js": ("monitor-ui.js", "text/javascript; charset=utf-8"),
                  "/tool-workspace.js": ("tool-workspace.js", "text/javascript; charset=utf-8"),
                  "/sheet-sync-ui.js": ("sheet-sync-ui.js", "text/javascript; charset=utf-8"),
                  "/sheet-management.js": ("sheet-management.js", "text/javascript; charset=utf-8"),
                  "/sheet-connection.js": ("sheet-connection.js", "text/javascript; charset=utf-8"),
                  "/sheet-management.css": ("sheet-management.css", "text/css; charset=utf-8"),
                  "/earnings.js": ("earnings.js", "text/javascript; charset=utf-8"),
                  "/surgery-system.js": ("surgery-system.js", "text/javascript; charset=utf-8"),
                  "/surgery-system.css": ("surgery-system.css", "text/css; charset=utf-8"),
                  "/progress.js": ("progress.js", "text/javascript; charset=utf-8"),
                  "/progress.css": ("progress.css", "text/css; charset=utf-8"),
                  "/tool-bridge.js": ("tool-bridge.js", "text/javascript; charset=utf-8"),
                  "/tools": ("index.html", "text/html; charset=utf-8")}
        assets.update({
            f"/review-{name}.svg": (f"review-{name}.svg", "image/svg+xml")
            for name in ("report-current", "report-history", "orders-current", "orders-history",
                         "visits-history", "registration-records", "tag-add", "note-add", "scan-current")
        })
        if url.path in assets:
            name, mime = assets[url.path]
            # Versioned UI icons contain no clinical data and can be reused
            # across patients. HTML, scripts and clinical responses stay fresh.
            versioned_icon = (mime == "image/svg+xml"
                              and parse_qs(url.query).get("v") == [__version__])
            body = (STATIC / name).read_bytes()
            if url.path == "/tools":
                account = parse_qs(url.query, keep_blank_values=True).get("account", [""])[0]
                if re.fullmatch(r"[a-f0-9]{32}", account):
                    if parse_qs(url.query).get("module") == ["retina"]:
                        body = (STATIC / "retina.html").read_bytes()
                    elif parse_qs(url.query).get("module") == ["glaucoma"]:
                        body = (STATIC / "glaucoma.html").read_bytes()
                    elif parse_qs(url.query).get("module") == ["eyeExport"]:
                        body = (STATIC / "eye-export.html").read_bytes()
                    # Apply the embedded layout before deferred scripts or API reads.
                    body = body.replace(b"<body>", b'<body class="tool-embedded tool-starting">', 1)
            self.reply(200, body, mime=mime,
                       cache_control="private, max-age=31536000, immutable" if versioned_icon else "no-store")
            return
        if not url.path.startswith("/api/"):
            return super().do_GET()
        resource = re.fullmatch(r"/api/accounts/[a-f0-9]{32}/(?:analysis/asset|reviews/diagnostics/export)", url.path)
        if not self.authorized(resource=resource is not None):
            return
        try:
            if url.path == "/api/bootstrap":
                self.reply(200, self.server.application.bootstrap())
                return
            if url.path == "/api/databases":
                if not self.server.database_manager:
                    raise ValueError("資料庫管理未啟用。")
                self.reply(200, self.server.database_manager.listing())
                return
            scoped = self.scope(url.path)
            if scoped is None:
                self.reply(404, {"error": "請使用帳號工作區 API。"})
                return
            workspace, path = scoped
            params = {k: v[0] for k, v in parse_qs(url.query).items() if k != RESOURCE_QUERY}
            if path == "/api/workbench":
                self.reply(200, snapshot(workspace, compact=params.get("compact") == "1"))
            elif path == "/api/status":
                value = status(workspace, params.get("watch", "").split(","), params.get("run", ""))
                if params.get("capture") == "1":
                    from .capture_status import summary

                    value["local_capture"] = summary(workspace)
                self.reply(200, value)
            elif path == "/api/activity":
                self.reply(200, search_activity(workspace, params))
            elif path == "/api/sheet-sync/status":
                self.reply(200, workspace.sheet_sync.status())
            elif path == "/api/sheet-management/status":
                self.reply(200, workspace.sheet_management.status())
            elif path == "/api/tasks/detail":
                self.reply(200, workspace.review.task(params.get("id"), summary=params.get("summary") == "1"))
            elif path == "/api/reviews/diagnostics/export":
                self.reply(200, workspace.diagnostics.export(params), mime="application/zip",
                           filename="VGHKS-debug.zip")
            else:
                self.dispatch_get(workspace, path, params)
        except Exception as exc:
            self.failure(exc)

    def do_POST(self):
        try:
            with self.server.request_gate.lease(exclusive=urlsplit(self.path).path.startswith("/api/databases/")):
                self._post()
        except BusyError as exc:
            self.failure(exc)

    def _post(self):
        if not self.local_request():
            return
        path = urlsplit(self.path).path
        root = self.server.application
        if path != "/api/session" and not self.authorized(mutation=True):
            return
        try:
            if path.startswith("/api/databases/"):
                manager = self.server.database_manager
                if manager is None:
                    raise ValueError("資料庫管理未啟用。")
                if path == "/api/databases/import-eye":
                    if self.headers.get("X-Database-Context") != root.context_token:
                        raise ValueError("資料庫已切換，請重新載入頁面。")
                    if (self.headers.get_content_type() != "application/zip"
                            or self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1):
                        raise ValueError("請選擇眼科資料打包產生的 ZIP。")
                    self._body_consumed = True
                    result = manager.import_eye(self.rfile, int(self.headers["Content-Length"]))
                else:
                    result = manager.handle(path.removeprefix("/api/databases/"), self.read_json())
                self.server.application = manager.current
                self.reply(200, result)
                return
            scoped = self.scope(path) if path.startswith("/api/accounts/") and re.match(r"/api/accounts/[a-f0-9]{32}/", path) else None
            if scoped:
                workspace, local = scoped
                if self.server.database_manager and self.headers.get("X-Database-Context") != root.context_token:
                    raise ValueError("資料庫已切換，請重新載入頁面。")
                if root.eye_offline and (local in {
                        "/api/reviews/pacs/open", "/api/accounts/save", "/api/analysis/start", "/api/tasks/start",
                        "/api/analysis/surgery/preview", "/api/analysis/surgery/apply",
                        "/api/analysis/surgery/locations", "/api/analysis/surgery/check"}
                        or local.startswith(("/api/sheet-sync/", "/api/sheet-management/", "/api/analysis/google/"))
                        and local not in {"/api/sheet-sync/status", "/api/sheet-management/status", "/api/analysis/google/sources"}):
                    raise ValueError("眼科離線測試資料庫僅使用已匯入的資料，無法連線查詢或同步。")
                if local == "/api/tools/focus":
                    self.reply(200, workspace.gateway.set_focus(self.read_json()))
                    return
                if local.startswith("/api/analysis/retina/"):
                    from .retina_workbench import dispatch

                    dispatch(self, workspace, local, readonly=root.read_only)
                    return
                readonly_routes = {"/api/lists", "/api/library/search", "/api/library/record", "/api/patient-tags/search",
                    "/api/reviews/patients", "/api/reviews/patient", "/api/reviews/notes/page", "/api/reviews/notes/summary", "/api/sets/read", "/api/sets/search",
                    "/api/library/data/read", "/api/library/data/preview-delete",
                    "/api/reviews/results", "/api/reviews/history/read", "/api/reviews/history/export", "/api/reviews/notes/read", "/api/extensions/read", "/api/analysis/results", "/api/analysis/raw",
                    "/api/analysis/cohorts", "/api/analysis/google", "/api/analysis/google/sources", "/api/analysis/cataract/status", "/api/analysis/surgery/candidates", "/api/analysis/surgery/history",
                    "/api/analysis/cataract/biometry", "/api/analysis/glaucoma/status",
                    "/api/analysis/glaucoma/read", "/api/analysis/glaucoma/soap", "/api/analysis/glaucoma/source",
                    "/api/analysis/export", "/api/analysis/export/read",
                    "/api/approvals/enter", "/api/approvals/overview", "/api/approvals/results", "/api/approvals/detail", "/api/approvals/tracking",
                    "/api/earnings/overview", "/api/earnings/detail", "/api/earnings/export",
                    "/api/approvals/cases", "/api/approvals/sync-history", "/api/approvals/history",
                    "/api/reviews/diagnostics", "/api/performance", "/api/performance/export",
                    "/api/reviews/notes/search", "/api/activity", "/api/tools/state", "/api/surgery/overview",
                    "/api/eye-export/source", "/api/eye-export/status", "/api/eye-export/download", "/api/eye-export/local",
                    "/api/sheet-sync/status", "/api/sheet-management/status"}
                if root.read_only and local not in readonly_routes:
                    raise ValueError("目前是唯讀檢閱；請建立可編輯副本後操作。")
                if local == "/api/eye-export/download":
                    with workspace.eye_export.download(self.read_json()) as (file, name, missing):
                        self.asset_reply(file, "application/zip", filename=name, download=True,
                                         headers={"X-VGHKS-Archive-Missing": str(missing)})
                    return
                if local.startswith("/api/eye-export/"):
                    routes = {"source": workspace.eye_export.source, "status": workspace.eye_export.status,
                              "local": workspace.eye_export.local,
                              "prioritize": workspace.eye_export.prioritize}
                    action = routes.get(local.removeprefix("/api/eye-export/"))
                    if not action:
                        raise ValueError("眼科資料操作不正確。")
                    self.reply(200, action(self.read_json()))
                    return
                if local in {"/api/analysis/glaucoma/read", "/api/analysis/glaucoma/soap",
                             "/api/analysis/glaucoma/source", "/api/analysis/glaucoma/save",
                             "/api/analysis/glaucoma/extract", "/api/analysis/glaucoma/verify",
                             "/api/analysis/glaucoma/capture"}:
                    from .glaucoma import handle

                    self.reply(200, handle(workspace, local.rsplit("/", 1)[1], self.read_json()))
                    return
                if local == "/api/performance":
                    from .performance import overview
                    self.read_json()
                    self.reply(200, overview(workspace))
                    return
                if local == "/api/performance/export":
                    from .performance_export import export

                    bundle, filename = export(workspace, self.read_json())
                    self.reply(200, bundle, mime="application/zip", filename=filename)
                    return
                if local == "/api/reviews/history/export":
                    with workspace.review.history.archive(self.read_json()) as (path, name, files, missing):
                        self.asset_reply(path, "application/zip", filename=name, download=True,
                                         headers={"X-VGHKS-Archive-Files": str(files),
                                                  "X-VGHKS-Archive-Missing": str(missing)})
                    return
                if local == "/api/reviews/notes/search":
                    self.reply(200, workspace.review.search_notes(self.read_json()))
                    return
                if local == "/api/surgery/overview":
                    self.reply(200, workspace.surgery_schedule.overview(self.read_json()))
                    return
                if local.startswith("/api/sheet-sync/"):
                    routes = {"settings": workspace.sheet_sync.settings, "run": workspace.sheet_sync.run,
                              "status": workspace.sheet_sync.status, "review": workspace.sheet_sync.review,
                              "retry": workspace.sheet_sync.retry}
                    method = routes.get(local.removeprefix("/api/sheet-sync/"))
                    if method is None:
                        raise ValueError("刀表同步功能不存在。")
                    self.reply(200, method(self.read_json()))
                    return
                if local.startswith("/api/sheet-management/"):
                    routes = {name: getattr(workspace.sheet_management, name)
                              for name in ("status", "refresh", "preview", "apply", "check", "report")}
                    method = routes.get(local.removeprefix("/api/sheet-management/"))
                    if method is None:
                        raise ValueError("刀表管理功能不存在。")
                    self.reply(200, method(self.read_json()))
                    return
                if local.startswith("/api/approvals/"):
                    routes = {"enter": workspace.approvals.tracker.enter,
                              "overview": lambda _: workspace.approvals.overview(), "results": workspace.approvals.results,
                              "detail": workspace.approvals.detail, "tracking": workspace.approvals.tracker.overview,
                              "tracking/preferences": workspace.approvals.tracker.preferences,
                              "tracking/change": workspace.approvals.tracker.change,
                              "cases": workspace.approvals.cases, "sync-history": workspace.approvals.sync_history,
                              "history": lambda v: {"observations": workspace.approvals.history(v.get("apply_seq"))}}
                    method = routes.get(local.removeprefix("/api/approvals/"))
                    if method is None:
                        raise ValueError("審查功能不存在。")
                    self.reply(200, method(self.read_json()))
                    return
                if local.startswith("/api/earnings/"):
                    routes = {"overview": workspace.earnings.overview, "detail": workspace.earnings.detail,
                              "credentials": workspace.earnings.save_credentials, "forget": workspace.earnings.forget,
                              "export": workspace.earnings.export, "delete": workspace.earnings.delete,
                              "monitor": workspace.earnings.monitor.preferences}
                    method = routes.get(local.removeprefix("/api/earnings/"))
                    if method is None:
                        raise ValueError("薪資業績功能不存在。")
                    self.reply(200, method(self.read_json()))
                    return
                if local in {"/api/start", "/api/lists/browse", "/api/fetch", "/api/analysis/start"} and not workspace.gateway.online:
                    raise ValueError("請先登入此帳號，再使用網路功能。")
                custom = {"/api/sets/save", "/api/sets/delete", "/api/sets/cohort", "/api/draft/save",
                          "/api/reviews/patients", "/api/reviews/patient", "/api/reviews/notes/page", "/api/reviews/notes/summary", "/api/sets/read", "/api/sets/search",
                          "/api/tasks/start", "/api/tasks/stop", "/api/reviews/results", "/api/reviews/history/read", "/api/reviews/pacs/open",
                          "/api/reviews/notes/read", "/api/reviews/notes/save", "/api/reviews/notes/clear", "/api/reviews/reclassify",
                          "/api/reviews/preferences", "/api/accounts/save", "/api/extensions/read"}
                custom |= {"/api/reviews/diagnostics", "/api/tools/state", "/api/tools/state/save", "/api/tools/handoff", "/api/tools/handoff/remove"}
                if local in {"/api/accounts/delete", "/api/shutdown", "/api/session"}:
                    raise ValueError("此操作需使用帳號入口。")
                if local not in custom:
                    self.dispatch_post(workspace, local, self.read_json())
                    return
                values = self.read_json()
                review = workspace.review
                if local == "/api/reviews/diagnostics":
                    result = workspace.diagnostics.query(values)
                elif local == "/api/tools/state":
                    result = review.tool_state()
                elif local == "/api/tools/state/save":
                    result = review.save_tool_state(values)
                elif local == "/api/tools/handoff":
                    result = review.handoff(values)
                elif local == "/api/tools/handoff/remove":
                    result = review.remove_handoff(values)
                elif local == "/api/sets/save":
                    result = review.save_set(values)
                elif local == "/api/sets/read":
                    result = public_document(review.db.get("set", values.get("id")))
                elif local == "/api/sets/search":
                    result = {"sets": review.db.set_summaries(values.get("q", ""))}
                elif local == "/api/sets/cohort":
                    result = review.cohort(values)
                elif local == "/api/sets/delete":
                    with workspace.lock:
                        workspace.eye_export.check_removal(set_id=values.get("id"))
                        review.db.delete("set", values.get("id"))
                    result = {"ok": True}
                elif local == "/api/draft/save":
                    result = review.db.save("draft", {**values, "id": "current"})
                elif local == "/api/tasks/start":
                    result = review.start(values)
                elif local == "/api/tasks/stop":
                    result = review.stop(values.get("id"))
                elif local == "/api/reviews/results":
                    result = review.results(values)
                elif local == "/api/reviews/patients":
                    result = review.pages.page(values)
                elif local == "/api/reviews/patient":
                    result = review.pages.patient(values)
                elif local == "/api/reviews/notes/page":
                    result = review.pages.notes(values)
                elif local == "/api/reviews/notes/summary":
                    result = review.pages.notes(values, summary=True)
                elif local == "/api/reviews/history/read":
                    result = review.history.read(values)
                elif local == "/api/reviews/pacs/open":
                    result = workspace.pacs.open(values)
                elif local == "/api/reviews/notes/read":
                    result = review.read_notes(values)
                elif local == "/api/reviews/notes/save":
                    result = review.save_note(values)
                elif local == "/api/reviews/notes/clear":
                    result = review.clear_notes(values)
                elif local == "/api/reviews/reclassify":
                    result = review.reclassify(values.get("id"))
                elif local == "/api/reviews/preferences":
                    result = review.preferences(values)
                elif local == "/api/extensions/read":
                    kind = values.get("kind")
                    if kind not in {"numeric", "registrations", "profile"}:
                        raise ValueError("資料類型不正確。")
                    key = values.get("record_id") if kind == "numeric" else values.get("mrn")
                    if kind == "numeric":
                        workspace.library_record(key)
                    result = {"data": review.read_profile(values) if kind == "profile" else
                              review.read_numeric(values) if kind == "numeric" else review.db.get(kind, key, required=False)}
                else:
                    # The embedded comparison UI can save date preferences but
                    # cannot change workspace identity or bypass root login.
                    for item in values.get("accounts", []):
                        if item.get("id") != workspace.account_id or item.get("username") != workspace.username or item.get("password"):
                            raise ValueError("請從帳號選單更新登入資訊。")
                    result = workspace.save_accounts(values)
                self.reply(200, result)
                return
            values = self.read_json()
            if root.read_only and path not in {"/api/session", "/api/accounts/activate", "/api/accounts/offline", "/api/shutdown"}:
                raise ValueError("目前是唯讀檢閱；請建立可編輯副本後操作。")
            if path == "/api/session":
                self.establish_session(root, values)
            elif path == "/api/accounts/login":
                self.reply(200, root.login(values))
            elif path == "/api/accounts/activate":
                self.reply(200, root.activate(values.get("id")))
            elif path == "/api/accounts/offline":
                self.reply(200, root.offline(values.get("id")))
            elif path == "/api/accounts/logout":
                self.reply(200, root.logout(values.get("id")))
            elif path == "/api/accounts/forget":
                self.reply(200, root.forget(values.get("id")))
            elif path == "/api/concurrency":
                self.reply(200, root.set_concurrency(values.get("value")))
            elif path == "/api/shutdown":
                root.request_close()
                self.reply(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self.reply(404, {"error": "找不到此功能。"})
        except Exception as exc:
            self.failure(exc)
