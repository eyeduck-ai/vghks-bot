"""Exercise the IVI workbench acquisition and access review with synthetic responses."""
from __future__ import annotations

import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import retina_demo as demo
from vghks_sdk import ParseError, PortalCredentials
from vghks_sdk.models import BinaryAsset, PdfAttachmentRef, SoapRecord

from vghks_bot.bot_gateway import AccountGateway, NetworkGate
from vghks_bot.retina_download.archive import checkpoints, filtered
from vghks_bot.retina_download.clinic import ClinicPatient
from vghks_bot.retina_download.job import Job, Stopped
from vghks_bot.retina_download.portal import SkipPatient, connect
from vghks_bot.settings import Settings

MRN = "SYN1"


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def collect(self, *, account="tester", inject=lambda sdk: None):
        job = Job(self.folder, [MRN])
        with demo.connect(None, job) as sdk, checkpoints(self.folder, account) as cache:
            inject(sdk)
            patient = ClinicPatient(job, sdk, cache, 1, MRN)
            patient.collect_clinic("full", None, None)
            return cache.root, patient.result()

    def test_cache_reuses_successes_only_and_detects_tampering(self):
        attempts = Mock(wraps=demo._image)

        def inject(sdk):
            sdk.orders.download_pacs_image = attempts

        root, row = self.collect(inject=inject)
        self.assertEqual(attempts.call_count, 12)
        damaged = root / row["files"][0]["path"]
        damaged.write_bytes(b"x" * damaged.stat().st_size)
        _, repaired = self.collect(inject=inject)
        self.assertEqual(repaired["issues"], [])
        self.assertEqual(attempts.call_count, 13)
        self.collect(account="another", inject=inject)
        self.assertEqual(attempts.call_count, 25)

    def test_unverified_visits_and_foreign_soap_are_rejected(self):
        def foreign_visits(sdk):
            sdk.records.get_visit_cases = lambda mrn: demo._visits("OTHER")

        with self.assertRaises(ParseError):
            self.collect(inject=foreign_visits)

        def foreign_soap(sdk):
            sdk.records.get_soap = lambda case: demo._soap(replace(case, mrn="OTHER"))

        _, row = self.collect(inject=foreign_soap)
        self.assertNotIn("OTHER", json.dumps(row))
        self.assertTrue(all(v["soap"] is None for v in row["visits"]))
        self.assertEqual(row["status"], "partial")
        self.assertEqual(self.collect()[1]["issues"], [])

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
                return self.collect(inject=inject)[1]

        attempt(date(2026, 1, 1), "session-A", "A")
        self.assertEqual((orders.call_count, soap.call_count), (2, 2))
        soap.side_effect = demo._soap
        updated = attempt(date(2026, 1, 2), "session-B", "A")
        self.assertEqual((orders.call_count, soap.call_count), (2, 3))
        self.assertEqual(updated["counts"]["soap"], 2)
        attempt(date(2026, 1, 2), "session-C", "B")
        self.assertEqual((orders.call_count, soap.call_count), (4, 5))
        attempt(date(2026, 1, 11), "session-D", "B")
        self.assertEqual((orders.call_count, soap.call_count), (6, 7))

    def test_scanned_only_soap_reuses_pdf_and_excludes_foreign_reference(self):
        fetch = Mock(return_value=BinaryAsset(b"%PDF-1.4\nsynthetic\n%%EOF", "application/pdf"))

        def inject(sdk):
            sdk.orders.download_pdf = fetch
            sdk.records.get_soap = lambda case: SoapRecord(case, (), scanned_pdf_refs=tuple(
                PdfAttachmentRef(owner, f"//HFS01_1A0/OPG/{owner}/REQ/scan.pdf") for owner in (MRN, "OTHER")))

        _, row = self.collect(inject=inject)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[0].mrn, MRN)
        self.assertEqual(row["status"], "partial")
        self.assertEqual(len(row["visits"]), 2)
        self.assertEqual(row["counts"]["pdfs"], 1)
        scans = [asset for asset in row["files"] if asset["media_type"] == "application/pdf"]
        for visit in row["visits"]:
            self.assertEqual(visit["soap"]["status"], "available")
            self.assertEqual(visit["soap"]["issues"], ["SOAP_PDF_REF_INVALID"])
            self.assertEqual(visit["soap"]["attachments"], scans)

    def test_selected_exam_with_text_only_is_flagged_for_review(self):
        def inject(sdk):
            sdk.orders.get_order_report = lambda ref: replace(demo._report(ref), pacs_refs=())

        _, row = self.collect(inject=inject)
        self.assertEqual(row["status"], "partial")
        self.assertEqual(len(row["issues"]), 6)
        self.assertTrue(all(i["code"] == "NO_DOWNLOADABLE_ATTACHMENT" for i in row["issues"]))

    def test_nonclinical_fields(self):
        data = {"subjective": "s/p IVI-E2", "nested": [{"HID": "one", "password": "two",
                "file_path": "local", "cookie": "three", "url": "url", "img_url": "img"}]}
        self.assertEqual(filtered(data, export=True), {"subjective": "s/p IVI-E2", "nested": [{}]})

    def test_only_an_integrated_session_can_connect(self):
        job = Job(self.folder, [MRN])
        with self.assertRaises(ValueError):
            connect(PortalCredentials("demo", "demo"), job)
        for action in ("start", "download", "export"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                job.action(action, {})

    def test_cancel_pending_access_and_reject_expired_answers(self):
        job = Job(self.folder, [MRN])
        job.current = MRN
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(job.access, MRN, [{"code": "A", "label": "測試"}])
            try:
                with job.cv:
                    self.assertTrue(job.cv.wait_for(lambda: "access" in job.state, 2))
                    prompt = job.action("state", {})["access"]
                    with self.assertRaises(ValueError):
                        job.action("access", {"id": "expired", "code": "A"})
            finally:
                job.action("exit", {})
            with self.assertRaises(Stopped):
                task.result(timeout=2)
            self.assertNotIn("access", job.action("state", {}))
            with self.assertRaises(ValueError):
                job.action("access", {"id": prompt["id"], "code": "A"})

    def test_access_requires_explicit_choice_and_can_be_skipped(self):
        gateway = AccountGateway(None, NetworkGate(1))
        gateway.online, gateway.settings = True, Settings(min_delay_seconds=2, max_delay_seconds=4)
        job = Job(self.folder, [MRN], gateway=gateway)
        job.current = MRN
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
