"""Offline end-to-end tests. Only the synthetic SDK and loopback UI run here."""
from __future__ import annotations

import json
import shutil
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import date
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import BadZipFile, ZipFile

from vghks_sdk import PortalCredentials
from vghks_sdk.models import BinaryAsset, PdfAttachmentRef, SoapRecord

from tools.retina_downloader import DEMO_MRNS, patient_list
from vghks_bot.retina_download import demo
from vghks_bot.retina_download.archive import export_zip, filtered, verify_zip
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_download.portal import SkipPatient, connect
from vghks_bot.retina_download.server import Server


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def run_job(self, *, account="tester", selected=None, inject=lambda sdk: None):
        def connector(login, controller):
            cm = demo.connect(login, controller)
            with cm as sdk:
                inject(sdk)
            return cm

        job = Job(self.folder, DEMO_MRNS, connector=connector)
        job.action("start", {"username": account, "password": "password-marker"})
        with job.cv:
            self.assertTrue(job.cv.wait_for(lambda: job.state["phase"] != "scan", 8))
            self.assertEqual(job.state["phase"], "choose", job.state)
            names = [o["name"] for o in job.state["options"] if o["selected"]]
            self.assertEqual(len(names), 3)
            with self.assertRaises(ValueError):
                job.action("download", {"selected": ["unauthorized"]})
            job.action("download", {"selected": names if selected is None else selected})
        job.thread.join(15)
        self.assertEqual(job.state["phase"], "ready", job.state)
        return job

    def test_scoped_zip_portable_and_restricted_to_this_selection(self):
        job = self.run_job()
        job.action("export", {})
        job.thread.join(10)
        self.assertEqual(job.state["phase"], "done")
        moved = self.folder / "copied.zip"
        shutil.copyfile(job.state["output"], moved)
        manifest = verify_zip(moved)
        self.assertEqual(len(manifest["patients"]), 4)
        with ZipFile(moved) as z:
            self.assertEqual(len(z.namelist()), 53)
            for summary in manifest["patients"]:
                raw = z.read(summary["path"])
                self.assertNotIn(b"password-marker", raw)
                self.assertNotIn(b'"_links"', raw)
                self.assertNotIn(b'"img_url"', raw)
                data = json.loads(raw)
                self.assertEqual(len(data["visits"]), 2)
                self.assertEqual(len(data["files"]), 12)
                self.assertTrue(all(v["visit"]["section_code"] == "70" for v in data["visits"]))
                self.assertEqual([v["name"] for v in data["orders"] if v["selection"] == "unselected"],
                                 ["OCT", "OCT"])
                for other in DEMO_MRNS:
                    if other != summary["mrn"]:
                        self.assertNotIn(other.encode(), raw)
                for row in data["orders"]:
                    for item in row["attachments"]:
                        self.assertEqual(manifest["files"][item["path"]]["sha256"], item["sha256"])
        wrong = self.folder / "wrong-summary.zip"
        with ZipFile(moved) as src, ZipFile(wrong, "w") as dest:
            manifest["patients"][0]["mrn"] = "OTHER"
            dest.writestr("manifest.json", json.dumps(manifest))
            for name in manifest["files"]:
                dest.writestr(name, src.read(name))
        with self.assertRaises(BadZipFile):
            verify_zip(wrong)
        with ZipFile(moved, "a") as z:
            z.writestr("unrelated", b"unexpected")
        with self.assertRaises(BadZipFile):
            verify_zip(moved)
        # The old cohort cache must not cause previously selected attachments to leak.
        empty = self.run_job(selected=[])
        self.assertTrue(all(not p["files"] for p in empty.result[1]))
        self.assertGreater(empty.state["cached"], 0)

    def test_cache_reuses_successes_only_and_detects_tampering(self):
        attempts = Mock(wraps=demo._image)

        def inject(sdk):
            sdk.orders.download_pacs_image = attempts

        first = self.run_job(inject=inject)
        self.assertEqual(attempts.call_count, 48)
        root, records, _ = first.result
        damaged = root / records[2]["files"][0]["path"]
        damaged.write_bytes(b"x" * damaged.stat().st_size)
        first.action("export", {})
        first.thread.join(10)
        self.assertEqual(first.state["phase"], "ready")
        self.assertFalse(list(self.folder.rglob("*.zip")))
        second = self.run_job(inject=inject)
        self.assertEqual(second.state["issues"], 0)
        self.assertEqual(attempts.call_count, 49)
        self.run_job(account="another", inject=inject)
        self.assertEqual(attempts.call_count, 97)

    def test_unverified_patient_and_foreign_soap_never_exported(self):
        def inject(sdk):
            sdk.records.get_visit_cases = lambda mrn: demo._visits("OTHER" if mrn == DEMO_MRNS[0] else mrn)
            sdk.records.get_soap = lambda case: demo._soap(replace(case, mrn="OTHER"))
        job = self.run_job(inject=inject)
        results = job.result[1]
        self.assertEqual(results[0]["status"], "skipped")
        self.assertNotIn("OTHER", json.dumps(results))
        for result in results[1:]:
            self.assertTrue(all(v["soap"] is None for v in result["visits"]))
            self.assertEqual(result["status"], "partial")
        self.assertEqual(self.run_job().state["issues"], 0)

    def test_resume_across_login_and_day_refreshes_empty_and_changed_sources(self):
        orders = Mock(wraps=demo._orders)
        soap = Mock(side_effect=lambda case: SoapRecord(case, ()) if case.case_no == "1" else demo._soap(case))

        def attempt(day, session, source):
            def inject(sdk):
                sdk.records.get_visit_cases = lambda mrn: [
                    replace(c, detail_params={"hid": session, "dbSource": source}) for c in demo._visits(mrn)
                ]
                sdk.records.get_soap = soap
                sdk.orders.get_case_orders = orders

            with patch("vghks_bot.retina_download.archive.today", return_value=day), \
                    patch("vghks_bot.retina_download.collect.today", return_value=day):
                return self.run_job(inject=inject, selected=[])

        attempt(date(2026, 1, 1), "session-A", "A")
        self.assertEqual((orders.call_count, soap.call_count), (8, 8))
        soap.side_effect = demo._soap
        updated = attempt(date(2026, 1, 2), "session-B", "A")
        self.assertEqual((orders.call_count, soap.call_count), (8, 12))
        self.assertTrue(all(row["counts"]["soap"] == 2 for row in updated.result[1]))
        attempt(date(2026, 1, 2), "session-C", "B")
        self.assertEqual((orders.call_count, soap.call_count), (16, 20))
        attempt(date(2026, 1, 11), "session-D", "B")
        self.assertEqual((orders.call_count, soap.call_count), (24, 28))

    def test_scanned_only_soap_reuses_pdf_and_excludes_foreign_reference(self):
        fetch = Mock(return_value=BinaryAsset(b"%PDF-1.4\nsynthetic\n%%EOF", "application/pdf"))

        def scan(case):
            mrn = "OTHER" if case.mrn == DEMO_MRNS[0] else case.mrn
            ref = PdfAttachmentRef(mrn, f"//HFS01_1A0/OPG/{mrn}/REQ/scan.pdf")
            return SoapRecord(case, (), scanned_pdf_refs=(ref,))

        def inject(sdk):
            sdk.orders.download_pdf = fetch
            sdk.records.get_soap = scan

        job = self.run_job(inject=inject, selected=[])
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(job.result[1][0]["status"], "partial")
        self.assertEqual(job.result[1][0]["files"], [])
        for row in job.result[1][1:]:
            self.assertEqual(row["counts"]["soap"], 2)
            self.assertEqual(row["counts"]["pdfs"], 1)
            self.assertEqual(len(row["files"]), 1)
            for visit in row["visits"]:
                self.assertEqual(visit["soap"]["attachments"], row["files"])

    def test_selected_exam_with_text_only_is_flagged_for_review(self):
        def inject(sdk):
            sdk.orders.get_order_report = lambda ref: replace(demo._report(ref), pacs_refs=())

        job = self.run_job(inject=inject)
        for row in job.result[1]:
            self.assertEqual(row["status"], "partial")
            self.assertEqual(len(row["issues"]), 6)
            self.assertTrue(all(i["code"] == "NO_DOWNLOADABLE_ATTACHMENT" for i in row["issues"]))

    def test_simultaneous_exports_keep_existing_zip_and_each_other(self):
        def export(batch):
            patients = [{"mrn": str(batch * 10 + n), "status": "skipped", "issues": [],
                         "counts": {}, "files": [], "date_range": []} for n in range(1, 5)]
            return export_zip(self.folder, self.folder, patients, [], demo=False)

        with patch("vghks_bot.retina_download.archive.timestamp", return_value="2026-01-02T03:04:05.000000+08:00"):
            original = self.folder / "Retina-2026-01-02T030405-000000.zip"
            original.write_bytes(b"existing")
            with ThreadPoolExecutor(max_workers=3) as pool:
                paths = list(pool.map(export, range(3)))
            self.assertEqual(original.read_bytes(), b"existing")
            self.assertEqual(len(set(paths)), 3)
            for batch, path in enumerate(paths):
                rows = verify_zip(path)["patients"]
                self.assertEqual([r["mrn"] for r in rows], [str(batch * 10 + n) for n in range(1, 5)])

    def test_fixed_cohort_rejects_interactive_roster_changes(self):
        job = Job(self.folder, DEMO_MRNS, connector=demo.connect)
        with self.assertRaises(ValueError):
            job.action("roster", {"mrns": "11 22 33 44"})
        self.assertEqual(job.mrns, DEMO_MRNS)
        self.assertEqual(job.state["phase"], "idle")
        with Server(job) as server:
            self.assertNotIn(b'id="roster"', server.panel)
            self.assertIn(b'data-count="reviews"', server.panel)

    def test_nonclinical_fields(self):
        data = {"subjective": "s/p IVI-E2", "nested": [{"HID": "one", "password": "two",
                "file_path": "local", "cookie": "three", "url": "url", "img_url": "img"}]}
        self.assertEqual(filtered(data, export=True), {"subjective": "s/p IVI-E2", "nested": [{}]})
        with self.assertRaises(ValueError):
            patient_list("10 11 12 10")

    def test_access_requires_explicit_choice_and_can_be_skipped(self):
        job = Job(self.folder, DEMO_MRNS)
        job.current = DEMO_MRNS[0]
        with connect(PortalCredentials("demo", "demo"), job) as sdk:
            form = SimpleNamespace(inputs=(("value(smr_hhisnum)", job.current, "hidden"),),
                                   offered_reasons={"1A", "B"})
            transport = sdk._runtime.transport
            self.assertEqual(transport.policy.min_delay_seconds, 2)
            self.assertEqual(transport.policy.max_delay_seconds, 4)
            html = ('<form id="addForm"><input name="valueA(cause)" type="checkbox" value="1A"> '
                    '<span>範例甲</span><br><label><input type="CHECKBOX" name="valueA(cause)" '
                    'value="B">範例乙</label></form>')
            transport.text(SimpleNamespace(content=html.encode(), headers={"Content-Type": "text/html;charset=utf-8"}))
            self.assertEqual(transport.labels, {"1A": "範例甲", "B": "範例乙"})
            with patch("vghks_sdk.adapters.prq_context.PrqPatientContext._submit_access_review_raw") as submit:
                for adapter, choice in [(sdk.records._adapter, "B"), (sdk.orders._adapter, "")]:
                    def answer(code=choice):
                        with job.cv:
                            job.cv.wait_for(lambda: job.state.get("access"), 2)
                            job.action("access", {"id": job.state["access"]["id"], "code": code})
                    thread = threading.Thread(target=answer)
                    thread.start()
                    if choice:
                        adapter._submit_access_review_raw(form)
                        submit.assert_called_once_with(form, "B")
                    else:
                        with self.assertRaises(SkipPatient):
                            adapter._submit_access_review_raw(form)
                        self.assertEqual(submit.call_count, 1)
                    thread.join(2)

    def test_local_api_rejects_wrong_origins_and_tokens(self):
        job = Job(self.folder, DEMO_MRNS, connector=demo.connect)
        with Server(job) as server:
            thread = threading.Thread(target=server.run)
            thread.start()
            try:
                for origin, token, status in [("https://other.invalid", server.token, 403),
                                              (server.origin, "invalid", 403),
                                              (server.origin, server.token, 200)]:
                    with closing(HTTPConnection(*server.server_address, timeout=3)) as conn:
                        conn.request("POST", "/api/state", "{}", headers={
                            "Content-Type": "application/json", "Origin": origin, "X-Token": token})
                        response = conn.getresponse()
                        self.assertEqual(response.status, status)
                        self.assertEqual(b"DEMO1" in response.read(), status == 200)
            finally:
                job.action("exit", {})
                thread.join(3)
