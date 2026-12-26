"""Exercise the real loopback BotServer with a test-owned application."""
import json
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from threading import Thread

from async_helpers import join_threads

from vghks_bot.bot_server import BotServer


class BotClient:
    def __init__(self, server, *, database_context):
        self.server = server
        self.database_context = database_context

    def request(self, path, data=None, *, auth=True, csrf=True, headers=None):
        """Read the current session for each request. Explicit headers override defaults."""
        app = self.server.application
        fields = {}
        if auth:
            fields["X-VGHKS-Session"] = app.session_token
        if csrf:
            fields["X-CSRF-Token"] = app.csrf_token
        if self.database_context:
            fields["X-Database-Context"] = app.context_token
        if isinstance(data, bytes):
            fields["Content-Type"] = "application/zip"
        elif data is not None:
            fields["Content-Type"] = "application/json"
            data = json.dumps(data, ensure_ascii=False).encode()
        if headers:
            fields.update(headers)
        with closing(HTTPConnection(*self.server.server_address, timeout=5)) as connection:
            connection.request("GET" if data is None else "POST", path, data, fields)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    def read(self, *args, **kwargs):
        status, _, body = self.request(*args, **kwargs)
        return status, body

    def json(self, *args, **kwargs):
        status, body = self.read(*args, **kwargs)
        return status, json.loads(body)


@contextmanager
def serve_bot(app, *, database_context=False):
    """Leave the temporary database and application lifetime to the calling test."""
    with BotServer(0, app) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        try:
            yield BotClient(server, database_context=database_context)
        finally:
            server.shutdown()
            join_threads((worker,), label="local HTTP server exit", preserve_error=True)
