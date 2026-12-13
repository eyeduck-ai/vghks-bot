"""Synthetic checks for source-local IVI re-evaluation and versioned report readers."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vghks_bot import retina_ivi
from vghks_bot.retina_case import all_images
from vghks_bot.retina_download.archive import encoded
from vghks_bot.retina_library import RetinaLibrary

MRN = "DEMO1"
DAY = "2025-01-02"
OCT = {"mrn": MRN, "id": "oct", "name": "Microsonography", "execution_date": DAY,
       "selection": "selected", "report_status": "ready"}


def visit(day, note):
    return {"visit": {"mrn": MRN, "case_type": "O", "visit_date": day,
                      "case_no": day, "section_code": "70"}, "soap": {"soap": note}}


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lib = RetinaLibrary(self.root / "store")

    def save(self, *, partial=False, **kwargs):
        return self.lib.save_live({"mrn": MRN, "status": "collected", **kwargs}, self.root, partial=partial)

    def report(self, names, *, stage=False, **fields):
        attachments = []
        for name in names:
            binary = ("synthetic-" + name).encode()
            (self.root / name).write_bytes(binary)
            attachments.append({"id": name, "status": "ready", "sha256": hashlib.sha256(binary).hexdigest(),
                                "media_type": "image/jpeg", "path": name})
        order = {**OCT, "attachments": attachments, **fields}
        self.save(orders=[order], files=attachments, partial=stage)
        return self.lib.read(MRN)

    def assert_extraction(self):
        with self.lib.db() as db:
            raw, = db.execute("SELECT raw FROM subjects WHERE mrn=?", (MRN,)).fetchone()
        expected = [dict(e, edited=False, excluded=False) for e in retina_ivi.extract(json.loads(raw))]
        self.assertEqual(self.lib.read(MRN)["events"], expected)

    def test_order_only_publication_skips_history_va_and_event_resolution_even_after_restart(self):
        self.save(visits=[visit(DAY, "s/p IVI-V OD 20250102")])
        self.lib = RetinaLibrary(self.lib.folder)
        with patch("vghks_bot.retina_ivi._history", side_effect=AssertionError("old SOAP")), \
                patch("vghks_bot.retina_ivi._resolve", side_effect=AssertionError("old IVI")), \
                patch("vghks_bot.retina_case._acuity", side_effect=AssertionError("old VA")):
            self.report("a", stage=True, report_status="partial")
            data = self.report("ab")
            self.assertEqual(data["events"][0]["eye"], "OD")
        self.assert_extraction()

    def test_correction_reparses_only_changed_soap_and_retires_removed_dates(self):
        self.save(visits=[visit(DAY, "s/p IVI-V OD 20250102"), visit("2025-02-02", "s/p IVI-V OD 20250202")])
        with patch.object(retina_ivi, "_history", wraps=retina_ivi._history) as parser:
            self.save(visits=[visit("2025-03-02", "s/p IVI-E2 OS 20250102, IVI-V OD 20250302")])
            self.assertEqual(parser.call_count, 1)
            self.assertEqual([e["eye"] for e in self.lib.read(MRN)["events"]], ["OS", "OD", "OD"])
            parser.reset_mock()
            self.save(visits=[visit("2025-03-02", "s/p IVI-E8 OD 20250102")])
            self.assertEqual(parser.call_count, 1)
        self.assertEqual([e["drug"] for e in self.lib.read(MRN)["events"]], ["E8", "V"])
        self.assert_extraction()

    def test_prescription_awaiting_confirmation_survives_reopen_then_order_cancellation(self):
        row = visit(DAY, "s/p")
        row["soap"]["soap_structure"] = {"medications": [{"name": "Vabysmo Inj", "route": "IVR"}]}
        self.save(visits=[row])
        self.assertFalse(self.lib.read(MRN)["events"])
        self.lib = RetinaLibrary(self.lib.folder)
        procedure = {**OCT, "selection": "automatic", "name": "Intravitreous injection"}
        self.save(orders=[procedure])
        self.assertTrue(self.lib.read(MRN)["events"][0]["procedure_confirmed"])
        self.assert_extraction()
        self.save(orders=[{**procedure, "report_status": "not_executed"}])
        self.assertFalse(self.lib.read(MRN)["events"])
        self.assert_extraction()

    def test_complete_manifest_replaces_partial_union_and_retains_prior_edits_read_only(self):
        original = self.report("ab")
        first, shared = all_images(original)
        rid = original["dates"][0]["reports"][0]["id"]
        self.lib.annotate(MRN, original["version"], {"kind": "image", "id": first["id"], "eye": "OD"})
        pending = self.report("c", stage=True, report_status="partial")
        self.assertEqual(len(list(all_images(pending))), 3)
        self.assertFalse(self.lib.report_history(MRN, rid))
        updated = self.report("bc")
        report = updated["dates"][0]["reports"][0]
        self.assertTrue(report["has_history"])
        self.assertEqual([i["id"] for i in all_images(updated)],
                         [shared["id"], list(all_images(pending))[-1]["id"]])
        self.report("bc")
        self.lib.annotate(MRN, updated["version"], {"kind": "image", "id": shared["id"], "eye": "OS"})
        prior, = self.lib.report_history(MRN, rid)
        self.assertEqual([i["eye"] for i in prior["report"]["images"]], ["OD", ""])
        self.assertEqual(self.lib.blob(MRN, first["asset"])[0], b"synthetic-a")
        with self.assertRaises(ValueError):
            self.lib.annotate(MRN, self.lib.read(MRN)["version"],
                              {"kind": "image", "id": first["id"], "eye": "OS"})
        self.assertFalse(self.lib.report_history("DEMO2", rid))
        with self.assertRaises(ValueError):
            self.lib.report_history(MRN, rid, version=updated["version"])

    def test_existing_library_retains_last_complete_version_across_upgrade_and_restart(self):
        original = self.report("ab")
        report = original["dates"][0]["reports"][0]
        with self.lib.db(write=True) as db:
            db.execute("DROP TABLE report_versions")
            db.execute("DROP TABLE ivi_sources")
        self.assertEqual(self.lib.read(MRN), original)
        self.assertFalse(self.lib.report_history(MRN, report["id"]))
        self.report("c", stage=True, report_status="partial")
        self.lib = RetinaLibrary(self.lib.folder)
        active = self.report("bc")
        version, = self.lib.report_history(MRN, report["id"], version=active["version"])
        self.assertEqual(version["report"]["images"][0]["asset"], report["images"][0]["asset"])
        self.assertEqual(len(version["report"]["images"]), 2)

    def test_changed_bytes_at_the_same_reference_do_not_inherit_a_manual_eye(self):
        original = self.report("a")
        first, = all_images(original)
        self.lib.annotate(MRN, original["version"], {"kind": "image", "id": first["id"], "eye": "OS"})
        data = b"new synthetic binary"
        (self.root / "b").write_bytes(data)
        item = {"id": "a", "path": "b", "status": "ready", "media_type": "image/jpeg",
                "sha256": hashlib.sha256(data).hexdigest()}
        self.save(orders=[{**OCT, "attachments": [item]}], files=[item])
        current = self.lib.read(MRN)
        new, = all_images(current)
        self.assertNotEqual(new["id"], first["id"])
        self.assertEqual(new["eye"], "")
        history, = self.lib.report_history(MRN, current["dates"][0]["reports"][0]["id"])
        self.assertEqual(history["report"]["images"][0]["eye"], "OS")

    def test_revision_upgrade_regenerates_the_subject_even_when_source_is_unchanged(self):
        source = [visit(DAY, "s/p IVI-V OD 20250102")]
        self.save(visits=source)
        with self.lib.db(write=True) as db:
            data = json.loads(db.execute("SELECT data FROM subjects WHERE mrn=?", (MRN,)).fetchone()[0])
            data["ivi_revision"] = -1
            data["events"] = []
            db.execute("UPDATE subjects SET data=? WHERE mrn=?", (encoded(data), MRN))
            db.execute("UPDATE ivi_sources SET signature='older' WHERE mrn=?", (MRN,))
        with patch.object(retina_ivi, "_history", wraps=retina_ivi._history) as parser:
            self.assertTrue(self.save(visits=source))
            self.assertEqual(parser.call_count, 1)
        self.assert_extraction()

    def test_empty_manifest_requires_positive_evidence_and_repeats_do_not_make_versions(self):
        first = self.report("ab")
        rid = first["dates"][0]["reports"][0]["id"]
        for status in ["failed", "no_data", "ready"]:
            pending = self.report("", report_status=status, manifest_complete=False)
            self.assertEqual(len(list(all_images(pending))), 2)
        self.assertFalse(self.lib.report_history(MRN, rid))
        removed = self.report("", report_status="no_data", manifest_complete=True, issues=["NO_DOWNLOADABLE_ATTACHMENT"])
        self.assertFalse(list(all_images(removed)))
        self.assertEqual(len(self.lib.report_history(MRN, rid)), 1)

    def test_records_are_filtered_by_version_date_and_evidence_link(self):
        self.save(visits=[visit(DAY, "s/p IVI-V OD 20250102"), visit("2025-02-02", "later")],
                  surgery={"status": "complete", "records": [{"surgery_date": DAY, "procedure": "IVI-V OD"}]})
        chart = self.lib.read(MRN)
        version = chart["version"]
        self.assertEqual(self.lib.records(MRN, version), chart["records"])
        self.assertEqual(len(self.lib.records(MRN, version, date=DAY)), 2)
        single, = self.lib.records(MRN, version, soap_id="soap-0")
        self.assertEqual(single["date"], DAY)
        self.assertFalse(self.lib.records(MRN, version, soap_id="soap-0", date="2025-02-02"))
        self.save(visits=[visit(DAY, "amended")])
        with self.assertRaises(ValueError):
            self.lib.records(MRN, version)
        with self.assertRaises(ValueError):
            self.lib.records("DEMO2", version)

    def test_bilateral_evidence_is_stored_once_and_lazy_lookup_uses_original_date(self):
        self.save(visits=[visit(DAY, "s/p IVI-V OU 20250102")])
        initial = self.lib.read(MRN)
        lazy = self.lib.read(MRN, lazy_evidence=True)
        self.assertEqual(len(lazy["events"]), 2)
        for event in lazy["events"]:
            self.assertNotIn("evidence", event)
            self.assertTrue(event["lazy_evidence"])
            self.assertEqual(self.lib.evidence(MRN, lazy["version"], event["id"]),
                             initial["events"][0]["evidence"])
        with self.lib.db() as db:
            self.assertEqual(db.execute("SELECT day FROM ivi_evidence WHERE mrn=?", (MRN,)).fetchall(), [(DAY,)])
        key = lazy["events"][0]["id"]
        amended = self.lib.annotate(MRN, lazy["version"], {
            "kind": "event", "id": key, "date": "2025-01-03", "eye": "OD", "drug": "L"})
        self.assertEqual(self.lib.evidence(MRN, amended["version"], key), initial["events"][0]["evidence"])
        with self.assertRaises(ValueError):
            self.lib.evidence(MRN, lazy["version"], key)
        self.save(visits=[visit(DAY, "no procedure")])
        with self.lib.db() as db:
            self.assertEqual(db.execute("SELECT day FROM ivi_evidence WHERE mrn=?", (MRN,)).fetchall(), [])
        self.assertEqual(self.lib.evidence(MRN, self.lib.read(MRN)["version"], key), [])
