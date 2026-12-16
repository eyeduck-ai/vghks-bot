"""Portable glaucoma ZIPs are read in place. Only synthetic cases and attachments."""
import hashlib
import json
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from vghks_bot.glaucoma_archive import GlaucomaArchive
from vghks_bot.retina_download.archive import GLAUCOMA_SCHEMA, asset_path, encoded, export_zip

VISIT, EXECUTED = "2025-02-10", "2025-02-13"
VF = "Visual field octopus (Hunphrey)"
JPG = b"\xff\xd8\xffsynthetic-field\xff\xd9"
PDF = b"%PDF-1.4\n% synthetic only\n%%EOF\n"


def patient(root, slot):
    mrn = f"DEMO{slot}"
    visit = {"mrn": mrn, "lookup_mrn": "", "case_no": "one", "case_type": "O",
             "section_name": "眼科", "section_code": "70", "visit_date": VISIT}
    prescription = {"name": "Azarga Eye Drops 5ml", "route": "OU", "days": "28",
                    "chronic_period_index": 0, "prescription_type": "chronic"}
    structure = {"present_sections": ["MEDICATIONS"], "medications": [prescription],
                 "chronic_prescription_periods": [{"start_date": VISIT, "end_date": "2025-05-05"}]}
    soap = {"status": "available", "soap": "合成慢箋", "soap_structure": structure}
    va = {"title": "Va", "headers": ["日期", "OD", "OS"], "rows": [[VISIT, "0.6", "HM"]]}
    iop = {"title": "IOP-pneumo", "headers": ["OD", "OS"], "rows": [["16", "17"]]}
    visits = [{"visit": visit, "soap": soap, "numeric": {"tables": [va, iop]}},
              {"visit": {**visit, "case_no": "two"}, "soap": {"status": "available", "soap": "合成複診"}}]
    orders, files = [], []
    for label, data, mime in ((VF, JPG, "image/jpeg"), ("Microsonography", PDF, "application/pdf")):
        sha = hashlib.sha256(data).hexdigest()
        path = asset_path(slot, sha, mime)
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(data)
        file = {"sha256": sha, "path": path, "size": len(data), "media_type": mime}
        files.append(file)
        orders.append({**visit, "source_mrn": mrn, "id": f"synthetic-{len(files)}", "name": label,
                       "order_date": VISIT, "execution_date": EXECUTED + " 12:10", "selection": "selected",
                       "report_status": "ready", "attachments": [{**file, "status": "ready"}],
                       "reports": [{"text": "合成檢查\n連結 https://private.invalid/test",
                                    "fields": {"結果": "合成資料", "url": "secret-marker"}}]})
    return {"mrn": mrn, "orders": orders, "visits": visits, "numeric_history": {"tables": [va]},
            "files": files, "counts": {}, "date_range": [VISIT, VISIT], "issues": [], "status": "collected"}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.first = patient(self.root, 1)

    def export(self, *others):
        # Consecutive subtests can share the same Windows clock tick.
        destination = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        return export_zip(destination, self.root, [self.first, *others], [VF, "Microsonography"],
                          demo=True, schema=GLAUCOMA_SCHEMA)

    def test_procedure_titles_and_execution_require_exact_dates_and_verified_sources(self):
        order = {**self.first["orders"][0], "name": "Iridotomy OS", "selection": "unselected",
                 "report_status": "unselected", "status": "已執行", "attachments": [], "reports": []}
        for i, update in enumerate([{}, {"status": "未執行"}, {"status": "執行中"}, {"status": "取消"},
                                    {"status": "完成 (已取消)"}, {"status": ""}, {"execution_date": ""},
                                    {"execution_date": "2999-01-01"},
                                    {"name": "IridotomyPlan"}, {"name": "Planned Iridotomy"}]):
            self.first["orders"].append({**order, "id": f"order{i}", **update})
        surgery = {"procedure": "青光眼手術", "titles": ["Trabeculectomy 右眼"], "surgery_date": VISIT}
        self.first["surgery"] = {"status": "complete", "records": [
            surgery, surgery, {**surgery, "surgery_date": "2025-02-31"},
            {**surgery, "surgery_date": "2999-01-01"}, {**surgery, "surgery_date": VISIT + " ~ " + EXECUTED},
            {**surgery, "titles": ["Trabeculotomy OS"]}, {**surgery, "titles": ["S/P trabeculectomy OU"]},
        ]}
        with closing(GlaucomaArchive(self.export())) as archive:
            view = archive.read("DEMO1")
            self.assertEqual([(e["kind"], e["eye"], e["date"]) for day in view["dates"] for e in day["events"]],
                             [("trabeculectomy", "OD", VISIT), ("iridotomy", "OS", EXECUTED)])
            self.assertEqual(len(view["issues"]), 2)
        surgery["mrn"] = "DEMO2"
        with self.assertRaises(ValueError):
            GlaucomaArchive(self.export())

    def test_portable_view_reuses_measurements_and_links_notes_and_files_without_extracting(self):
        path = self.export()
        before = set(self.root.rglob("*"))
        with patch("socket.socket", side_effect=AssertionError("離線不連線")), closing(GlaucomaArchive(path)) as archive:
            self.assertTrue(archive.demo)
            person, = archive.members
            self.assertEqual((person["mrn"], person["name"], person["status"]), ("DEMO1", "個案 01", "completed"))
            view = archive.read("DEMO1")
            self.assertEqual(view["issues"], [])
            for excluded in ("secret-marker", "private.invalid", "patients/", "合成慢箋", "soap_structure"):
                self.assertNotIn(excluded, str(view))
            first, last = view["dates"]
            self.assertEqual((first["date"], last["date"]), (VISIT, EXECUTED))
            self.assertCountEqual([(m["exam"], m["raw"]) for m in first["measurements"]],
                                  [("Va", "0.6"), ("Va", "HM"), ("IOP-pneumo", "16"), ("IOP-pneumo", "17")])
            rx, = view["medications"]
            self.assertEqual((rx["drug"], rx["start"], rx["end"]), ("Azarga", VISIT, "2025-05-05"))
            notes = {v["case_no"]: archive.soap("DEMO1", v["id"], v["updated_at"]) for v in first["visits"]}
            self.assertEqual(notes["one"]["id"], rx["visit_id"])
            self.assertEqual(notes["two"]["soap"], "合成複診")
            self.assertEqual(notes["one"]["soap_structure"]["medications"][0]["days"], "28")
            self.assertCountEqual([r["kind"] for r in last["reports"]], ["vf", "oct"])
            for report in last["reports"]:
                self.assertTrue(report["complete"])
                self.assertEqual(report["time"], "12:10")
                self.assertIn("合成資料", report["text"])
                image, = report["images"]
                self.assertEqual(set(image), {"digest", "mime"})
                expected = JPG if report["kind"] == "vf" else PDF
                self.assertEqual(archive.asset("DEMO1", report["id"], image["digest"]), (expected, image["mime"]))
        self.assertEqual(before, set(self.root.rglob("*")))
        with self.assertRaises(ValueError):
            archive.read("DEMO1")

    def test_optional_patient_fields_stay_in_the_header_and_do_not_carry_over(self):
        self.first.update(name="合成病人", birthday="1962-03-01", sex="女", age=63, phone="private")
        with closing(GlaucomaArchive(self.export(patient(self.root, 2)))) as archive:
            first, second = archive.members
            self.assertEqual((first["name"], first["birthday"], first["sex"], first["age"]),
                             ("合成病人", "1962-03-01", "女", 63))
            self.assertNotIn("phone", first)
            for field in ("age", "birthday", "sex"):
                self.assertNotIn(field, second)
                self.assertNotIn(field, archive.read("DEMO1"))

    def test_bound_to_member_report_visit_and_version_even_with_identical_bytes(self):
        with closing(GlaucomaArchive(self.export(patient(self.root, 2)))) as archive:
            one, two = archive.read("DEMO1")["dates"]
            vf, oct_report = two["reports"]
            note = one["visits"][0]
            sha = vf["images"][0]["digest"]
            with self.assertRaises(ValueError):
                archive.read("DEMO3")
            with self.assertRaises(ValueError):
                archive.soap("DEMO2", note["id"], note["updated_at"])
            with self.assertRaises(ValueError):
                archive.soap("DEMO1", note["id"], "stale")
            with self.assertRaises(ValueError):
                archive.asset("DEMO2", vf["id"], sha)
            with self.assertRaises(ValueError):
                archive.asset("DEMO1", oct_report["id"], sha)

    def test_legacy_review_gaps_do_not_affect_clinical_completeness(self):
        previous = [{"kind": kind} for kind in ("review", "review_index", "review_detail", "review_orders")]
        self.first.update(status="partial", issues=previous, reviews={"records": [{"note": "legacy-only"}]})
        mixed = patient(self.root, 2)
        mixed.update(status="partial", issues=[*previous, {"kind": "soap"}])
        with closing(GlaucomaArchive(self.export(mixed))) as archive:
            self.assertEqual([m["status"] for m in archive.members], ["completed", "partial"])
            self.assertEqual(archive.read("DEMO1")["issues"], [])
            self.assertNotIn("legacy-only", str(archive.read("DEMO1")))
            self.assertTrue(archive.read("DEMO2")["issues"])

    def test_numeric_warning_requires_matching_source_and_unrelated_aligned_table(self):
        warning = "NUMERIC_PARSE_PARTIAL"
        gap = {"kind": "numeric", "date": VISIT, "case_no": "one", "code": warning}
        sample = {"title": "KM", "headers": ["日期", "KM", "OD", "OS"],
                  "header_rows": [["日期", "KM"], ["OD", "OS"]],
                  "column_paths": [["日期"], ["KM", "OD"], ["KM", "OS"]],
                  "rows": [[VISIT, "x", "y"]], "parsing_issues": ["NUMERIC_HEADER_SPAN_MISMATCH"]}
        for table, extra, expected in (
            (sample, [], "completed"),
            (sample, [{"kind": "numeric", "date": VISIT, "case_no": "two", "code": warning}], "partial"),
            ({**sample, "rows": [[VISIT, "x"]]}, [], "partial"),
            ({**sample, "title": "Va", "header_rows": [["日期", "Va"], ["OD", "OS"]],
              "column_paths": [["日期"], ["Va", "OD"], ["Va", "OS"]]}, [], "partial"),
        ):
            self.first = patient(self.root, 1)
            source = self.first["visits"][0]["numeric"]
            source.update(issues=[warning])
            source["tables"].append(table)
            self.first.update(status="partial", issues=[gap, *extra])
            with self.subTest(table=table, extra=extra), closing(GlaucomaArchive(self.export())) as archive:
                self.assertEqual(archive.members[0]["status"], expected)
                self.assertEqual(bool(archive.read("DEMO1")["issues"]), expected == "partial")

    def test_unrelated_history_warning_does_not_hide_surgery_or_report_gaps(self):
        self.first.update(status="partial", issues=[
            {"kind": "history", "code": "NUMERIC_PARSE_PARTIAL"}, {"kind": "review"},
            {"kind": "surgery_index"}, {"kind": "missing_attachment"},
        ])
        history = self.first["numeric_history"]
        history.update(issues=["NUMERIC_PARSE_PARTIAL"])
        history["tables"].append({
            "title": "KM", "headers": ["日期", "KM", "OD", "OS"], "header_rows": [["日期", "KM"], ["OD", "OS"]],
            "column_paths": [["日期"], ["KM", "OD"], ["KM", "OS"]],
            "rows": [[VISIT, "x", "y"]], "parsing_issues": ["NUMERIC_HEADER_SPAN_MISMATCH"],
        })
        with closing(GlaucomaArchive(self.export())) as archive:
            self.assertEqual(archive.members[0]["status"], "partial")
            self.assertCountEqual(archive.read("DEMO1")["issues"], [
                "手術清單未取得或不完整。", "部分檢查未提供可下載的影像或 PDF。",
            ])

    def test_partial_skipped_and_missing_execution_are_distinguished(self):
        self.first.update(status="partial", issues=[{"kind": "report"}])
        self.first["orders"][0]["execution_date"] = ""
        self.first["orders"][1]["report_status"] = "partial"
        other = {"mrn": "DEMO2", "status": "skipped", "issues": [{"kind": "visits"}],
                 "counts": {}, "date_range": [], "files": []}
        with closing(GlaucomaArchive(self.export(other))) as archive:
            self.assertEqual([m["status"] for m in archive.members], ["partial", "skipped"])
            view = archive.read("DEMO1")
            self.assertTrue(any("缺少執行日" in issue for issue in view["issues"]))
            first, last = view["dates"]
            self.assertEqual(first["reports"], [])
            self.assertFalse(last["reports"][0]["complete"])
            skipped = archive.read("DEMO2")
            self.assertEqual(skipped["dates"], [])
            self.assertIn("略過", skipped["issues"][0])

    def test_correctly_hashed_but_misbound_content_is_rejected(self):
        for mutate in (
            lambda p: p["visits"][0]["visit"].update(lookup_mrn="DEMO2"),
            lambda p: p["visits"][0]["visit"].update(section_name="內科"),
            lambda p: p["orders"][0].update(source_mrn="DEMO2"),
            lambda p: p["orders"][0].update(visit_date=EXECUTED),
            lambda p: p["orders"][0]["reports"][0]["fields"].update(病歷號="DEMO2"),
            lambda p: p["orders"][0]["attachments"][0].update(path=p["files"][0]["path"].replace("/01/", "/02/")),
            lambda p: p["orders"][0]["attachments"][0].update(media_type="application/pdf"),
            lambda p: p.update(status="skipped"),
        ):
            self.first = patient(self.root, 1)
            mutate(self.first)
            path = self.export()
            with self.subTest(mutation=mutate), self.assertRaises(ValueError):
                GlaucomaArchive(path)

    def test_bad_zip_schema_size_unlisted_entries_and_damaged_files_are_rejected(self):
        path = self.export()
        with patch("vghks_bot.glaucoma_archive.MAX_BUNDLE", 20), self.assertRaises(ValueError):
            GlaucomaArchive(path)
        with ZipFile(path) as source:
            files = {name: source.read(name) for name in source.namelist()}
        manifest = json.loads(files["manifest.json"])
        damaged = self.root / "corrupt.zip"
        for change in ({"manifest.json": encoded({**manifest, "format": "retina-offline-v1"})},
                       {"../extra": b"other"}, {self.first["files"][0]["path"]: JPG[:-1] + b"!"}):
            with ZipFile(damaged, "w") as dest:
                for name, data in {**files, **change}.items():
                    dest.writestr(name, data)
            with self.assertRaises(ValueError):
                GlaucomaArchive(damaged)
        damaged.write_bytes(b"not a zip")
        with self.assertRaises(ValueError):
            GlaucomaArchive(damaged)

    def test_never_serve_plain_text_as_jpeg_even_when_checksum_matches(self):
        raw = b"<html>not an image</html>"
        sha = hashlib.sha256(raw).hexdigest()
        path = asset_path(1, sha, "image/jpeg")
        (self.root / path).write_bytes(raw)
        for info in (self.first["files"][0], self.first["orders"][0]["attachments"][0]):
            info.update(sha256=sha, path=path, size=len(raw))
        with closing(GlaucomaArchive(self.export())) as archive:
            report = archive.read("DEMO1")["dates"][1]["reports"][0]
            with self.assertRaises(ValueError):
                archive.asset("DEMO1", report["id"], sha)
