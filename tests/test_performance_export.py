"""Portable, aggregate-only metrics. All examples and identifiers here are synthetic."""
import csv
import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from vghks_bot.bot import BotApplication
from vghks_bot.bot_server import BotServer
from vghks_bot.performance import Performance
from vghks_bot.performance_export import export
from vghks_bot.performance_history import BOUNDS_MS, resource_kind
from vghks_bot.request_scheduler import NetworkGate
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import TAIPEI, Settings


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.path / "local.sqlite3"
        self.db.touch()
        self.meter = Performance()
        self.meter.attach(SimpleNamespace(path=self.db), "source")
        self.history = self.meter.history
        self.work = SimpleNamespace(root=SimpleNamespace(gate=SimpleNamespace(maximum=2)),
                                    gateway=SimpleNamespace(performance=self.meter),
                                    settings=Settings(username="PRIVATE-USER", password="PRIVATE-SECRET"))
        self.now = datetime(2026, 12, 13, 12, 15, tzinfo=TAIPEI)
        self.clock = self.enterContext(patch("vghks_bot.performance_history.now", return_value=self.now))

    def read(self, days=30):
        buf, name = export(self.work, {"days": days})
        with ZipFile(BytesIO(buf)) as bundle:
            self.assertEqual(set(bundle.namelist()), {"summary.json", "counts.csv", "timings.csv", "README.txt"})
            files = {key: bundle.read(key).decode("utf-8-sig") for key in bundle.namelist()}
        self.assertNotIn("PRIVATE", name + str(files))
        return (json.loads(files["summary.json"]), list(csv.DictReader(StringIO(files["counts.csv"]))),
                list(csv.DictReader(StringIO(files["timings.csv"]))))

    def test_hourly_merge_unsaved_data_redaction_and_range(self):
        with self.assertRaises(ValueError):
            self.read()
        for days in (0, 2, 31, -1, 1.0, True, "7"):
            with self.assertRaises(ValueError):
                self.read(days)
        for day in (31, 29, 7, 6, 1, 0):
            self.clock.return_value = self.now - timedelta(days=day)
            self.meter.acquisition("network", "review", "PRIVATE-MRN", detail="soap")
            self.meter.observe("background_wait", .15, tool="review", detail="focused")
            self.meter.flush()
            self.assertFalse(self.history.unsaved)
        self.meter.acquisition("cache", "retina", "PRIVATE-MRN", detail="soap")
        self.meter.count("http", detail="PRIVATE-URL")
        self.meter.observe("PRIVATE-TEXT", 1)
        self.meter.observe("background_wait", 3, tool="retina", detail="idle")
        self.assertEqual(self.history.info()["hours"], 5)
        self.assertEqual(self.read(7)[0]["counts"]["network"], 3)
        summary, counts, times = self.read(1)
        self.assertEqual(summary["counts"], {"network": 1, "cache": 1, "cross_tool": 1})
        self.assertEqual(next(r["origin"] for r in counts if r["metric"] == "cross_tool"), "review")
        self.assertEqual(summary["timings"]["background_wait"]["avg_ms"], 1575)
        self.assertEqual({r["detail"] for r in times}, {"idle", "focused"})
        self.meter.flush()
        self.meter.flush()
        self.assertEqual(self.read(1), (summary, counts, times))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM performance_hours_v1").fetchone()[0], 5)
            self.assertNotIn("PRIVATE", str(db.execute("SELECT * FROM performance_hours_v1").fetchall()))
        self.assertEqual(resource_kind(("orders-case:PRIVATE", "PRIVATE")), "orders-case")
        self.assertEqual(resource_kind(("branch", "PRIVATE")), "other")

    def test_all_timing_samples_survive_restart_and_variant_change(self):
        for i in range(300):
            self.meter.observe("transaction", i / 1000)
        self.meter.flush()
        self.meter.attach(SimpleNamespace(path=self.db), "full")
        self.meter.observe("transaction", 360)
        self.meter.flush()
        summary, _, times = self.read()
        self.assertEqual({r["variant"] for r in times}, {"source", "full"})
        self.assertEqual(summary["timings"]["transaction"]["n"], 301)
        self.assertEqual(summary["timings"]["transaction"]["p95_upper_ms"], 300)
        for row in times:
            self.assertEqual(sum(int(row[f"le_{n}"]) for n in BOUNDS_MS) + int(row["overflow"]), int(row["n"]))
        self.meter.attach(SimpleNamespace(path=self.db), "lite", readonly=True)
        self.meter.observe("transaction", 1)
        self.meter.flush()
        self.assertEqual(self.read()[0]["timings"]["transaction"]["n"], 301)

    def test_pending_deltas_survive_failed_flush_no_double_count(self):
        self.meter.count("repairs", 2)
        with patch.object(self.history, "_db", side_effect=sqlite3.OperationalError("busy")):
            self.meter.flush()
            self.assertTrue(self.history.unsaved)
        self.assertEqual(self.read()[0]["counts"]["repairs"], 2)
        self.meter.count("repairs")
        self.meter.flush()
        self.assertFalse(self.history.unsaved)
        self.assertEqual(self.read()[0]["counts"]["repairs"], 3)

    def test_parallel_exports_and_writes_are_consistent(self):
        self.meter.count("repairs")
        def batches():
            for _ in range(10):
                self.meter.count("repairs", 20)
                self.meter.flush()

        with ThreadPoolExecutor(max_workers=3) as pool:
            pending = [pool.submit(batches) for _ in range(2)]
            counts = [self.read()[0]["counts"]["repairs"] for _ in range(10)]
            for task in pending:
                task.result()
        self.assertEqual(sorted(counts), counts)
        self.assertEqual(self.read()[0]["counts"]["repairs"], 401)

    def test_external_database_payload_never_passes_through(self):
        self.meter.count("repairs")
        self.meter.flush()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE performance_hours_v1 SET stats=?", ('[["cache","retina","=PRIVATE","",5]]',))
        with self.assertRaisesRegex(ValueError, "效能歷史"):
            self.read()

    def test_transport_keeps_status_class_and_priority_only(self):
        gate = NetworkGate()
        owner = SimpleNamespace(performance=self.meter, is_focused=lambda kind: kind == "retina")
        cases = iter([429, 200])
        def send(request):
            return SimpleNamespace(status_code=next(cases), history=[])
        transport = SimpleNamespace(session=SimpleNamespace(send=send), is_report_attachment=lambda *_: True)
        gate.bind(transport, owner, background=True, kind="retina")
        for _ in range(2):
            transport.session.send(SimpleNamespace(method="GET", url="PRIVATE-URL"))
        summary, counts, times = self.read()
        self.assertEqual(summary["counts"], {"http_429": 1, "http_2xx": 1, "http": 2, "attachment_http": 2})
        self.assertTrue(all(c["tool"] == "retina" for c in counts))
        self.assertEqual(next(t["detail"] for t in times if t["metric"] == "background_wait"), "focused")

    def test_account_isolation_application_restart_and_scoped_http(self):
        def login(app, name):
            return app.login({"username": name, "password": "PRIVATE"})["account"]["id"]

        app = BotApplication(Settings(), self.path / "app", BotSyntheticSDK)
        self.addCleanup(app.close)
        key, other = login(app, "ONE"), login(app, "TWO")
        workspace = app.workspace(key)
        workspace.gateway.performance.count("repairs", 2)
        app.workspace(other).gateway.performance.count("repairs", 88)
        app.follow_up_tick()
        workspace.gateway.performance.count("repairs")
        app.close()
        app = BotApplication(Settings(), self.path / "app", BotSyntheticSDK)
        self.addCleanup(app.close)
        app.offline(key)
        app.read_only = True
        with BotServer(0, app) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
            thread.start()
            try:
                def request(account, csrf=app.csrf_token):
                    headers = {"X-VGHKS-Session": app.session_token, "X-CSRF-Token": csrf,
                               "Content-Type": "application/json"}
                    with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)) as conn:
                        conn.request("POST", f"/api/accounts/{account}/performance/export", '{"days":7}', headers)
                        response = conn.getresponse()
                        return response.status, dict(response.getheaders()), response.read()
                self.assertNotEqual(request(key, "wrong")[0], 200)
                self.assertNotEqual(request(other)[0], 200)
                status, headers, buf = request(key)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], "application/zip")
                self.assertNotIn(key, headers["Content-Disposition"])
                with ZipFile(BytesIO(buf)) as bundle:
                    self.assertEqual(json.loads(bundle.read("summary.json"))["counts"]["repairs"], 3)
            finally:
                server.shutdown()
                thread.join(5)
