"""Synthetic IVI snapshots. All intermediate reads use the actual SQLite store."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from retina_demo import legacy_bundle

from vghks_bot.retina_case import all_images
from vghks_bot.retina_download.archive import encoded
from vghks_bot.retina_library import RetinaLibrary
from vghks_bot.settings import today

MRN = "DEMO1"
VISIT = {"mrn": MRN, "case_type": "O", "visit_date": "2025-01-14", "case_no": "1", "section_code": "70"}


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lib = RetinaLibrary(self.path / "store")

    def publish(self, *, partial=True, incremental=False, **sections):
        return self.lib.save_live({"mrn": MRN, "status": "collected", **sections}, self.path,
                                  partial=partial, incremental=incremental)

    def asset(self, name, mime="image/jpeg"):
        content = ("synthetic-" + name).encode()
        (self.path / name).write_bytes(content)
        return {"path": name, "media_type": mime, "sha256": hashlib.sha256(content).hexdigest()}

    def read(self):
        return RetinaLibrary(self.lib.folder).read(MRN)

    def test_interrupted_text_then_numbers_then_images_preserve_edits_and_skips(self):
        visit = {"visit": VISIT, "soap": {"soap": "s/p IVI-V OD 20250114"}}
        self.assertTrue(self.publish(visits=[visit]))
        first = self.read()
        self.assertTrue(first["partial"])
        event, = first["events"]
        change = {"kind": "event", "id": event["id"], "date": event["date"], "eye": "OS", "drug": "E8"}
        amended = self.lib.annotate(MRN, first["version"], change)
        table = {"title": "Va", "headers": ["日期", "OD", "OS"], "rows": [["2025-01-14", "0.3", "0.4"]]}
        numbers = {"visit": VISIT, "numeric": {"tables": [table]}}
        self.assertTrue(self.publish(visits=[numbers]))
        self.assertNotIn("soap", numbers)
        second = self.read()
        self.assertNotEqual(second["version"], amended["version"])
        self.assertEqual(second["soap"], first["soap"])
        self.assertEqual([v["va"] for v in second["dates"][0]["acuity"]], ["0.3", "0.4"])
        asset = self.asset("test.jpg")
        report = {"mrn": MRN, "id": "oct", "name": "Microsonography", "selection": "selected",
                  "execution_date": "2025-01-14", "attachments": [{**asset, "id": "a", "status": "ready"}]}
        self.assertTrue(self.publish(orders=[report], files=[asset]))
        third = self.read()
        self.assertEqual(third["events"], amended["events"])
        self.assertEqual(third["dates"][0]["acuity"], second["dates"][0]["acuity"])
        self.assertEqual(next(all_images(third))["asset"], asset["sha256"])
        with patch.object(Path, "read_bytes", side_effect=AssertionError("duplicate image read")), \
                patch("vghks_bot.retina_library.project", side_effect=AssertionError("duplicate projection")):
            self.assertFalse(self.publish(orders=[report], files=[asset], counts={"cached": 22}))
            self.assertTrue(self.publish(partial=False))
            self.assertFalse(self.publish(partial=False))
        final = self.read()
        self.assertFalse(final["partial"])
        self.assertEqual(final["version"], third["version"])
        self.assertTrue(self.publish(partial=False, status="partial"))
        self.assertTrue(self.read()["partial"])

    def test_shorter_refresh_keeps_notes_and_ready_attachments_during_failures(self):
        note = self.asset("note.pdf", "application/pdf")
        surgery = {"surgery_date": VISIT["visit_date"], "procedure": "IVI-V OD", "attachments": [note]}
        soap = {"visit": VISIT, "soap": {"soap": "first note", "attachments": [note]}}
        self.publish(visits=[soap], surgery={"status": "complete", "records": [surgery]}, files=[note])
        updated = {"visit": VISIT, "soap": {"soap": "updated", "attachments": []}}
        self.publish(visits=[updated], surgery={"status": "partial", "records": []})
        self.assertEqual(updated["soap"]["attachments"], [])
        chart = self.read()
        self.assertEqual(len(chart["records"]), 2)
        self.assertEqual(chart["soap"]["text"], "updated")
        self.assertTrue(all(r["attachments"][0]["asset"] == note["sha256"] for r in chart["records"]))

        first, second = self.asset("first.jpg"), self.asset("second.jpg")
        order = {"mrn": MRN, "id": "oct", "name": "Microsonography", "selection": "selected",
                 "execution_date": VISIT["visit_date"], "report_status": "ready"}
        self.publish(orders=[{**order, "attachments": [{**first, "id": "a", "status": "ready"}]}], files=[first])
        self.publish(orders=[{**order, "selection": "unselected", "attachments": []}])
        self.assertEqual(next(all_images(self.read()))["asset"], first["sha256"])
        self.publish(orders=[{**order, "report_status": "partial", "attachments": [
            {"id": "a", "status": "failed"}, {**second, "id": "b", "status": "ready"}]}], files=[second])
        self.assertEqual([i["asset"] for i in all_images(self.read())], [first["sha256"], second["sha256"]])

    def test_daily_progress_can_only_restore_a_previously_complete_chart(self):
        self.publish(incremental=True, partial=False)
        self.assertTrue(self.read()["partial"])
        self.publish(partial=False, status="partial", issues=[{"code": "PRIOR_GAP"}])
        self.publish(incremental=True, visits=[{"visit": VISIT}], issues=[])
        self.publish(incremental=True, partial=False, issues=[])
        self.assertTrue(self.read()["partial"])
        self.assertIn("PRIOR_GAP", self.read()["issues"][0])
        self.publish(partial=False, issues=[])
        self.assertFalse(self.read()["partial"])
        self.publish(incremental=True)
        self.assertTrue(self.read()["partial"])
        self.publish(incremental=True, visits=[{"visit": VISIT, "soap": {"soap": "updated"}}])
        self.assertTrue(self.read()["partial"])
        self.publish(incremental=True, partial=False)
        self.assertFalse(self.read()["partial"])
        self.publish(incremental=True, partial=False, status="partial")
        self.publish(incremental=True, partial=False)
        self.assertTrue(self.read()["partial"])

    def test_an_interrupted_previous_day_is_not_completed_by_todays_image_refresh(self):
        from datetime import timedelta

        self.publish(partial=False, visits=[{"visit": VISIT}])
        with patch("vghks_bot.retina_library.today", return_value=today() - timedelta(days=1)):
            self.publish(incremental=True)
        self.assertTrue(self.read()["partial"])
        self.publish(incremental=True, partial=False)
        self.assertTrue(self.read()["partial"])

    def test_image_revision_allows_unrelated_progress_but_rejects_stale_edits_and_predictions(self):
        self.lib.import_zip(legacy_bundle(self.path))
        original = self.read()
        image = next(all_images(original))
        edit = {"kind": "image", "id": image["id"], "eye": "OS"}
        self.publish(visits=[{"visit": {**VISIT, "case_no": "9"}, "soap": {"soap": "new note"}}])
        with self.assertRaises(ValueError):
            self.lib.annotate(MRN, original["version"], edit)
        edit["image_revision"] = image["image_revision"]
        current = self.lib.annotate(MRN, original["version"], edit)
        reviewed = next(all_images(current))
        self.assertTrue(reviewed["edited"])
        self.assertNotEqual(reviewed["image_revision"], edit["image_revision"])
        with self.assertRaises(ValueError):
            self.lib.annotate(MRN, original["version"], edit)
        edit["image_revision"] = reviewed["image_revision"]
        with self.lib.db(write=True) as db:
            db.execute("UPDATE blobs SET prediction=? WHERE mrn=? AND sha=?",
                       (encoded({"eye": "OD"}), MRN, image["asset"]))
        with self.assertRaises(ValueError):
            self.lib.annotate(MRN, current["version"], edit)
        self.assertEqual(next(all_images(self.read()))["eye"], "OS")

    def test_independent_reviews_survive_timeline_refresh_and_are_reset_only_by_own_zip(self):
        bundle = legacy_bundle(self.path)
        with ZipFile(bundle) as archive:
            original = json.loads(archive.read("patients/01/patient.json"))["reviews"]
        self.assertTrue(self.lib.save_reviews(MRN, original))
        self.assertFalse(self.lib.save_reviews(MRN, original))
        self.assertEqual(self.lib.reviews(MRN), self.read()["reviews"])
        self.assertEqual(self.lib.reviews("DEMO2"), [])
        self.publish(visits=[{"visit": VISIT}])
        chart = self.read()
        saved = {"period": ["2025-01-01", "2025-12-01"], "hash": "synthetic"}
        self.lib.save_coverage(MRN, saved)
        self.lib.save_coverage("DEMO3", saved)
        record = original["records"][0]
        extra = {**record, "apply_seq": "99"}
        self.assertTrue(self.lib.save_reviews(MRN, {"status": "partial", "records": [extra]}))
        self.assertFalse(self.lib.save_reviews(MRN, {"status": "unavailable", "records": []}))
        self.assertEqual(self.read()["version"], chart["version"])
        self.assertEqual(len(self.read()["reviews"]), 2)
        self.assertFalse(self.publish(reviews=None))
        self.assertEqual(len(self.lib.reviews(MRN)), 2)
        self.assertEqual(self.lib.coverage(MRN), saved)
        with self.assertRaises(ValueError):
            self.lib.save_reviews("DEMO2", original)
        self.lib.import_zip(bundle)
        self.assertIsNone(self.lib.coverage(MRN))
        self.assertEqual(self.lib.coverage("DEMO3"), saved)
        self.assertEqual(len(self.lib.reviews(MRN)), 1)
        self.assertEqual(self.lib.reviews(MRN), self.read()["reviews"])

    def test_bad_publication_rolls_back_and_skipped_patients_are_never_installed(self):
        self.assertFalse(self.publish(status="skipped"))
        self.assertEqual(self.lib.members(), [])
        self.publish(visits=[{"visit": VISIT}])
        before = self.read()
        good, bad = self.asset("a.jpg"), self.asset("b.jpg")
        with self.assertRaises(ValueError):
            self.publish(files=[good, {**bad, "sha256": "0" * 64}])
        with self.assertRaises(ValueError):
            self.lib.blob(MRN, good["sha256"])
        self.assertEqual(before, self.read())
