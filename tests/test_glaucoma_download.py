"""Standalone acquisition uses only synthetic SDK replies and temporary folders."""
import json
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from zipfile import BadZipFile, ZipFile

from async_helpers import join_threads
from vghks_sdk.models import BinaryAsset, PatientSurgeryRecord, PdfAttachmentRef

from vghks_bot.glaucoma_archive import GlaucomaArchive
from vghks_bot.glaucoma_drugs import medications
from vghks_bot.retina_download import demo
from vghks_bot.retina_download.archive import (
    GLAUCOMA_SCHEMA,
    SCHEMA,
    export_zip,
    valid_glaucoma_roster,
    verify_zip,
)
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_download.orders import automatic, default_selected
from vghks_bot.retina_download.portal import SkipPatient
from vghks_bot.tool_policy import CACHE

DEMO = ("DEMO1", "DEMO2")
CORE = {"Microsonography", "Visual field octopus (Hunphrey)", "Fundus Color Photo Picture, eac"}


class GlaucomaDownloadTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def download(self, mrns=DEMO, *, account="tester", select="core", setup=lambda sdk: None, demo_mode=True):
        def connector(login, controller):
            cm = demo.connect(login, controller)
            with cm as sdk:
                setup(sdk)
            return cm

        job = Job(self.folder, mrns, glaucoma=True, demo=demo_mode, connector=connector)
        job.sleep = lambda _: job.checkpoint()
        job.action("start", {"username": account, "password": "password-marker"})
        try:
            with job.cv:
                self.assertTrue(job.cv.wait_for(lambda: job.state["phase"] != "scan", 15))
                self.assertEqual(job.state["phase"], "choose", job.state["message"])
                options = job.state["options"]
                expected = CORE | ({"Pachometry"} if "DEMO2" in mrns else set())
                self.assertEqual({o["name"] for o in options if o["selected"]}, expected)
                if select in ("core", "all"):
                    select = [o["name"] for o in options if o["selected"] or select == "all"]
                job.action("download", {"selected": select})
            join_threads([job.thread], label="glaucoma collection")
            self.assertEqual(job.state["phase"], "ready", job.state["message"])
        finally:
            if job.thread.is_alive():
                job.action("exit", {})
                join_threads([job.thread], label="glaucoma cleanup", preserve_error=True)
        return job

    def export(self, job):
        job.action("export", {})
        join_threads([job.thread], label="glaucoma export")
        self.assertEqual(job.state["phase"], "done", job.state["message"])
        return Path(job.state["output"])

    def test_download_and_resume_use_prq_without_review_login_or_lookups(self):
        checks = []
        reviews = Mock()

        def setup(sdk):
            check = sdk.auth.check

            def record(*, only):
                checks.extend(only)
                return check(only=only)

            sdk.auth.check = record
            sdk.reviews = reviews

        # Exercise the operator's mode with a synthetic connector, including a cached second pass.
        for selection in ("all", "core"):
            checks.clear()
            job = self.download(("000000000001",), setup=setup, select=selection, demo_mode=False)
            self.export(job)
            self.assertEqual(set(checks), {"prq"})
            self.assertEqual(reviews.mock_calls, [])
            self.assertNotIn("reviews", job.state["patients"][0])
            self.assertEqual(job.state["issues"], 0)
            if selection == "core":
                self.assertGreater(job.state["cached"], 0)

    def test_full_export_keeps_prescriptions_both_numeric_sources_and_all_eye_reports(self):
        path = self.export(self.download(select="all"))
        self.assertTrue(path.name.startswith("Glaucoma-DEMO-"))
        with self.assertRaises(BadZipFile):
            verify_zip(path)
        with path.open("rb") as stream:
            info = verify_zip(stream, schema=GLAUCOMA_SCHEMA)
            self.assertEqual(len(info["selected"]), 7)
            with ZipFile(stream) as z:
                for summary in info["patients"]:
                    raw = z.read(summary["path"])
                    for secret in (b"password-marker", b'"_links"', b"img_url", b"detail_params"):
                        self.assertNotIn(secret, raw)
                    data = json.loads(raw)
                    self.assertEqual(data["status"], "collected")
                    self.assertEqual(len(data["files"]), 20)
                    self.assertEqual(len(data["visits"]), 2)
                    self.assertEqual(len(data["orders"]), 12)
                    self.assertEqual(len(data["surgery"]["records"]), 1)
                    self.assertNotIn("reviews", data)
                    self.assertNotIn("reviews", data["counts"])
                    self.assertNotIn("reviews", summary["counts"])
                    self.assertEqual(summary["issues"], [])
                    self.assertTrue(all(o["selection"] == "selected" for o in data["orders"]))
                    text = [o for o in data["orders"] if not o["attachments"]]
                    self.assertEqual(len(text), 2)
                    self.assertTrue(all(o["reports"][0]["text"] and not o["issues"] for o in text))
                    drugs = []
                    for row in data["visits"]:
                        self.assertEqual(row["visit"]["section_code"], "70")
                        drugs.extend(medications(row["soap"], row["visit"]["visit_date"]))
                    expected = [("Cosopt", "2025-05-19", 28, True), ("Xalatan", "2025-02-10", 28, False)]
                    if data["mrn"] == DEMO[0]:
                        expected.extend([("Acetazolamide", "2025-01-20", 7, False),
                                         ("Alphagan P", "2025-03-10", 28, True),
                                         ("Eybelis", "2025-03-24", 28, False)])
                        self.assertEqual({key for m in drugs for key in m["mechanisms"]},
                                         {"prostaglandin", "beta", "alpha", "cai", "other"})
                        self.assertEqual([m["drug"] for m in drugs if m.get("oral")], ["Acetazolamide"])
                    if data["mrn"] == DEMO[1]:
                        expected.extend([("Isobide", "2025-01-20", 7, False), ("Mannitol", "2025-02-25", 1, False)])
                        self.assertCountEqual([(m["drug"], m["oral"], m["eye"]) for m in drugs
                                               if m["mechanisms"] == ["hyperosmotic"]],
                                              [("Isobide", True, ""), ("Mannitol", False, "")])
                    self.assertCountEqual([(m["drug"], m["end"], m["days"], m["chronic"]) for m in drugs],
                                          expected)
                    for source in [data["numeric_history"], *(r["numeric"] for r in data["visits"])]:
                        self.assertEqual([t["title"] for t in source["tables"]], ["Va", "VAcC", "IOP"])

    def test_optional_ivi_and_no_other_department_even_in_full_history(self):
        for name in ("Micro sonography", "Visual field octopus (Humphrey)", "Visual field octopus (Hunphrey)",
                     "Fundus Colour Photo Picture, each", "Fundus Color Photo Picture, eac", "Pachymetry OU"):
            self.assertTrue(default_selected(name, glaucoma=True))
        self.assertFalse(default_selected("FAG", glaucoma=True))
        self.assertFalse(automatic("IVI-E8", glaucoma=True))

        def setup(sdk):
            def history(mrn, query, *, verified_cases):
                return [replace(demo._orders(case)[-1], name="IVI-E8")
                        for case in verified_cases if case.case_no in {"1", "3"}]
            sdk.orders.get_order_history = history

        first = self.download(DEMO[:1], setup=setup)
        patient, = first.result[1]
        self.assertEqual(len(patient["files"]), 16)
        injection, = [o for o in patient["orders"] if o["name"] == "IVI-E8"]
        self.assertEqual((injection["selection"], injection["case_no"]), ("unselected", "1"))
        selected, = self.download(DEMO[:1], setup=setup, select=["IVI-E8"]).result[1]
        report, = [o for o in selected["orders"] if o["selection"] == "selected"]
        self.assertEqual((report["name"], report["section_code"]), ("IVI-E8", "70"))
        self.assertTrue(all(o["section_code"] == "70" for o in selected["orders"]))

    def test_default_zip_projects_procedures_without_an_iridotomy_report_download(self):
        job = self.download()
        patient = job.result[1][1]
        laser, = (row for row in patient["orders"] if "Iridotomy" in row["name"])
        self.assertEqual((laser["selection"], laser["reports"]), ("unselected", []))
        with closing(GlaucomaArchive(self.export(job))) as archive:
            first, followup = archive.read("DEMO2")["dates"]
            report, = (r for r in first["reports"] if r["kind"] == "pachometry")
            self.assertTrue(report["complete"])
            self.assertEqual(len(report["images"]), 2)
            self.assertEqual(archive.asset("DEMO2", report["id"], report["images"][0]["digest"])[1], "image/jpeg")
            self.assertEqual([(e["kind"], e["eye"], e["source"]) for day in (first, followup)
                              for e in day["events"]], [("iridotomy", "OD", "order"),
                                                       ("trabeculectomy", "OS", "surgery")])

    def test_reordered_patient_cache_reuses_verified_files_only_after_rechecking_access(self):
        def image(ref):
            return BinaryAsset(b"\xff\xd8" + f"{ref.mrn}-{ref.request_no}-{ref.uid}".encode()
                               + b"\xff\xd9", "image/jpeg")

        fetch = Mock(side_effect=image)
        visits = Mock(side_effect=demo._visits)

        def setup(sdk):
            sdk.orders.download_pacs_image = fetch
            sdk.records.get_visit_cases = visits

        self.download(DEMO[:1], setup=setup)
        self.assertEqual(fetch.call_count, 16)
        moved = self.download(DEMO[::-1], setup=setup)
        self.assertEqual(fetch.call_count, 34)  # DEMO2 also includes Pachometry.
        self.assertEqual(visits.call_count, 6)  # Two checks for every scanned patient.
        with ZipFile(self.export(moved)) as z:
            for slot, mrn in enumerate(DEMO[::-1], 1):
                prefix = f"patients/{slot:02}/"
                data = json.loads(z.read(prefix + "patient.json"))
                self.assertEqual(data["mrn"], mrn)
                for item in data["files"]:
                    self.assertTrue(item["path"].startswith(prefix))
                    self.assertIn(mrn.encode(), z.read(item["path"]))
        self.download(DEMO[:1], account="other", setup=setup)
        self.assertEqual(fetch.call_count, 50)
        calls = Counter()

        def verify(mrn):
            calls[mrn] += 1
            if mrn == "DEMO1" and calls[mrn] == 2:
                raise SkipPatient()
            return demo._visits(mrn)
        visits.side_effect = verify
        refused, cleared = self.download(setup=setup, select=[]).result[1]
        self.assertEqual(refused["status"], "skipped")
        self.assertNotIn("visits", refused)
        self.assertEqual(refused["files"], [])
        self.assertTrue(cleared["visits"])
        self.assertEqual(cleared["files"], [])

    def test_partial_and_corruption_retry_only_missing_or_damaged_attachments(self):
        def image(ref):
            if fetch.call_count == 1:
                raise ValueError("IMAGE_FAILED")
            return demo._image(ref)

        fetch = Mock(side_effect=image)

        def setup(sdk):
            sdk.orders.download_pacs_image = fetch

        job = self.download(DEMO[:1], setup=setup)
        root, (first,), _ = job.result
        self.assertEqual((first["status"], len(first["files"])), ("partial", 15))
        damaged = root / first["files"][0]["path"]
        damaged.write_bytes(b"!" * damaged.stat().st_size)
        job.action("export", {})
        join_threads([job.thread], label="reject damaged glaucoma ZIP")
        self.assertEqual(job.state["phase"], "ready")
        self.assertFalse(list(self.folder.rglob("*.zip")))
        repaired, = self.download(DEMO[:1], setup=setup).result[1]
        self.assertEqual((repaired["status"], len(repaired["files"])), ("collected", 16))
        self.assertEqual(fetch.call_count, 18)

    def test_surgery_pdf_and_scanned_soap_retained_without_selecting_ordinary_reports(self):
        def setup(sdk):
            def note(mrn):
                return PdfAttachmentRef(mrn, f"//HFS01_1A0/OPG/{mrn}/REQ/demo.pdf")
            sdk.records.get_surgery_history = lambda mrn, query: [
                PatientSurgeryRecord(mrn, "2025-01-14", "Trabeculectomy", True, surgery_record_refs=(note(mrn),)),
                PatientSurgeryRecord(mrn, "2024-01-08", "腹部手術"),
            ]
            sdk.records.get_soap = lambda c: replace(demo._glaucoma_soap(c), scanned_pdf_refs=(note(c.mrn),))
            sdk.records.download_surgery_record = lambda ref: BinaryAsset(
                b"%PDF-1.4\nsynthetic\n%%EOF", "application/pdf")

        data, = self.download(DEMO[:1], setup=setup, select=[]).result[1]
        self.assertEqual(data["status"], "collected")
        self.assertEqual(data["counts"]["pdfs"], 1)
        surgery, = data["surgery"]["records"]
        self.assertEqual(surgery["attachments"], data["files"])
        for visit in data["visits"]:
            self.assertEqual(visit["soap"]["attachments"], data["files"])

    def test_today_refresh_and_immutable_complete_past_visits(self):
        fetch = Mock(side_effect=demo._glaucoma_soap)
        reports = Mock(side_effect=lambda ref: demo._report(ref, glaucoma=True))
        images = Mock(side_effect=demo._image)

        def setup(sdk):
            sdk.records.get_soap = fetch
            sdk.orders.get_order_report = reports
            sdk.orders.download_pacs_image = images

        def attempt(now):
            with (patch("vghks_bot.retina_download.archive.timestamp", return_value=now.isoformat()),
                  patch("vghks_bot.retina_download.archive.today", return_value=now.date()),
                  patch("vghks_bot.retina_download.collect.today", return_value=now.date())):
                self.download(DEMO[:1], setup=setup, select=["Microsonography"])

        start = datetime.fromisoformat("2025-02-25T09:00:00+08:00")
        attempt(start)
        attempt(start + timedelta(seconds=1))
        self.assertEqual((fetch.call_count, reports.call_count, images.call_count), (2, 2, 4))
        attempt(start + timedelta(seconds=CACHE.today_seconds + 1))
        self.assertEqual((fetch.call_count, reports.call_count, images.call_count), (3, 3, 4))
        attempt(start + timedelta(days=1))
        self.assertEqual((fetch.call_count, reports.call_count, images.call_count), (4, 4, 4))
        attempt(start + timedelta(days=30))
        self.assertEqual((fetch.call_count, reports.call_count, images.call_count), (4, 6, 4))

    def test_simultaneous_exports_keep_existing_zip_and_each_other(self):
        def export(batch):
            patients = [{"mrn": str(batch * 10 + n), "status": "skipped", "issues": [],
                         "counts": {}, "files": [], "date_range": []} for n in range(1, 5)]
            return export_zip(self.folder, self.folder, patients, [], demo=False, schema=schema)

        for schema, prefix in ((GLAUCOMA_SCHEMA, "Glaucoma"), (SCHEMA, "Retina")):
            with self.subTest(schema=schema), patch(
                "vghks_bot.retina_download.archive.timestamp", return_value="2026-01-02T03:04:05.000000+08:00"
            ):
                original = self.folder / f"{prefix}-2026-01-02T030405-000000.zip"
                original.write_bytes(b"existing")
                with ThreadPoolExecutor(max_workers=3) as pool:
                    paths = list(pool.map(export, range(3)))
                self.assertEqual(original.read_bytes(), b"existing")
                self.assertEqual(len(set(paths)), 3)
                for batch, path in enumerate(paths):
                    rows = verify_zip(path, schema=schema)["patients"]
                    self.assertEqual([r["mrn"] for r in rows], [str(batch * 10 + n) for n in range(1, 5)])

    def test_schema_limits_and_no_fallback_to_retina_or_mixed_demo(self):
        def export(mrns, *, demo=False):
            patients = [{"mrn": n, "status": "skipped", "issues": [], "counts": {}, "files": [],
                         "date_range": []} for n in mrns]
            return export_zip(self.folder, self.folder, patients, [], demo=demo, schema=GLAUCOMA_SCHEMA)

        for count in (1, 4, 20):
            path = export([str(i + 1) for i in range(count)])
            with self.assertRaises(BadZipFile):
                verify_zip(path)
            self.assertEqual(len(verify_zip(path, schema=GLAUCOMA_SCHEMA)["patients"]), count)
        for invalid in ([], ["A"], ["１２３"], ["0"], ["1", "01"], ["1234567890123"],
                        [str(i + 1) for i in range(21)], DEMO):
            with self.subTest(invalid=invalid), self.assertRaises(BadZipFile):
                export(invalid)
        for invalid in (["DEMO3"], ["DEMO1", "1"], ["DEMO1", "DEMO1"]):
            self.assertFalse(valid_glaucoma_roster(invalid, demo=True))
