"""Local-only IVI timeline and PDF export using synthetic notes and blank PDFs."""
import hashlib
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pypdfium2 import PdfDocument
from test_retina_workspace import _serve

from vghks_bot.bot import BotApplication
from vghks_bot.bot_server import BotServer
from vghks_bot.retina_workbench import _pdf_stream
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings


def blank_pdf(count):
    with PdfDocument.new() as doc, BytesIO() as buf:
        for i in range(count):
            doc.new_page(25 + i, 37).close()
        doc.save(buf)
        return buf.getvalue()


class RetinaLazyTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        app = BotApplication(Settings(), self.path, BotSyntheticSDK)
        self.addCleanup(app.close)
        account = app.login({"username": "FIRST", "password": "synthetic"})["account"]["id"]
        self.lib = app.workspace(account).retina.library
        self.analysis = f"/api/accounts/{account}/analysis/"
        self.request = self.enterContext(_serve(BotServer(0, app)))

    def test_separate_note_and_event_payloads_guard_version_and_scope(self):
        visit = {"mrn": "DEMO1", "visit_date": "2025-02-06", "case_type": "O", "section_code": "70"}
        visits = [{"visit": dict(visit, case_no="1"), "soap": {"soap": "s/p IVI-V OS 20250206"}},
                  {"visit": dict(visit, case_no="2"), "soap": {"soap": "another synthetic note"}}]
        self.lib.save_live({"mrn": "DEMO1", "status": "collected", "visits": visits}, self.path)
        status, payload = self.request(self.analysis + "retina/read", {"mrn": "DEMO1", "lazy_records": True})
        self.assertEqual(status, 200)
        view = json.loads(payload)
        self.assertNotIn(b"20250206", payload)
        self.assertNotIn(b"synthetic note", payload)
        self.assertEqual(len(view["records"]), 2)
        self.assertTrue(all(note["lazy"] for note in view["records"]))
        event, = view["events"]
        self.assertTrue(event["lazy_evidence"])
        self.assertNotIn("evidence", event)
        identity = {"mrn": "DEMO1", "version": view["version"]}
        note = dict(identity, date=visit["visit_date"], soap_id="soap-0")
        action = self.analysis + "retina/records"
        details = json.loads(self.request(action, note)[1])
        self.assertEqual([r["text"] for r in details["records"]], [visits[0]["soap"]["soap"]])
        evidence = dict(identity, event_id=event["id"])
        self.assertEqual(json.loads(self.request(action, evidence)[1])["evidence"][0]["soap_id"], "soap-0")
        self.assertEqual(self.request(action, dict(note, mrn="DEMO2"))[0], 400)
        change = dict(kind="event", id=event["id"], date=event["date"], drug="V", eye="OS")
        status, saved = self.request(self.analysis + "retina/save", dict(identity, change=change, lazy_records=True))
        self.assertEqual(status, 200)
        self.assertNotIn(b"20250206", saved)
        for query in (note, evidence, dict(identity, report_id="missing")):
            self.assertEqual(self.request(action, query)[0], 400)

    def test_eight_page_download_reads_one_blob_opens_one_pdf_and_streams_pngs(self):
        pdf = blank_pdf(8)
        file = self.path / "synthetic.pdf"
        file.write_bytes(pdf)
        sha = hashlib.sha256(pdf).hexdigest()
        asset = {"path": file.name, "sha256": sha, "media_type": "application/pdf"}
        self.lib.save_live({"mrn": "DEMO1", "status": "collected", "files": [asset]}, self.path)
        endpoint = f"{self.analysis}asset?retina=1&id={sha}&mrn=DEMO1&page="
        self.assertEqual(self.request(endpoint + "all", auth=False)[0], 401)
        self.assertEqual(self.request(endpoint.replace("DEMO1", "DEMO2") + "all")[0], 404)
        with patch.object(self.lib, "blob", wraps=self.lib.blob) as blobs, \
                patch("pypdfium2.PdfDocument", wraps=PdfDocument) as opened:
            status, payload = self.request(endpoint + "all")
            self.assertEqual(status, 200)
            blobs.assert_called_once_with("DEMO1", sha)
            opened.assert_called_once_with(pdf)
        with BytesIO(payload) as stream:
            self.assertEqual(int.from_bytes(stream.read(4), "big"), 8)
            for _ in range(8):
                size = int.from_bytes(stream.read(4), "big")
                png = stream.read(size)
                self.assertEqual(len(png), size)
                self.assertTrue(png.startswith(b"\x89PNG"))
            self.assertEqual(stream.read(), b"")
        self.assertEqual(json.loads(self.request(endpoint + "0")[1]), {"pages": 8})
        self.assertEqual(self.request(endpoint + "8")[1], png)

    def test_stream_cancel_and_invalid_size_close_document_without_rendering(self):
        for count in (8, 201):
            doc = PdfDocument(blank_pdf(count))
            with patch("pypdfium2.PdfDocument", return_value=doc), \
                    patch("vghks_bot.retina_workbench._pdf_page") as render:
                pages = _pdf_stream(b"synthetic")
                if count < 200:
                    next(pages)
                    pages.close()
                else:
                    with self.assertRaises(ValueError):
                        next(pages)
                render.assert_not_called()
                self.assertFalse(doc.raw)
