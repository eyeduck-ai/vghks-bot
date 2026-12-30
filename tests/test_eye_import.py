"""Round-trip a complete synthetic batch through the real local database/session boundary."""
from __future__ import annotations

import hashlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

from bot_eye_offline_entry import create_batch

from vghks_bot.bot_server import BotServer
from vghks_bot.databases import DatabaseManager
from vghks_bot.eye_import import MAX_ARCHIVE
from vghks_bot.eye_patient import BASE_OPTIONS, V3_OPTIONS
from vghks_bot.settings import Settings


class EyeImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            archive, cls.mrns = create_batch(Path(directory), cross_specialty=False)
            cls.zip = archive.read_bytes()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.factory = Mock(side_effect=AssertionError("unexpected SDK connection"))
        self.manager = DatabaseManager(temp.name, Settings(), self.factory)
        self.addCleanup(self.manager.close)
        self.original = self.manager.current
        self.origin = self.manager.active_entry

    def edited(self, modify):
        with ZipFile(io.BytesIO(self.zip)) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        index = json.loads(files["manifest.json"])
        rows = index["patients"]
        patients = [json.loads(files[row["path"]]) for row in rows]
        modify(files, patients, index)
        for i, (row, patient) in enumerate(zip(rows, patients, strict=True), 1):
            body = json.dumps(patient).encode()
            files[f"patients/{i:04}/patient.json"] = body
            row.update(size=len(body), sha256=hashlib.sha256(body).hexdigest(),
                       status=patient["status"], issues=patient["issues"])
        index["incomplete_count"] = sum(row["status"] != "ready" for row in rows)
        files["manifest.json"] = json.dumps(index).encode()
        stream = io.BytesIO()
        with ZipFile(stream, "w") as archive:
            for name, body in files.items():
                archive.writestr(name, body)
        return stream.getvalue()

    def test_import_with_session_isolated_database_and_reopen(self):
        with BotServer(0, self.original, self.manager) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
            thread.start()

            def call(route="databases/import-eye", body=self.zip, **headers):
                app = self.manager.current
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                try:
                    request_headers = {"Content-Type": "application/zip" if body is self.zip else "application/json",
                                       "X-VGHKS-Session": app.session_token, "X-CSRF-Token": app.csrf_token,
                                       "X-Database-Context": app.context_token}
                    connection.request("POST", "/api/" + route, body, {**request_headers, **headers})
                    response = connection.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    connection.close()

            try:
                for name, status in [("X-VGHKS-Session", 401), ("X-CSRF-Token", 403), ("X-Database-Context", 400),
                                     ("Content-Type", 400)]:
                    self.assertEqual(call(**{name: "invalid"})[0], status)
                    self.assertIs(self.manager.current, self.original)
                status, response = call()
                self.assertEqual(status, 200, response)
                self.assertEqual(response["summary"], {"patients": 2, "records": 7, "skipped": 0, "partial": 0})
                active = self.manager.active_entry
                app = self.manager.current
                self.assertIs(server.application, app)
                self.assertNotEqual(self.origin, active)
                self.assertTrue(app.bootstrap()["eye_offline"])
                self.assertEqual(call(**{"X-VGHKS-Session": self.original.session_token})[0], 401)
                account, = app.public_accounts()
                self.assertFalse(account["online"] or account["remembered"])
                key = account["id"]
                self.assertEqual(call("accounts/login", b'{"username":"test"}')[0], 400)
                app.offline(key)
                work = app.workspace(key)
                self.assertTrue(work.bootstrap()["eye_offline"] and work.offline_mode)
                for route in ("reviews/pacs/open", "analysis/surgery/apply", "analysis/google/test",
                              "analysis/start", "sheet-sync/run", "tasks/start"):
                    status, response = call("accounts/" + key + "/" + route, b"{}")
                    self.assertEqual(status, 400)
                    self.assertIn("離線測試", response["error"])
                task, = work.review.db.task_summaries()
                self.assertEqual((task["kind"], task["status"], task["progress"]["done"]), ("review", "completed", 2))
                patients = work.review.results({"id": task["id"]})["patients"]
                self.assertEqual([p["mrn"] for p in patients], self.mrns)
                self.assertEqual(sum(len(p["records"]) for p in patients), 7)
                modules = work.review.tool_state()["modules"]
                self.assertEqual(set(modules), {"review", "glaucoma", "cataract", "retina", "surgery"})
                self.assertEqual(len({m["cohort_id"] for m in modules.values()}), 1)
                work.review.db.save("draft", {"id": "current", "tab": "own"})
            finally:
                server.shutdown()
                thread.join()
        self.manager.open_entry(self.origin)
        self.assertFalse(self.manager.current.eye_offline)
        self.assertEqual(self.manager.current.public_accounts(), [])
        for readonly in (False, True):
            self.manager.open_entry(active, readonly=readonly)
            app = self.manager.current
            self.assertTrue(app.eye_offline)
            self.assertEqual(app.activate(key)["status"], "offline")
            self.assertEqual(app.workspace(key).review.db.get("draft", "current")["tab"], "own")
            with self.assertRaisesRegex(ValueError, "離線"):
                app.login({"id": key})
        self.factory.assert_not_called()

    def test_invalid_or_mixed_archive_never_registered(self):
        def broken_file(files, patients, index):
            path = next(name for name in files if "/files/" in name)
            files[path] = b"!" + files[path][1:]

        def wrong_patient(files, patients, index):
            patients[0]["visits"][0]["mrn"] = self.mrns[1]

        def wrong_attachment(files, patients, index):
            attachment = patients[0]["surgeries"][0]["attachments"][0]
            path = attachment["path"].replace("/0001/", "/0002/")
            files[path] = files.pop(attachment["path"])
            attachment["path"] = path

        paths = set((self.manager.home / "datasets").iterdir())
        for modify in (broken_file, wrong_patient, wrong_attachment,
                       lambda f, p, i: f.update({"../escape": b"unsafe"}),
                       lambda f, p, i: i.update(schema="other"),
                       lambda f, p, i: p[1]["profile"].update(mrn=self.mrns[0]),
                       lambda f, p, i: i["patients"][0].update(path="/patient.json"),
                       lambda f, p, i: i["patients"][1].update(mrn=self.mrns[0])):
            with self.subTest(modify=modify):
                data = self.edited(modify)
                with self.assertRaisesRegex(ValueError, "ZIP"):
                    self.manager.import_eye(io.BytesIO(data), len(data))
        for body, length in ((b"", MAX_ARCHIVE + 1), (self.zip[:-100], len(self.zip)), (b"abc", 3)):
            with self.assertRaisesRegex(ValueError, "ZIP"):
                self.manager.import_eye(io.BytesIO(body), length)
        self.assertIs(self.manager.current, self.original)
        self.assertEqual(len(self.manager.catalog["entries"]), 1)
        self.assertEqual(set((self.manager.home / "datasets").iterdir()), paths)
        self.factory.assert_not_called()

    def test_v1_missing_optional_visit_fields_and_denied_patient(self):
        with tempfile.TemporaryDirectory() as directory:
            archive, _ = create_batch(Path(directory), extended=False)
            self.zip = archive.read_bytes()

        def legacy(files, patients, index):
            index["schema"] = "vghks-eye-export-v1"
            index["options"] = {"order_files": True, "surgery_files": True, "all_surgeries": False, "contacts": False}
            for patient in patients:
                patient.update(schema=index["schema"])
                patient.pop("approvals", None)
                patient.pop("scans", None)
                patient.pop("scans_checked_at", None)
            for visit in patients[0]["visits"]:
                visit.pop("lookup_mrn")
            for order in patients[0]["orders"]:
                order.pop("order_type")
                order.pop("case", None)
            patients[0].update(status="partial", issues=[{"part": "patient", "code": "INCOMPLETE_TASK"}])
            patients[1].update(status="forbidden", issues=[{"part": "patient", "code": "READ_FAILED"}])

        body = self.edited(legacy)
        result = self.manager.import_eye(io.BytesIO(body), len(body))
        self.assertEqual(result["summary"], {"patients": 1, "records": 4, "partial": 1, "skipped": 1})
        app = self.manager.current
        key = app.registry.preference("last_account")
        app.offline(key)
        review = app.workspace(key).review
        self.assertIsNone(review.db.get("profile", self.mrns[1], required=False))
        task, = review.db.task_summaries()
        loaded, = review.results({"id": task["id"]})["patients"]
        self.assertEqual(loaded["status"], "partial")
        self.factory.assert_not_called()

    def test_v2_import_with_separate_oct_file_flag(self):
        def v2(files, patients, index):
            index["schema"] = "vghks-eye-export-v2"
            scope = {k: index["options"][k] for k in (*BASE_OPTIONS, "contacts")}
            index["options"] = dict(scope, orders=True, order_files=True, oct=True)
            for patient in patients:
                patient["schema"] = index["schema"]
                for order in patient["orders"]:
                    order.pop("order_type")

        body = self.edited(v2)
        result = self.manager.import_eye(io.BytesIO(body), len(body))
        self.assertEqual(result["summary"], {"patients": 2, "records": 7, "partial": 0, "skipped": 0})
        self.factory.assert_not_called()

    def test_v3_eye_only_without_scan_types(self):
        def v3(files, patients, index):
            index["schema"] = "vghks-eye-export-v3"
            index["options"] = {k: index["options"][k] for k in (*V3_OPTIONS, "contacts")}
            for patient in patients:
                patient["schema"] = index["schema"]
                for scan in patient["scans"]:
                    scan.pop("scan_type", None)

        body = self.edited(v3)
        result = self.manager.import_eye(io.BytesIO(body), len(body))
        self.assertEqual(result["summary"], {"patients": 2, "records": 7, "partial": 0, "skipped": 0})
        self.factory.assert_not_called()

    def test_paused_before_any_data_does_not_open_empty_charts(self):
        def paused(files, patients, index):
            for name in list(files):
                if "/files/" in name:
                    del files[name]
            for patient, row in zip(patients, index["patients"], strict=True):
                row.update(files=0, counts={})
                patient.clear()
                patient.update(schema=index["schema"], mrn=row["mrn"], status="partial", counts={},
                               visits=[], orders=[], surgeries=[], issues=[{"part": "patient", "code": "INCOMPLETE_TASK"}])

        data = self.edited(paused)
        with self.assertRaisesRegex(ValueError, "整批"):
            self.manager.import_eye(io.BytesIO(data), len(data))
        self.assertIs(self.manager.current, self.original)
        self.assertEqual(len(self.manager.catalog["entries"]), 1)
