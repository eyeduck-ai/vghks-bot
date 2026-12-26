"""Verify both local boundaries using a synthetic archive and loopback only."""
import json
import threading
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from tools.glaucoma_viewer import default_archives
from tools.retina_downloader import DEMO_MRNS, sample
from vghks_bot.glaucoma_offline import Offline, ViewerServer
from vghks_bot.retina_download.job import Job, glaucoma_roster
from vghks_bot.server import resource_token


class RosterTests(unittest.TestCase):
    def test_approved_roster_only_changes_before_login_and_retains_zeros(self):
        connector = Mock()
        job = Job(Path("."), (), connector=connector, glaucoma=True)
        with self.assertRaises(ValueError):
            job.action("start", {"username": "demo", "password": "demo"})
        state = job.action("roster", {"mrns": "００１１，22\r\n33 44、55"})
        self.assertEqual([p["mrn"] for p in state["patients"]], ["0011", "22", "33", "44", "55"])
        for raw in ("", "0", "100 0100", "12ab", "0123456789012", None, ["12"], " ".join(map(str, range(1, 22)))):
            with self.assertRaises(ValueError):
                job.action("roster", {"mrns": raw})
        self.assertEqual(job.action("state", {}), state)
        job.action("roster", {"mrns": "0022"})
        self.assertEqual(job.mrns, ("0022",))
        self.assertEqual(len(glaucoma_roster("\n".join(map(str, range(1, 21))))), 20)
        job.state["phase"] = "choose"
        for locked in (job, Job(Path("."), DEMO_MRNS), Job(Path("."), DEMO_MRNS[:2], demo=True, glaucoma=True)):
            with self.assertRaises(ValueError):
                locked.action("roster", {"mrns": "11"})
        connector.assert_not_called()


class LocalFixture:
    with_retina = False

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.data = sample(self.folder, glaucoma=True)
        self.picker = Mock(return_value=self.data)
        self.retina = sample(self.folder / "retina") if self.with_retina else None
        self.app = self.enterContext(closing(Offline(self.data, picker=self.picker, retina_path=self.retina)))
        self.server = self.enterContext(ViewerServer(self.app))
        thread = threading.Thread(target=self.server.serve_forever, args=(.03,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.headers = {"Origin": self.server.origin, "Content-Type": "application/json"}
        response = self.request("/api/session", {"token": self.app.launch_token})
        self.headers["X-VGHKS-Session"] = response["session"]
        config = self.request("/api/bootstrap")
        self.headers.update({"X-CSRF-Token": config["csrf"], "X-Database-Context": config["context"]})
        self.base = self.app.base + "/analysis/glaucoma/"
        self.scope = {"cohort_id": config["cohort"], "mrn": "DEMO1"}

    def request(self, path, values=None, *, status=200, headers=None):
        with closing(HTTPConnection(*self.server.server_address, timeout=6)) as conn:
            conn.request("GET" if values is None else "POST", path,
                         None if values is None else json.dumps(values),
                         headers=self.headers if headers is None else headers)
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            data = response.read()
            return json.loads(data) if response.getheader("Content-Type").startswith("application/json") else data


class StandaloneTests(LocalFixture, unittest.TestCase):
    def test_local_default_is_explicit_and_never_scans(self):
        self.assertEqual(default_archives(self.folder), (None, None))
        config = self.folder / "Glaucoma-Viewer.local.json"
        for ref in (self.data, self.data.relative_to(self.folder)):
            config.write_text(json.dumps({"archive": str(ref)}), encoding="utf-8-sig")
            self.assertEqual(default_archives(self.folder), (self.data, None))
        for settings in (None, {}, {"archive": 1}, {"archive": "wrong.txt"}, {"archive": "bad:stream.zip"}):
            config.write_text(json.dumps(settings), encoding="utf-8")
            with self.assertRaises(ValueError):
                default_archives(self.folder)

    def test_pdf_pages_require_authorized_attachment_and_session(self):
        from io import BytesIO

        from pypdfium2 import PdfDocument

        report = self.request(self.base+"read", self.scope)["dates"][0]["reports"][0]
        params = {**self.scope, "context": self.app.context, "glaucoma": "1", "report_id": report["id"],
                  "id": report["images"][0]["digest"]}
        url = self.app.base + "/analysis/asset?" + urlencode(params)
        self.request(url + "&page=all", headers={}, status=401)
        self.request(url + "&page=all&context=old", status=404)
        with closing(PdfDocument.new()) as doc, BytesIO() as stream:
            for size in (50, 100):
                doc.new_page(size, 60).close()
            doc.save(stream)
            pdf = stream.getvalue()
        with patch.object(self.app.archive, "asset", return_value=(pdf, "application/pdf")):
            self.assertEqual(self.request(url + "&page=0"), {"pages": 2})
            self.request(url + "&page=3", status=400)
            first = self.request(url + "&preview=1")
            second = self.request(url + "&page=2")
            self.assertNotEqual(first, second)
            pages = self.request(url + "&page=all")
            frames = b"".join(len(page).to_bytes(4, "big") + page for page in [first, second])
            self.assertEqual(pages, (2).to_bytes(4, "big") + frames)

    def test_extraction_only_updates_the_open_session(self):
        view = self.request(self.base + "read", self.scope)
        self.assertEqual(view["ocr"], {"auto": False, "enabled": True, "editable": False})
        report = next(r for day in view["dates"] for r in day["reports"] if r["kind"] == "oct" and r["images"])
        params = dict(self.scope, report_id=report["id"], id=report["images"][0]["digest"])
        with patch("vghks_bot.glaucoma_vision.analyze", return_value={"status": "unsupported", "metrics": []}) as read:
            one = self.request(self.base + "extract", params)
            self.assertEqual(self.request(self.base + "extract", params), one)
            read.assert_called_once()
            self.request(self.base + "verify", params, status=404)
            self.request(self.base + "extract", dict(params, mrn="DEMO2"), status=400)
        self.assertTrue(self.app.captures)
        self.app.replace(self.data)
        self.assertEqual(self.app.captures, {})

    def test_viewer_only_serves_authorized_local_reads(self):
        self.assertFalse(self.request(self.base + "read", self.scope)["can_edit"])
        self.request(self.base + "save", self.scope, status=404)
        self.request("/api/bootstrap", headers={}, status=401)
        self.request("/api/session", {"token": "no"}, status=401)
        self.request(self.base + "read", self.scope, headers={**self.headers, "X-CSRF-Token": "no"}, status=403)
        self.request(self.base + "read", self.scope, headers={**self.headers, "Origin": "https://foreign.invalid"}, status=403)
        self.request(self.base + "read", {**self.scope, "mrn": "DEMO3"}, status=400)
        self.request(self.base + "read", {**self.scope, "cohort_id": "wrong"}, status=404)
        for route in (self.base + "queue", self.base + "eye", "/api/start", "/api/accounts/save"):
            self.request(route, self.scope, status=404)
        status = self.request(self.base + "status", self.scope)
        self.assertFalse(status["online"])
        self.assertEqual(len(status["members"]), 2)
        self.picker.assert_not_called()

    def test_switch_keeps_previous_on_error_and_rejects_old_references(self):
        course = self.request(self.base + "read", self.scope)
        day = course["dates"][0]
        report = day["reports"][0]
        visit = day["visits"][0]
        note = {**self.scope, "visit_id": visit["id"], "updated_at": visit["updated_at"]}
        self.assertTrue(self.request(self.base + "soap", note)["soap"])
        params = {**self.scope, "context": self.app.context, "glaucoma": "1", "report_id": report["id"],
                  "id": report["images"][0]["digest"], "access": resource_token(self.app.session_token)}
        url = self.app.base + "/analysis/asset?" + urlencode(params)
        self.assertEqual(self.request(url, headers={"Range": "bytes=0-2"}, status=206), b"\xff\xd8\xff")
        self.request(url + "&access=wrong", headers={}, status=401)
        self.request(url + "&mrn=DEMO2", headers={}, status=404)
        self.request("/api/open", {"path": "untrusted"}, status=400)
        self.picker.assert_not_called()
        self.picker.side_effect = [None, self.folder / "missing.zip", self.data]
        original = self.app.context
        self.assertEqual(self.request("/api/open", {})["context"], original)
        self.request("/api/open", {}, status=400)
        self.assertTrue(self.request(url, headers={}))
        self.assertNotEqual(self.request("/api/open", {})["context"], original)
        self.request(url, status=404)
        self.request(self.base + "soap", note, status=409)


class JointViewerTests(LocalFixture, unittest.TestCase):
    with_retina = True

    def test_glaucoma_edits_are_authorized_scoped_and_memory_only(self):
        before = self.data.read_bytes()
        course = self.request(self.base + "read", self.scope)
        self.assertTrue(course["can_edit"])
        change = {"type": "surgery", "date": "2020-02-29", "kind": "iridotomy", "eye": "OD"}
        data = {**self.scope, "manual_version": course["manual_version"], "change": change}
        route = self.base + "save"
        self.request(route, data, headers={**self.headers, "X-CSRF-Token": "wrong"}, status=403)
        self.request(route, data, headers={**self.headers, "X-Database-Context": "wrong"}, status=409)
        self.request(route, {**data, "cohort_id": "wrong"}, status=404)
        for mrn in ("DEMO2", "DEMO3"):
            self.request(route, {**data, "mrn": mrn}, status=400)
        updated = self.request(route, data)
        self.assertEqual(self.request(self.base + "read", self.scope), updated)
        item, = [e for day in updated["dates"] for e in day["events"] if e.get("manual")]
        self.assertEqual((item["source"], item["label"]), ("manual", "Iridotomy"))
        self.request(route, data, status=400)
        self.assertEqual(self.data.read_bytes(), before)
        self.assertNotIn(item["id"], str(self.app.archive.read("DEMO1")))
        with closing(Offline(self.data, retina_path=self.retina)) as fresh:
            self.assertEqual(fresh.manual, {})
            for day in course["dates"]:
                for report in day["reports"]:
                    report.pop("capture_version", None)
            self.assertEqual(fresh.archive.read("DEMO1")["dates"], course["dates"])

    def test_separate_manifests_and_session_only_ivi_edits(self):
        from vghks_bot.retina_case import all_images

        config = self.folder / "Glaucoma-Viewer.local.json"
        config.write_text(json.dumps({"archive": str(self.data), "retina_archive": str(self.retina)}), "utf-8")
        self.assertEqual(default_archives(self.folder), (self.data, self.retina))
        self.assertEqual(self.request("/api/bootstrap")["retina_count"], 4)
        self.assertIn(b"retina.js", self.request("/tools?module=retina"))
        self.assertIn(b"ClinicalImageViewer", self.request("/clinical-image-viewer.js"))
        base = "/api/analysis/retina/"
        self.assertEqual(len(self.request(base + "list", {})["stored"]), 4)
        self.assertEqual(len(self.request(self.base + "status", self.scope)["members"]), 2)
        self.request(self.base + "read", {**self.scope, "mrn": "DEMO3"}, status=400)
        values = {"mrn": "DEMO3", "lazy_records": True}
        view = self.request(base + "read", values)
        img = next(iter(all_images(view)))
        params = {"retina": "1", "mrn": "DEMO3", "id": img["asset"], "context": self.app.context}
        url = "/api/analysis/asset?" + urlencode(params)
        self.assertTrue(self.request(url))
        self.request(url, headers={}, status=401)
        self.request(url + "&glaucoma=1", status=404)
        self.request(url + "&context=wrong", status=404)
        self.request(self.app.base + "/analysis/asset?" + urlencode(params), status=404)
        self.request(base + "read", values, headers={**self.headers, "X-Database-Context": "wrong"}, status=409)
        self.request(base + "read", values, headers={**self.headers, "X-CSRF-Token": "wrong"}, status=403)
        for action in ("import", "queue", "refresh", "reviews", "access"):
            self.request(base + action, values, status=404)
        self.request("/api/open", {}, status=404)
        self.picker.assert_not_called()
        changed = self.request(base + "save", {**values, "version": view["version"],
                               "change": {"kind": "image", "eye": "OD", "id": img["id"]}})
        self.assertNotEqual(changed["version"], view["version"])
        self.assertIsNone(self.app.retina.library.path)
        with closing(Offline(self.data, retina_path=self.retina)) as fresh:
            self.assertEqual(fresh.retina.library.read("DEMO3")["version"], view["version"])
        self.assertFalse(list(self.folder.rglob("retina.sqlite3")))

    def test_wrong_archive_type_cannot_mix_patients(self):
        with self.assertRaises(ValueError):
            Offline(self.data, retina_path=self.data)
        self.assertEqual(len(self.request(self.base + "status", self.scope)["members"]), 2)
