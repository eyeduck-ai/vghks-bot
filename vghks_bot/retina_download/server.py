"""Loopback-only, one-time session. No file serving, remote clients or request logs."""
from __future__ import annotations

import json
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from vghks_sdk.core.errors import SDKError


class Server(ThreadingHTTPServer):
    def __init__(self, job):
        directory = Path(__file__).parent
        palette = (directory.parent / "static" / "palette.css").read_bytes()
        self.panel = (directory / "panel.html").read_bytes().replace(b"/* palette.css */", palette, 1)
        self.job = job
        self.token = secrets.token_urlsafe(32)
        self.last_seen = time.monotonic()
        super().__init__(("127.0.0.1", 0), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.authority
        self.url = self.origin + "/#" + self.token

    def run(self):
        self.timeout = 0.5
        try:
            while not self.job.stopping.is_set() and time.monotonic() - self.last_seen < 300:
                self.handle_request()
        finally:
            self.job.action("exit", {})
            if self.job.thread:
                self.job.thread.join(timeout=5)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def reply(self, status, data, *, html=False):
        if self.command == "POST" and not getattr(self, "_body_consumed", False):
            # With an unread body Windows may reset the connection before
            # the client receives a 403. Never parse or dispatch rejected data.
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if 0 < size <= 1048576 and not self.headers.get("Transfer-Encoding"):
                    self.connection.settimeout(2)
                    self.rfile.read(size)
            except (OSError, ValueError):
                pass
        payload = data if html else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; "
                         "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.headers.get("Host") != self.server.authority or self.path != "/":
            return self.reply(404, {})
        self.reply(200, self.server.panel, html=True)

    def do_POST(self):
        if (self.headers.get("Host") != self.server.authority
                or self.headers.get("Origin") != self.server.origin
                or not self.path.startswith("/api/")
                or not secrets.compare_digest(self.headers.get("X-Token", "").encode(), self.server.token.encode())
                or self.headers.get_content_type() != "application/json"):
            return self.reply(403, {})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024 * 1024 or self.headers.get("Transfer-Encoding"):
                raise ValueError()
            self._body_consumed = True
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError()
            self.server.last_seen = time.monotonic()
            state = self.server.job.action(self.path.removeprefix("/api/"), data)
        except (ValueError, SDKError, TypeError, RecursionError):
            message = ("請輸入 1 至 20 個不重複的病歷號，每個限 1 至 12 位數字。"
                       if self.path == "/api/roster" and self.server.job.glaucoma else
                       "請確認登入欄位、勾選內容和目前作業階段。")
            return self.reply(400, {"error": message})
        self.reply(200, state)
