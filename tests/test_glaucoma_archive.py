"""Portable glaucoma ZIPs are read in place. Only synthetic cases and attachments."""
import hashlib
import json
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from vghks_bot.glaucoma_archive import GlaucomaArchive
from vghks_bot.retina_download.archive import GLAUCOMA_SCHEMA, verify_zip

VISIT, EXECUTED = "2025-02-10", "2025-02-13"
VF = "Visual field octopus (Hunphrey)"
JPG = b"\xff\xd8\xffsynthetic-field\xff\xd9"
PDF = b"%PDF-1.4\n% synthetic only\n%%EOF\n"


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode()


def legacy_zip(path, patients, *, demo=True, attachments=(JPG, PDF)):
    """Pin the original v1 layout independently of the current IVI writer."""
    payloads = {hashlib.sha256(data).hexdigest(): data for data in attachments}
    summaries, files = [], {}
    with ZipFile(path, "w") as archive:
        for slot, row in enumerate(patients, 1):
            name = f"patients/{slot:02}/patient.json"
            payload = encoded(row)
            archive.writestr(name, payload, compress_type=ZIP_DEFLATED)
            files[name] = {"size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
            summary = {k: row[k] for k in ("mrn", "status", "counts", "date_range", "issues")}
            summaries.append({"path": name, **summary})
            for info in row["files"]:
                archive.writestr(info["path"], payloads[info["sha256"]])
                files[info["path"]] = {"size": info["size"], "sha256": info["sha256"]}
        manifest = {"format": "glaucoma-offline-v1", "demo": demo,
                    "patients": summaries, "files": files, "selected": [VF, "Microsonography"]}
        archive.writestr("manifest.json", encoded(manifest), compress_type=ZIP_DEFLATED)
    return path


def patient(slot):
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
    for label, data, mime, ext in ((VF, JPG, "image/jpeg", "jpg"), ("Microsonography", PDF, "application/pdf", "pdf")):
        sha = hashlib.sha256(data).hexdigest()
        path = f"patients/{slot:02}/files/{sha}.{ext}"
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
        self.first = patient(1)

    def export(self, *others):
        return legacy_zip(self.root / "legacy.zip", [self.first, *others])

    def roster(self, mrns, *, demo=False):
        skipped = [{"mrn": n, "status": "skipped", "issues": [], "counts": {}, "files": [],
                    "date_range": []} for n in mrns]
        return legacy_zip(self.root / "roster.zip", skipped, demo=demo)

    def test_legacy_roster_keeps_leading_zeroes_and_cannot_open_as_ivi(self):
        for count in (1, 4, 20):
            mrns = [f"{n:04}" for n in range(1, count + 1)]
            path = self.roster(mrns)
            with self.subTest(count=count), closing(GlaucomaArchive(path)) as archive:
                self.assertFalse(archive.demo)
                self.assertEqual([person["mrn"] for person in archive.members], mrns)
                self.assertEqual(len(verify_zip(path, schema=GLAUCOMA_SCHEMA)["patients"]), count)
                with self.assertRaises(BadZipFile):
                    verify_zip(path)

    def test_invalid_legacy_rosters_and_mixed_demo_are_rejected(self):
        for demo, cases in (
            (False, ([], ["A"], ["１２３"], ["0"], ["1", "01"], ["1234567890123"],
                     [str(n) for n in range(1, 22)], ["DEMO1", "DEMO2"])),
            (True, (["DEMO3"], ["DEMO1", "1"], ["DEMO1", "DEMO1"])),
            (1, (["1"],)),
        ):
            for mrns in cases:
                with self.subTest(demo=demo, mrns=mrns):
                    path = self.roster(mrns, demo=demo)
                    with self.assertRaises(BadZipFile):
                        verify_zip(path, schema=GLAUCOMA_SCHEMA)
                    with self.assertRaises(ValueError):
                        GlaucomaArchive(path)

    def test_verify_command_only_prints_count_or_fixed_error(self):
        def run(*args):
            return subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "vghks_bot.glaucoma_archive", *args],
                cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8", timeout=30)

        path = self.export(patient(2))
        before = path.read_bytes()
        result = run("--verify", path)
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr),
                         (0, "青光眼資料包驗證通過，共 2 人。", ""))
        self.assertEqual(path.read_bytes(), before)

        # Correct ZIP hashes alone must not authorize a cross-patient reference.
        self.first["orders"][0]["source_mrn"] = "DEMO2"
        for invalid in (self.export(), self.root / "private-path.zip"):
            result = run("--verify", invalid)
            self.assertEqual((result.returncode, result.stdout, result.stderr.strip()),
                             (1, "", "青光眼資料包驗證失敗。"))
        result = run("--private-argument", path)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("private-argument", result.stderr)
        self.assertNotIn(str(path), result.stderr)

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
        original = path.read_bytes()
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
        self.assertEqual(path.read_bytes(), original)
        with self.assertRaises(ValueError):
            archive.read("DEMO1")
        with self.assertRaises(ValueError):
            archive.asset("DEMO1", report["id"], image["digest"])

    def test_optional_patient_fields_stay_in_the_header_and_do_not_carry_over(self):
        self.first.update(name="合成病人", birthday="1962-03-01", sex="女", age=63, phone="private")
        with closing(GlaucomaArchive(self.export(patient(2)))) as archive:
            first, second = archive.members
            self.assertEqual((first["name"], first["birthday"], first["sex"], first["age"]),
                             ("合成病人", "1962-03-01", "女", 63))
            self.assertNotIn("phone", first)
            for field in ("age", "birthday", "sex"):
                self.assertNotIn(field, second)
                self.assertNotIn(field, archive.read("DEMO1"))

    def test_pachometry_keeps_distinct_images_and_color_can_be_text_only(self):
        vf, oct_report = self.first["orders"]
        self.first["orders"].extend([
            {**vf, "id": "pachometry", "name": "Pachometry",
             "attachments": [*vf["attachments"], *oct_report["attachments"], *vf["attachments"]]},
            {**vf, "id": "color", "name": "Fundus Color Photo Picture, eac", "attachments": []},
        ])
        with closing(GlaucomaArchive(self.export())) as archive:
            reports = {r["kind"]: r for r in archive.read("DEMO1")["dates"][-1]["reports"]}
            self.assertEqual(set(reports), {"vf", "oct", "pachometry", "color"})
            pachometry = reports["pachometry"]
            self.assertTrue(pachometry["complete"])
            self.assertEqual([archive.asset("DEMO1", pachometry["id"], image["digest"])
                              for image in pachometry["images"]], [(JPG, "image/jpeg"), (PDF, "application/pdf")])
            self.assertEqual(reports["color"]["images"], [])
            self.assertIn("合成資料", reports["color"]["text"])

    def test_bound_to_member_report_visit_and_version_even_with_identical_bytes(self):
        with closing(GlaucomaArchive(self.export(patient(2)))) as archive:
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
        mixed = patient(2)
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
            self.first = patient(1)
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
            lambda p: p["numeric_history"].update(mrn="DEMO2"),
            lambda p: p["visits"].append(p["visits"][0]),
            lambda p: p["visits"][0]["visit"].update(lookup_mrn="DEMO2"),
            lambda p: p["visits"][0]["visit"].update(section_name="內科"),
            lambda p: p["orders"][0].update(source_mrn="DEMO2"),
            lambda p: p["orders"][0].update(visit_date=EXECUTED),
            lambda p: p["orders"][0]["reports"][0]["fields"].update(病歷號="DEMO2"),
            lambda p: p["orders"][0]["reports"][0]["fields"].update(就診號="unknown"),
            lambda p: p["orders"][0]["attachments"][0].update(path=p["files"][0]["path"].replace("/01/", "/02/")),
            lambda p: p["orders"][0]["attachments"][0].update(media_type="application/pdf"),
            lambda p: p.update(status="skipped"),
        ):
            self.first = patient(1)
            mutate(self.first)
            path = self.export()
            with self.subTest(mutation=mutate), self.assertRaises(ValueError):
                GlaucomaArchive(path)

    def test_bad_zip_schema_size_unlisted_entries_and_damaged_files_are_rejected(self):
        path = self.export()
        for limit in ("MAX_BUNDLE", "MAX_FILE", "MAX_BINARY_ASSET_BYTES"):
            with self.subTest(limit=limit), patch("vghks_bot.glaucoma_archive." + limit, 1), self.assertRaises(ValueError):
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
        path = f"patients/01/files/{sha}.jpg"
        for info in (self.first["files"][0], self.first["orders"][0]["attachments"][0]):
            info.update(sha256=sha, path=path, size=len(raw))
        bundle = legacy_zip(self.root / "non-image.zip", [self.first], attachments=(raw, PDF))
        with closing(GlaucomaArchive(bundle)) as archive:
            report = archive.read("DEMO1")["dates"][1]["reports"][0]
            with self.assertRaises(ValueError):
                archive.asset("DEMO1", report["id"], sha)
