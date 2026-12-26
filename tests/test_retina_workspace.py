"""Retina workspace integration. All SDK responses, subjects and logins are synthetic."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import date
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZIP_DEFLATED, ZipFile

import retina_demo as demo
from vghks_sdk.models import PdfAttachmentRef

from vghks_bot.bot import BotApplication
from vghks_bot.bot_server import BotServer
from vghks_bot.retina_case import EXAMS, all_images, default_period, project
from vghks_bot.retina_download.archive import checkpoints, encoded
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_library import RetinaLibrary
from vghks_bot.retina_workbench import RetinaWorkbench
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings

SUBJECTS = ("DEMO1", "DEMO2", "DEMO3", "DEMO4")


def _bundle(folder):
    """Construct the historical four-slot ZIP layout solely from test records."""
    job = Job(folder, SUBJECTS)
    path = folder / "legacy.zip"
    files, patients = {}, []
    with (demo.connect(None, job) as sdk, checkpoints(folder, "synthetic") as cache,
          ZipFile(path, "w") as archive):
        for slot, mrn in enumerate(SUBJECTS, 1):
            row = demo.patient(job, sdk, cache, slot, mrn, selected=slot == 1, skipped=slot > 2)
            name = f"patients/{slot:02}/patient.json"
            payload = encoded(row)
            archive.writestr(name, payload, compress_type=ZIP_DEFLATED)
            files[name] = {"sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload)}
            summary = {k: row[k] for k in ("mrn", "status", "counts", "date_range", "issues")}
            patients.append({"path": name, **summary})
            for item in row["files"]:
                archive.write(cache.root / item["path"], item["path"])
                files[item["path"]] = {"size": item["size"], "sha256": item["sha256"]}
        manifest = {"format": "retina-offline-v1", "demo": True, "selected": list(EXAMS),
                    "patients": patients, "files": files}
        archive.writestr("manifest.json", encoded(manifest), compress_type=ZIP_DEFLATED)
    return path


def _changed_zip(src, dest, modify):
    # Keep checksums valid to exercise semantic validation, including transaction rollback.
    with ZipFile(src) as original:
        files = {k: original.read(k) for k in original.namelist()}
    manifest = json.loads(files["manifest.json"])
    paths = [p["path"] for p in manifest["patients"]]
    patients = [json.loads(files[k]) for k in paths]
    modify(patients)
    for name, row in zip(paths, patients, strict=True):
        data = files[name] = encoded(row)
        manifest["files"][name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    files["manifest.json"] = encoded(manifest)
    with ZipFile(dest, "w") as output:
        for name, data in files.items():
            output.writestr(name, data)


@contextmanager
def _serve(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()

        def request(path, data=None, *, auth=True, csrf=True):
            headers = {"X-Database-Context": server.application.context_token}
            if auth:
                headers["X-VGHKS-Session"] = server.application.session_token
            if csrf:
                headers["X-CSRF-Token"] = server.application.csrf_token
            if isinstance(data, bytes):
                headers["Content-Type"] = "application/zip"
            elif data is not None:
                headers["Content-Type"] = "application/json"
                data = encoded(data)
            with closing(HTTPConnection(*server.server_address, timeout=5)) as client:
                client.request("GET" if data is None else "POST", path, data, headers)
                response = client.getresponse()
                return response.status, response.read()

        try:
            yield request
        finally:
            server.shutdown()
            thread.join(5)


class RetinaWorkspaceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.bundle = _bundle(Path(tmp.name))

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.library = RetinaLibrary(self.folder / "store")

    def test_import_projection_skipped_rows_and_patient_scoping(self):
        self.assertEqual(self.library.import_zip(self.bundle), ["DEMO1", "DEMO2"])
        self.assertEqual(sorted(self.library.members()), ["DEMO1", "DEMO2"])
        chart = self.library.read("DEMO1")
        self.assertEqual(chart["visits"], 2)
        self.assertEqual(chart["soap"]["date"], demo._FOLLOWUP.isoformat())
        self.assertEqual(len(chart["events"]), 1)
        self.assertEqual(len(chart["reviews"]), 1)
        self.assertEqual(len(chart["dates"]), 2)
        for day, va, vacc in zip(chart["dates"], ("0.3", "0.5"), ("0.5", "0.7"), strict=True):
            self.assertEqual([r["name"] for r in day["reports"]], list(EXAMS))
            self.assertEqual([len(r["images"]) for r in day["reports"]], [2, 2, 2])
            self.assertEqual([(v["eye"], v["va"], v["vacc"]) for v in day["acuity"]],
                             [("OD", va, vacc), ("OS", "0.9", "0.9")])
        first = next(all_images(chart))
        content, mime = self.library.blob("DEMO1", first["asset"])
        self.assertEqual(hashlib.sha256(content).hexdigest(), first["asset"])
        self.assertEqual(mime, "image/jpeg")
        with self.assertRaises(ValueError):
            self.library.blob("DEMO2", first["asset"])
        with self.assertRaises(ValueError):
            self.library.annotate("DEMO2", self.library.read("DEMO2")["version"],
                                  {"kind": "image", "id": first["id"], "eye": "OD"})

    def test_semantic_mismatches_roll_back_the_entire_import(self):
        def wrong_slot(rows):
            rows[1]["files"].append(rows[0]["files"][0])

        def foreign_attachment(rows):
            order = rows[1]["orders"][0]
            order.update(selection="selected", report_status="ready",
                         attachments=[{**rows[0]["files"][0], "status": "ready"}])

        for modify in (
            wrong_slot, foreign_attachment,
            lambda rows: rows[1]["visits"][0]["visit"].update(lookup_mrn="DEMO1"),
            lambda rows: rows[1]["orders"][0].update(mrn="DEMO1"),
            lambda rows: rows[1]["reviews"]["records"][0]["case"].update(mrn="DEMO1"),
        ):
            with self.subTest(modify=modify):
                invalid = self.folder / "invalid.zip"
                _changed_zip(self.bundle, invalid, modify)
                with self.assertRaises(ValueError):
                    self.library.import_zip(invalid)
                self.assertEqual(self.library.members(), [])

    def test_verify_command_is_read_only_and_only_prints_importable_count_or_fixed_error(self):
        def run(*args):
            return subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "vghks_bot.retina_download.archive", *args],
                cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8", timeout=30)

        source = self.folder / "private-file.zip"
        original = self.bundle.read_bytes()
        source.write_bytes(original)
        result = run("--verify", source)
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr),
                         (0, "IVI 資料包驗證通過，可匯入 2 人。", ""))
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(list(self.folder.iterdir()), [source])

        # A correctly hashed ZIP must still fail on cross-patient attachments.
        def foreign_attachment(rows):
            rows[1]["orders"][0].update(selection="selected", report_status="ready",
                                        attachments=[{**rows[0]["files"][0], "status": "ready"}])

        _changed_zip(self.bundle, source, foreign_attachment)
        for invalid in (source, self.folder / "missing-private-file.zip"):
            result = run("--verify", invalid)
            self.assertEqual((result.returncode, result.stdout, result.stderr.strip()),
                             (1, "", "IVI 資料包驗證失敗。"))
        result = run("--private-argument", source)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("private-argument", result.stderr)
        self.assertNotIn(str(source), result.stderr)

    def test_zip_limits_schema_and_damaged_attachment_are_rejected(self):
        for limit in ("MAX_BUNDLE", "MAX_FILE"):
            with self.subTest(limit=limit), patch("vghks_bot.retina_library." + limit, 1), self.assertRaises(ValueError):
                self.library.import_zip(self.bundle)
        with ZipFile(self.bundle) as archive:
            files = {k: archive.read(k) for k in archive.namelist()}
        image = next(name for name in files if name.endswith(".jpg"))
        manifest = json.loads(files["manifest.json"])
        invalid = self.folder / "corrupt.zip"
        for change in ({"manifest.json": encoded({**manifest, "format": "glaucoma-offline-v1"})},
                       {"../extra": b"not listed"}, {image: files[image][:-1] + b"!"}):
            with ZipFile(invalid, "w") as archive:
                for name, content in {**files, **change}.items():
                    archive.writestr(name, content)
            with self.assertRaises(ValueError):
                self.library.import_zip(invalid)
            self.assertEqual(self.library.members(), [])

    def test_edits_preserve_evidence_and_reject_stale_revision(self):
        self.library.import_zip(self.bundle)
        original = self.library.read("DEMO1")
        event = original["events"][0]
        change = {"kind": "event", "id": event["id"], "eye": "OS", "date": event["date"],
                  "drug": "E8", "billing": "3K"}
        amended = self.library.annotate("DEMO1", original["version"], change)
        self.assertNotEqual(original["version"], amended["version"])
        self.assertEqual(amended["events"][0]["evidence"], event["evidence"])
        with self.assertRaises(ValueError):
            self.library.annotate("DEMO1", original["version"], change)
        for invalid in ({"date": "2024-02-30"}, {"eye": "unknown"}, {"drug": "ZZ"}):
            with self.assertRaises(ValueError):
                self.library.annotate("DEMO1", amended["version"], {**change, **invalid})
        img = next(all_images(original))
        self.library.annotate("DEMO1", amended["version"], {"kind": "image", "id": img["id"], "eye": "OD"})
        self.library.import_zip(self.bundle)
        chart = RetinaLibrary(self.library.folder).read("DEMO1")
        self.assertEqual(next(all_images(chart))["eye"], "OD")
        self.assertEqual(chart["events"][0]["eye"], "OS")
        self.assertEqual(chart["events"][0]["drug"], "E8")
        self.assertFalse(self.library.read("DEMO2")["events"][0]["edited"])
        added = self.library.annotate("DEMO1", chart["version"], {**change, "id": "", "eye": "OU"})
        self.assertTrue(all("同日同眼" in e["warning"] for e in added["events"]))
        extra = next(e for e in added["events"] if e["id"].startswith("manual-"))
        updated = self.library.annotate("DEMO1", added["version"], {**change, "id": extra["id"], "excluded": True})
        self.assertFalse(any("同日同眼" in e["warning"] for e in updated["events"]))

    def test_legacy_projection_updates_on_read_and_keeps_checked_event_and_images(self):
        self.library.import_zip(self.bundle)
        chart = self.library.read("DEMO1")
        event = chart["events"][0]
        corrected = {"kind": "event", "id": event["id"], "date": "2025-01-13",
                     "eye": "OS", "drug": "E8", "billing": "3K"}
        self.library.annotate("DEMO1", chart["version"], corrected)
        with self.library.db(write=True) as db:
            raw, saved = db.execute("SELECT raw,data FROM subjects WHERE mrn='DEMO1'").fetchone()
            legacy = json.loads(saved)
            legacy.pop("ivi_revision")
            for record in [legacy["soap"], *legacy["records"]]:
                record.pop("soap_id", None)
            legacy["events"][0]["evidence"] = [{"source": "計價醫囑"}]
            legacy = encoded(legacy)
            db.execute("UPDATE subjects SET data=? WHERE mrn='DEMO1'", (legacy,))
        updated = RetinaLibrary(self.library.folder).read("DEMO1")
        row, = updated["events"]
        for key in ("id", "date", "eye", "drug", "billing"):
            self.assertEqual(row[key], corrected[key])
        self.assertTrue(row["edited"])
        self.assertEqual(row["evidence"], event["evidence"])
        self.assertEqual(updated["records"], chart["records"])
        self.assertEqual(updated["soap"], chart["soap"])
        self.assertEqual(updated["dates"], chart["dates"])
        with self.library.db() as db:
            self.assertEqual(db.execute("SELECT raw,data FROM subjects WHERE mrn='DEMO1'").fetchone(),
                             (raw, legacy))

    def test_each_injection_reference_links_to_the_recording_visit_including_same_day_notes(self):
        first, later = demo._FIRST.isoformat(), demo._FOLLOWUP.isoformat()
        clause = f"IVI-V OD {demo._FIRST:%Y%m%d}"

        def add_notes(rows):
            patient = rows[0]
            sample = patient["visits"][0]["visit"]
            patient["visits"] = [
                {"visit": {**sample, "visit_date": later, "case_no": "1"},
                 "soap": {"soap": f"First visit · {clause}"}},
                {"visit": {**sample, "visit_date": first, "case_no": "2"},
                 "soap": {"soap_structure": {"subjective": clause, "objective": "Original scan",
                                             "medications": [{"name": "Vabysmo", "route": "IVL"}]}}},
                {"visit": {**sample, "visit_date": later, "case_no": "3"},
                 "soap": {"soap": f"Second visit · {clause}"}},
            ]

        path = self.folder / "notes.zip"
        _changed_zip(self.bundle, path, add_notes)
        self.library.import_zip(path)
        data = self.library.read("DEMO1")
        notes = {r["soap_id"]: r for r in data["records"] if r["type"] == "SOAP"}
        event, = data["events"]
        self.assertEqual((event["date"], event["eye"]), (first, "OD"))
        sources = [e for e in event["evidence"] if e["source"] == "SOAP"]
        self.assertEqual({e["soap_id"] for e in sources}, set(notes))
        self.assertEqual(len(notes), 3)
        for e in sources:
            self.assertEqual(notes[e["soap_id"]]["date"], e["recorded"])
        self.assertIn("First visit", notes["soap-0"]["text"])
        self.assertIn("Second visit", notes["soap-2"]["text"])
        order, = [e for e in event["evidence"] if e["source"] == "藥囑"]
        self.assertEqual(order["application_eye"], "OS")
        self.assertIn("Original scan", notes[order["soap_id"]]["text"])
        self.assertIn("Vabysmo IVL", notes[order["soap_id"]]["text"])

    def test_reimport_of_expanded_soap_preserves_checked_and_excluded_injections(self):
        def append_history(rows):
            followup = next(v for v in rows[0]["visits"] if v["visit"]["visit_date"] == demo._FOLLOWUP.isoformat())
            text = f"s/p IVIV OD {demo._FIRST:%Y%m%d}, IVI-V(L) OS {demo._FOLLOWUP:%Y%m%d}"
            followup["soap"]["soap"] = followup["soap"]["soap_structure"]["subjective"] = text

        updated = self.folder / "followup.zip"
        _changed_zip(self.bundle, updated, append_history)
        self.library.import_zip(self.bundle)
        initial = self.library.read("DEMO1")
        original, = initial["events"]
        change = {"kind": "event", "id": original["id"], "date": original["date"],
                  "eye": "OD", "drug": "E8", "billing": "3K"}
        self.library.annotate("DEMO1", initial["version"], change)
        self.library.import_zip(updated)
        chart = self.library.read("DEMO1")
        checked, new = chart["events"]
        self.assertEqual((checked["id"], checked["drug"], checked["billing"]), (original["id"], "E8", "3K"))
        self.assertTrue(checked["edited"])
        self.assertFalse(checked["warning"])
        self.assertEqual((new["date"], new["eye"], new["drug"]), (demo._FOLLOWUP.isoformat(), "OS", "V"))
        self.library.annotate("DEMO1", chart["version"], {**change, "excluded": True})
        self.library.import_zip(updated)
        kept, extra = self.library.read("DEMO1")["events"]
        self.assertTrue(kept["excluded"])
        self.assertEqual(extra, new)

    def test_soap_eye_correction_reuses_one_manual_id_on_rebuild_and_reimport(self):
        def correct_history(rows):
            followup = next(v for v in rows[0]["visits"] if v["visit"]["visit_date"] == demo._FOLLOWUP.isoformat())
            text = f"s/p IVI-E8 OS {demo._FIRST:%Y%m%d}"
            followup["soap"]["soap"] = followup["soap"]["soap_structure"]["subjective"] = text

        self.library.import_zip(self.bundle)
        initial = self.library.read("DEMO1")
        original, = initial["events"]
        change = {"kind": "event", "id": original["id"], "date": "2025-01-13",
                  "eye": "OD", "drug": "L", "billing": "vet"}
        self.library.annotate("DEMO1", initial["version"], change)
        with self.library.db(write=True) as db:
            raw, data = db.execute("SELECT raw,data FROM subjects WHERE mrn='DEMO1'").fetchone()
            patient, legacy = json.loads(raw), json.loads(data)
            correct_history([patient])
            legacy["ivi_revision"] = 4
            db.execute("UPDATE subjects SET raw=?,data=? WHERE mrn='DEMO1'", (encoded(patient), encoded(legacy)))
        updated = self.library.read("DEMO1")
        kept, = updated["events"]
        self.assertTrue(kept["edited"])
        for key in ("id", "date", "eye", "drug", "billing"):
            self.assertEqual(kept[key], change[key])
        self.assertIn("眼別", kept["warning"])
        self.assertEqual(kept["evidence"][0]["eye"], "OS")
        self.library.annotate("DEMO1", updated["version"], {**change, "excluded": True})
        revised = self.folder / "revised.zip"
        _changed_zip(self.bundle, revised, correct_history)
        self.library.import_zip(revised)
        loaded = self.library.read("DEMO1")
        excluded, = loaded["events"]
        self.assertTrue(excluded["excluded"])
        self.assertEqual(excluded["id"], original["id"])
        restored = self.library.annotate("DEMO1", loaded["version"], {**change, "eye": "OS"})
        event, = restored["events"]
        self.assertFalse(event["excluded"])
        self.assertEqual((event["eye"], event["id"]), ("OS", original["id"]))

    def test_version_two_projection_rebuilds_approved_orders_without_reimport(self):
        self.library.import_zip(self.bundle)
        original = self.library.read("DEMO1")
        edit = {"kind": "image", "id": next(all_images(original))["id"], "eye": "OS"}
        self.library.annotate("DEMO1", original["version"], edit)
        with self.library.db(write=True) as db:
            raw, data = db.execute("SELECT raw,data FROM subjects WHERE mrn='DEMO1'").fetchone()
            patient, legacy = json.loads(raw), json.loads(data)
            review = patient["reviews"]["records"][0]
            review["orders"]["rows"][0].update(VerifyCode="1", VerifyQty=2, ApplyQty=6)
            legacy.update(ivi_revision=2, reviews=[{"drug": "V", "status": "同意備查"}])
            stored = encoded(patient), encoded(legacy)
            db.execute("UPDATE subjects SET raw=?,data=? WHERE mrn='DEMO1'", stored)
        updated = RetinaLibrary(self.library.folder).read("DEMO1")
        self.assertEqual(next(all_images(updated))["eye"], "OS")
        self.assertEqual(updated["reviews"][0]["approvals"],
                         [{"drug": "V", "count": 2, "unit": "", "status": "同意備查"}])
        with self.library.db() as db:
            self.assertEqual(db.execute("SELECT raw,data FROM subjects WHERE mrn='DEMO1'").fetchone(), stored)

    def test_legacy_billing_side_edit_survives_when_no_side_can_be_confirmed(self):
        self.library.import_zip(self.bundle)
        chart = self.library.read("DEMO1")
        event = chart["events"][0]
        corrected = {"kind": "event", "id": event["id"], "date": "2025-01-13",
                     "eye": "OS", "drug": "V", "billing": "3K"}
        self.library.annotate("DEMO1", chart["version"], corrected)
        with self.library.db(write=True) as db:
            raw, old = db.execute("SELECT raw,data FROM subjects WHERE mrn='DEMO1'").fetchone()
            patient, old = json.loads(raw), json.loads(old)
            for visit in patient["visits"]:
                visit["soap"] = None
            patient["surgery"] = None
            old.pop("ivi_revision")
            db.execute("UPDATE subjects SET raw=?,data=? WHERE mrn='DEMO1'", (encoded(patient), encoded(old)))
        updated = self.library.read("DEMO1")
        checked, = updated["events"]
        self.assertEqual((checked["id"], checked["date"], checked["eye"]),
                         (corrected["id"], corrected["date"], corrected["eye"]))
        self.assertTrue(checked["procedure_confirmed"])
        self.assertEqual(checked["evidence"], [])
        changed = self.library.annotate("DEMO1", updated["version"], {**corrected, "drug": "L"})
        self.assertEqual(len(changed["events"]), 1)
        self.assertEqual(changed["events"][0]["drug"], "L")

    def test_calendar_default_and_measurement_dates(self):
        with patch("vghks_bot.retina_case.today", return_value=date(2025, 8, 31)):
            self.assertEqual(default_period(), {"start": "2024-02-29", "end": "2025-08-31"})
        table = {"title": "眼科檢查", "headers": ["日期", "項目", "OD", "OS"],
                 "rows": [["2024-01-05", "Va", "0.4", "0.6"], ["2024-01-05", "VAcC", "0.9", "0.8"]]}
        report = {"tables": [table]}
        view = project({"mrn": "DEMO1", "files": [], "orders": [], "numeric_history": report,
                        "visits": [{"visit": {"visit_date": "2024-03-01"}, "numeric": report}]})
        only, = view["dates"]
        self.assertEqual(only["date"], "2024-01-05")
        self.assertEqual([(v["eye"], v["va"], v["vacc"]) for v in only["acuity"]],
                         [("OD", "0.4", "0.9"), ("OS", "0.6", "0.8")])

    def test_recent_measurements_update_their_own_dates_without_replacing_full_history(self):
        def numbers(*rows):
            return {"status": "available", "tables": [
                {"title": "眼科檢查", "headers": ["日期", "項目", "OD", "OS"], "rows": list(rows)}]}

        def publish(**values):
            patient = {"mrn": "DEMO1", "status": "collected", **values}
            self.library.save_live(patient, self.folder, incremental="recent_numeric" in values)
            return self.library.read("DEMO1")

        baseline = numbers(["2023-06-11", "VA", "0.4", "0.6"], ["2025-03-05", "VA", "0.3", "0.2"])
        before = publish(numeric_history=baseline)
        recent = dict(numbers(["2023-06-11", "VA", "0.1", "0.1"], ["2025-03-05", "VA", "0.5", ""],
                              ["2025-03-07", "VA", "0.7", "0.8"], ["2025-03-07", "VA", "0.7", "0.8"]),
                      start="2025-03-05", end="2025-03-09")
        after = publish(recent_numeric=recent)
        self.assertNotEqual(before["version"], after["version"])
        self.assertEqual({d["date"]: [v["va"] for v in d["acuity"]] for d in after["dates"]}, {
            "2023-06-11": ["0.4", "0.6"], "2025-03-05": ["0.5", "0.2"], "2025-03-07": ["0.7", "0.8"]})
        self.assertEqual(publish(recent_numeric=recent)["version"], after["version"])
        self.assertEqual(publish(recent_numeric=None)["dates"], after["dates"])
        self.assertEqual(publish(numeric_history=baseline)["dates"], after["dates"])
        followup = dict(numbers(["2025-05-30", "VA", "0.6", "0.9"]), start="2025-05-29", end="2025-05-30")
        later = publish(recent_numeric=followup)
        self.assertEqual(later["dates"][:-1], after["dates"])
        self.assertEqual(publish(recent_numeric=followup)["version"], later["version"])
        full = numbers(["2023-06-11", "VA", "0.4", "0.6"], ["2025-03-05", "VA", "0.6", "0.2"],
                       ["2025-03-07", "VA", "0.7", "0.8"])
        self.assertEqual(publish(numeric_history=full)["dates"][1]["acuity"][0]["va"], "0.6")

    def test_local_analysis_cache_preserves_manual_eye_and_limits_feature_model(self):
        self.library.import_zip(self.bundle)
        original = self.library.read("DEMO1")
        image = next(all_images(original))
        self.library.annotate("DEMO1", original["version"],
                              {"kind": "image", "id": image["id"], "eye": "OS"})
        model = SimpleNamespace(model="synthetic", version="1")
        stop = threading.Event()
        options = {"ocr": False, "cancel": stop, "progress": Mock(), "feature_model": model}
        with patch("vghks_bot.retina_vision.analyze",
                   side_effect=lambda *a, **kw: {"status": "candidate", "eye": "OD"}) as recognize:
            self.library.analyze("DEMO1", **options)
            self.assertEqual(recognize.call_count, 12)
            self.assertEqual(sum(c.kwargs.get("feature_model") is model
                                 for c in recognize.call_args_list), 4)
            self.library.analyze("DEMO1", **options)
            self.assertEqual(recognize.call_count, 12)
            stop.set()
            self.library.analyze("DEMO1", **{**options, "ocr": True})
            self.assertEqual(recognize.call_count, 12)
        images = list(all_images(self.library.read("DEMO1")))
        self.assertEqual(images[0]["eye"], "OS")
        self.assertTrue(images[0]["edited"])
        self.assertTrue(all(img["eye"] == "OD" for img in images[1:]))

    def test_reviewed_cst_keeps_original_ocr_and_does_not_cross_eyes(self):
        self.library.import_zip(self.bundle)
        candidate = {"eye": "OD", "value": 305, "name": "CST", "unit": "µm"}
        with patch("vghks_bot.retina_vision.analyze", return_value={
                "status": "ok", "eye": "OD", "metrics": [candidate], "features": [{"eye": "OD"}]}):
            self.library.analyze("DEMO1", ocr=True, progress=Mock(), cancel=threading.Event())
        original = self.library.read("DEMO1")
        edit = {"kind": "image", "id": next(all_images(original))["id"], "eye": "OD", "cst": 278}
        for bad in ({"eye": "OU"}, {"eye": ""}, {"cst": 0}, {"cst": 10000}, {"cst": True}, {"cst": 1.5}):
            with self.assertRaises(ValueError):
                self.library.annotate("DEMO1", original["version"], {**edit, **bad})
        self.library.annotate("DEMO1", original["version"], edit)
        chart = RetinaLibrary(self.library.folder).read("DEMO1")
        first = next(all_images(chart))
        self.assertEqual(first["metrics"][0]["value"], 278)
        self.assertTrue(first["metrics"][0]["verified"])
        self.assertEqual(first["ocr_metrics"], [candidate])
        changed = self.library.annotate("DEMO1", chart["version"], {**edit, "eye": "OS", "cst": None})
        other = next(all_images(changed))
        self.assertEqual(other["features"], [])
        self.assertEqual(other["metrics"], [])
        self.assertEqual(other["ocr_metrics"], [candidate])
        reverted = self.library.annotate("DEMO1", changed["version"], {**edit, "cst": None})
        self.assertEqual(next(all_images(reverted))["metrics"], [candidate])

    def test_lite_views_and_eye_edits_preserve_full_build_cst(self):
        self.library.import_zip(self.bundle)
        work = RetinaWorkbench(self.library.folder)
        subject = {"mrn": "DEMO1"}
        candidate = {"name": "CST", "eye": "OD", "value": 303, "unit": "µm"}
        with patch("vghks_bot.retina_vision.analyze", return_value={
                "status": "ok", "eye": "OD", "metrics": [candidate], "metrics_status": "ok"}):
            work.analyze("DEMO1")
        original = work.handle("read", subject)
        self.assertTrue(original["supports_cst"])
        image = {"kind": "image", "id": next(all_images(original))["id"], "eye": "OD"}

        def save(view, **fields):
            return work.handle("save", {**subject, "version": view["version"], "change": {**image, **fields}})

        def check_lite(view):
            self.assertFalse(view["supports_cst"])
            for item in all_images(view):
                self.assertEqual(item["metrics"], [])
                self.assertEqual(item["ocr_metrics"], [])
                self.assertNotIn("cst", item)
                self.assertNotIn("metrics_status", item)

        verified = save(original, cst=278)
        self.assertTrue(verified["supports_cst"])
        with patch("vghks_bot.biometry.biometry_variant", return_value="lite"):
            self.assertFalse(work.handle("list", {})["ocr"])
            self.assertFalse(work.library.read("empty")["supports_cst"])
            lite = work.handle("read", subject)
            check_lite(lite)
            with self.assertRaises(ValueError):
                save(lite, cst=321)
            # An older client may still send null when confirming an eye.
            lite = save(lite, cst=None)
            check_lite(lite)
        self.assertEqual(next(all_images(work.handle("read", subject)))["cst"], 278)
        with patch("vghks_bot.biometry.biometry_variant", return_value="lite"):
            changed = save(lite, eye="OS")
            check_lite(changed)
        opposite = next(all_images(work.handle("read", subject)))
        self.assertEqual(opposite["eye"], "OS")
        self.assertEqual(opposite["metrics"], [])
        self.assertNotIn("cst", opposite)
        with patch("vghks_bot.biometry.biometry_variant", return_value="lite"):
            check_lite(save(changed))
        restored = next(all_images(work.handle("read", subject)))
        self.assertEqual(restored["cst"], 278)
        self.assertTrue(restored["metrics"][0]["verified"])
        self.assertEqual(restored["ocr_metrics"], [candidate])

    def test_lite_analysis_does_not_replace_ocr_cache_on_feature_update(self):
        self.library.import_zip(self.bundle)
        work = RetinaWorkbench(self.library.folder)
        candidate = {"name": "CST", "eye": "OD", "value": 303, "unit": "µm"}
        with patch("vghks_bot.retina_vision.analyze", return_value={
                "status": "ok", "eye": "OD", "metrics": [candidate], "metrics_status": "ok"}):
            work.analyze("DEMO1")
        work.feature_model = SimpleNamespace(model="demo", version="2")
        with (patch("vghks_bot.biometry.biometry_variant", return_value="lite"),
              patch("vghks_bot.retina_vision.analyze", side_effect=lambda *a, **kw: {
                  "status": "ok", "eye": "OD", "metrics": [], "metrics_status": "not_requested"}) as recognize):
            work.analyze("DEMO1")
            # A feature provider revision only invalidates the four OCT pages.
            self.assertEqual(recognize.call_count, 4)
            self.assertTrue(all(not call.kwargs["ocr"] for call in recognize.call_args_list))
        restored = next(all_images(work.library.read("DEMO1")))
        self.assertEqual(restored["ocr_metrics"], [candidate])
        self.assertEqual(restored["metrics_status"], "ok")

    def test_transfer_requires_explicit_account_membership_even_if_local_chart_is_visible(self):
        members = [{"mrn": "000001", "account_id": "mine", "birthday": "1950-03-01", "sex": "女", "age": 65},
                   {"mrn": "000002", "account_id": "other", "age": 71},
                   {"mrn": "000003"}, {"mrn": "000004", "account_id": ""}]
        store = SimpleNamespace(document=Mock(return_value={"members": members}))
        app = SimpleNamespace(entered=False, account_id="mine", analysis=SimpleNamespace(store=store))
        work = RetinaWorkbench(self.folder, app)
        info = work.handle("list", {"cohort": "test"})
        self.assertEqual(info["cohort"], ["000001", "000003", "000004"])
        self.assertEqual(info["demographics"], {"000001": {"birthday": "1950-03-01", "sex": "女", "age": 65}})
        self.assertEqual(info["handoff_mrns"], ["000001"])
        self.assertEqual(work.handle("list", {})["handoff_mrns"], [])
        self.assertEqual(RetinaWorkbench(self.folder).handle("list", {})["handoff_mrns"], [])

    def test_only_online_account_cohort_members_can_start_refresh(self):
        members = [{"mrn": "000001", "account_id": "mine"}, {"mrn": "000002", "account_id": "other"}]
        store = SimpleNamespace(document=Mock(return_value={"members": members}))
        app = SimpleNamespace(entered=True, gateway=SimpleNamespace(online=True), offline_mode=False,
                              account_id="mine", analysis=SimpleNamespace(store=store))
        work = RetinaWorkbench(self.folder, app)
        self.assertEqual(work.handle("list", {"cohort": "fake"})["cohort"], ["000001"])
        args = {"cohort": "fake", "mrn": "000001", "start": "2024-01-01", "end": "2024-01-31"}
        with patch.object(work, "refresh", return_value="mocked") as refresh:
            for invalid in ({"mrn": "000002"}, {"mrn": "000003"}, {"cohort": ""},
                            {"start": "2025-01-01"}, {"end": "2024-02-31"}):
                with self.assertRaises(ValueError):
                    work.handle("refresh", {**args, **invalid})
            with patch.object(app, "offline_mode", True), self.assertRaises(ValueError):
                work.handle("refresh", args)
            refresh.assert_not_called()
            self.assertEqual(work.handle("refresh", args), {"ok": True})
            work.worker.join(3)
            refresh.assert_called_once_with("000001", ("2024-01-01", "2024-01-31"), members[0])
            self.assertFalse(work.status()["active"])

    def test_live_refresh_limits_attachments_and_keeps_older_ivi(self):
        app = SimpleNamespace(entered=True, gateway=SimpleNamespace(online=True), offline_mode=False,
                              account_id="a", accounts={"a": SimpleNamespace(username="TEST", password="mock")})
        work = RetinaWorkbench(self.folder, app)
        mrn = "000001"
        day = demo._FOLLOWUP.isoformat()
        with demo.connect(None, Job(self.folder, [mrn])) as sdk:
            surgery = sdk.records.get_surgery_history(mrn, None)[0]
            ref = PdfAttachmentRef(mrn, f"//HFS01_1A0/OPG/{mrn}/REQ/demo.pdf")
            sdk.records.get_surgery_history = Mock(return_value=[
                replace(surgery, surgery_record_available=True, surgery_record_refs=(ref,))])
            sdk.records.download_surgery_record = Mock(side_effect=AssertionError("out-of-period PDF"))
            for target, method in ((sdk.records, "get_numeric_report"), (sdk.records, "get_soap"),
                                   (sdk.orders, "get_case_orders"), (sdk.orders, "get_order_report"),
                                   (sdk.orders, "download_pacs_image")):
                setattr(target, method, Mock(wraps=getattr(target, method)))
            with patch("vghks_bot.retina_workbench.connect") as connect:
                connect.return_value.__enter__.return_value = sdk
                work.refresh(mrn, (day, day))
            self.assertEqual(sdk.orders.get_case_orders.call_count, 1)
            self.assertEqual(sdk.records.get_numeric_report.call_count, 1)
            self.assertEqual(sdk.records.get_soap.call_count, 2)
            self.assertEqual({c.args[0].case_no for c in sdk.orders.get_order_report.call_args_list}, {"2"})
            self.assertEqual(sdk.orders.download_pacs_image.call_count, 6)
            sdk.records.download_surgery_record.assert_not_called()
        chart = work.library.read(mrn)
        self.assertEqual([d["date"] for d in chart["dates"] if d["reports"]], [day])
        self.assertEqual([e["date"] for e in chart["events"]], [demo._FIRST.isoformat()])
        with patch("vghks_bot.retina_workbench.connect", new=demo.connect):
            work.refresh(mrn, None)
            self.assertEqual(len(list(all_images(work.library.read(mrn)))), 12)
            work.refresh(mrn, (day, day))
            self.assertEqual(len(list(all_images(work.library.read(mrn)))), 12)

    def test_account_shell_and_read_only_boundary(self):
        app = BotApplication(Settings(), self.folder, BotSyntheticSDK)
        self.addCleanup(app.close)
        keys = [app.login({"username": name, "password": "synthetic"})["account"]["id"]
                for name in ("FIRST", "SECOND")]
        own, other = [f"/api/accounts/{k}/analysis/" for k in keys]
        with _serve(BotServer(0, app)) as request:
            status, body = request(f"/tools?module=retina&account={keys[0]}")
            self.assertEqual(status, 200)
            self.assertIn(b"retina.js", body)
            self.assertEqual(request(own + "retina/list", {}, auth=False)[0], 401)
            self.assertEqual(request(own + "retina/import", {}, csrf=False)[0], 403)
            self.assertEqual(request(own + "retina/import", b"not a bundle")[0], 400)
            status, payload = request(own + "retina/import", self.bundle.read_bytes())
            self.assertEqual((status, json.loads(payload)["loaded"]), (200, ["DEMO1", "DEMO2"]))
            self.assertEqual(request(own + "retina/read", {"mrn": "DEMO3"})[0], 400)
            subject = {"mrn": "DEMO1"}
            self.assertEqual(request(own + "retina/refresh", subject)[0], 400)
            chart = json.loads(request(own + "retina/read", subject)[1])
            sha = next(all_images(chart))["asset"]
            asset = f"asset?retina=1&id={sha}&mrn=DEMO1"
            self.assertEqual(request(own + asset, auth=False)[0], 401)
            self.assertEqual(request(own + asset.replace("DEMO1", "DEMO2"))[0], 404)
            status, data = request(own + asset)
            self.assertEqual((status, hashlib.sha256(data).hexdigest()), (200, sha))
            self.assertEqual(request(other + asset)[0], 404)
            self.assertEqual(request(other + "retina/read", subject)[0], 400)
            with patch.object(app, "read_only", True):
                self.assertEqual(request(own + "retina/read", subject)[0], 200)
                self.assertEqual(request(own + "retina/import", self.bundle.read_bytes())[0], 400)
                self.assertEqual(request(own + "retina/analyze", subject)[0], 400)
