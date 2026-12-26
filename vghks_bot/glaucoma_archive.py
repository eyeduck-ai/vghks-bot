"""Read a verified glaucoma download in place without creating a database or extracting files."""
from __future__ import annotations

import json
import re
import sys
from contextlib import ExitStack, closing
from pathlib import Path
from threading import RLock
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZlibError

from vghks_sdk import SDKError, VisitCase
from vghks_sdk.order_status import classify_order_execution
from vghks_sdk.parsing.assets import MAX_BINARY_ASSET_BYTES, parse_binary_asset

from .analysis_fetch import model
from .analysis_numeric import extract_tables, glaucoma_exam, iso_day
from .glaucoma import (
    _day,
    other_exam_warnings_only,
    project_iridotomy,
    project_measurements,
    project_surgeries,
)
from .glaucoma_drugs import medications
from .ophthalmic_orders import is_eye_visit
from .retina_download.archive import GLAUCOMA_SCHEMA, digest, encoded, filtered, verify_zip
from .retina_library import MAX_BUNDLE, MAX_FILE
from .review import case_key
from .settings import today
from .soap_data import display_chronic_prescriptions, scope_status

_INVALID = (OSError, BadZipFile, ZlibError, ValueError, TypeError, KeyError, AttributeError,
            IndexError, RuntimeError, OverflowError, SDKError)
_STATUS = {"skipped": "skipped", "partial": "partial", "collected": "completed"}
_LEGACY_REVIEW_ISSUES = {"review", "review_index", "review_detail", "review_orders"}
_LINK = re.compile(r"(?i)(?:https?://|javascript:|\\\\)\S+")


def _limits(archive):
    entries = archive.infolist()
    # The downloader deflates JSON only. Bound both the full stream and the
    # metadata we keep in memory, before verify_zip opens the manifest.
    if (len(entries) > 100_000 or sum(i.file_size for i in entries) > MAX_BUNDLE
            or sum(i.file_size for i in entries if i.filename.endswith(".json")) > MAX_FILE
            or any(i.flag_bits & 1 or i.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                   or i.orig_filename != i.filename or not i.filename.endswith(".json")
                   and i.file_size > MAX_BINARY_ASSET_BYTES for i in entries)):
        raise ValueError("資料包過大、已加密或格式異常。")


def _numeric(patient, unrelated):
    def complete(payload, source):
        warnings = payload.get("issues")
        if warnings == ["NUMERIC_PARSE_PARTIAL"] and other_exam_warnings_only(payload):
            unrelated.add(source)
            return True
        return not warnings

    history = patient.get("numeric_history")
    if history:
        if history.get("mrn", patient["mrn"]) != patient["mrn"]:
            raise ValueError("歷年數值與病人不符。")
        yield extract_tables(history, "numeric-history"), complete(history, ("history", "", ""))
    for row in patient["visits"]:
        numeric = row.get("numeric")
        if numeric:
            # Case tables without date columns still have a verified visit date.
            visit = row["visit"]
            source = ("numeric", visit.get("visit_date"), visit["case_no"])
            yield extract_tables({**numeric, "case": visit}, "numeric-case"), complete(numeric, source)


def _download_issues(patient, unrelated, issues):
    """Ignore a recoverable warning only for the source that actually supplied it."""
    gaps = patient.get("issues") or []
    generic = "下載資料有缺漏，請核對原始病歷。"
    if patient["status"] == "partial" and not gaps:
        issues.add(generic)
    for gap in gaps:
        kind = gap.get("kind")
        if kind in _LEGACY_REVIEW_ISSUES:
            continue
        key = (kind, gap.get("date", ""), gap.get("case_no", ""))
        if gap.get("code") == "NUMERIC_PARSE_PARTIAL" and key in unrelated:
            continue
        if kind == "missing_attachment":
            issues.add("部分檢查未提供可下載的影像或 PDF。")
        elif kind == "surgery_index":
            issues.add("手術清單未取得或不完整。")
        elif kind in {"numeric", "history"}:
            issues.add("部分數值來源不完整。")
        else:
            issues.add(generic)


def _visits(patient, revision, days, issues, notes, drugs):
    mrn = patient["mrn"]
    verified = set()
    for row in patient["visits"]:
        raw = row["visit"]
        case = model(VisitCase, raw)
        if (case.patient_mrn != mrn or case.case_type != "O" or not is_eye_visit(raw)
                or case.identity in verified):
            raise ValueError("門診身分不符。")
        verified.add(case.identity)
        day = case.identity[3]
        if not day:
            issues.add("部分門診缺少就診日，無法標示處方。")
            continue
        soap = row.get("soap")
        if not soap or soap.get("status") != "available" or day > today().isoformat():
            continue
        key = case_key(case)
        note = {"id": key, "mrn": mrn, "date": day, "section": case.section_name,
                "case_no": case.case_no, "soap": soap.get("soap", ""),
                "soap_structure": soap.get("soap_structure")}
        display_chronic_prescriptions(note)
        notes[mrn, key, revision] = encoded(note)
        _day(days, day)["visits"].append({
            "id": key, "case_no": case.case_no, "section": case.section_name,
            "status": scope_status(note, "medications"), "updated_at": revision,
        })
        drugs.extend({**m, "date": day, "visit_id": key} for m in medications(note, day))
    return verified


def _report_text(row):
    texts = []
    for report in row.get("reports", []):
        texts.append(report.get("text") or "")
        for label, value in (report.get("fields") or {}).items():
            if not value:
                continue
            key = label.strip(" \t:：").casefold()
            if key in {"mrn", "patient_mrn", "hhisnum", "病歷號", "病歷號碼"}:
                if str(value).strip() not in {row["mrn"], row["source_mrn"]}:
                    raise ValueError("報告與病人不符。")
            if key in {"caseno", "case_no", "就診號"} and str(value).strip() != row["case_no"]:
                raise ValueError("報告與就診不符。")
            texts.append(f"{label}　{value}")
    return _LINK.sub("[已排除來源連結]", "\n".join(dict.fromkeys(filter(None, texts))))


def _reports(patient, verified, days, issues, assets):
    mrn = patient["mrn"]
    files = {f["path"]: f for f in patient["files"]}
    seen = set()
    for row in patient["orders"]:
        visit = (row["source_mrn"], row["case_type"], row["case_no"],
                 row.get("visit_date") or "", row["section_code"])
        if row["mrn"] != mrn or visit not in verified or not row["id"] or row["id"] in seen:
            raise ValueError("無法核對醫囑來源。")
        seen.add(row["id"])
        kind = glaucoma_exam(row["name"])
        if not kind:
            project_iridotomy(row, days, issues)
            continue
        if (row.get("selection") != "selected" or row.get("report_status") == "not_executed"
                or classify_order_execution(row.get("status", "")) == "NOT_EXECUTED"):
            continue
        day = iso_day(row.get("execution_date"))
        if not day:
            issues.add("部分檢查缺少執行日，未列入時間軸。")
            continue
        if day > today().isoformat():
            continue
        key = digest([mrn, visit, row["id"]])
        images = []
        complete = row["report_status"] == "ready" and not row.get("issues")
        for item in row["attachments"]:
            if item["status"] != "ready":
                complete = False
                continue
            path, sha, mime = item["path"], item["sha256"], item["media_type"]
            if (path not in files or mime not in {"image/jpeg", "application/pdf"}
                    or any(item[k] != files[path][k] for k in ("sha256", "size", "media_type"))):
                raise ValueError("報告附件與病人檔案清單不符。")
            if (mrn, key, sha) not in assets:
                assets[mrn, key, sha] = path, mime
                images.append({"digest": sha, "mime": mime})
        _day(days, day)["reports"].append({
            "date": day, "id": key, "name": row["name"], "kind": kind.lower(),
            "time": str(row["execution_date"])[10:].lstrip(" T"), "images": images,
            "text": _report_text(row), "complete": complete,
        })


class GlaucomaArchive:
    """One read-only package. No request may choose an archive entry by path."""

    def __init__(self, path):
        self._lock = RLock()
        self._courses, self._notes, self._assets = {}, {}, {}
        self.members = []
        try:
            with ExitStack() as stack:
                # Validate and serve through the same handle, even if the path is replaced.
                stream = stack.enter_context(Path(path).open("rb"))
                self._archive = stack.enter_context(ZipFile(stream))
                _limits(self._archive)
                manifest = verify_zip(stream, schema=GLAUCOMA_SCHEMA)
                self.demo = manifest["demo"]
                for slot, summary in enumerate(manifest["patients"], 1):
                    name = summary["path"]
                    patient = json.loads(self._archive.read(name))
                    # Older glaucoma packages also contained IVI preauthorization records.
                    patient.pop("reviews", None)
                    patient = filtered(patient, export=True)
                    self._add(patient, slot, manifest["files"][name]["sha256"])
                self._stack = stack.pop_all()
        except _INVALID as exc:
            raise ValueError("無法開啟青光眼資料包，請核對 ZIP 格式、大小、校驗碼及病人歸屬。") from exc

    def _add(self, patient, slot, revision):
        mrn = patient["mrn"]
        days, drugs, issues = {}, [], set()
        status = _STATUS[patient["status"]]
        if status == "skipped":
            if any(patient.get(k) for k in ("files", "orders", "visits", "numeric_history")):
                raise ValueError("已略過的病人不應含病歷。")
            issues.add("下載時已略過這位病人，沒有可供檢閱的資料。")
        else:
            unrelated = set()
            verified = _visits(patient, revision, days, issues, self._notes, drugs)
            project_measurements(_numeric(patient, unrelated), days, issues)
            _download_issues(patient, unrelated, issues)
            _reports(patient, verified, days, issues, self._assets)
            project_surgeries(patient.get("surgery"), mrn, days, issues)
            status = "partial" if issues else "completed"
        demographics = {key: patient[key] for key in ("birthday", "age", "sex")
                        if type(patient.get(key)) in (str, int)}
        self.members.append({"mrn": mrn, "name": patient.get("name") or f"個案 {slot:02}", **demographics,
                             "status": status, "data_revision": revision})
        drugs.sort(key=lambda row: (row["start"], row["drug"], row["eye"]))
        self._courses[mrn] = encoded({"mrn": mrn, "dates": [days[d] for d in sorted(days)],
                                      "medications": drugs, "issues": sorted(issues)})

    def close(self):
        with self._lock:
            self._stack.close()
            self._courses.clear()
            self._notes.clear()
            self._assets.clear()
            self.members.clear()

    def read(self, mrn):
        with self._lock:
            if not isinstance(mrn, str) or mrn not in self._courses:
                raise ValueError("病人不在此資料包中。")
            return json.loads(self._courses[mrn])

    def soap(self, mrn, visit_id, updated_at):
        with self._lock:
            key = mrn, visit_id, updated_at
            if not all(isinstance(k, str) for k in key) or key not in self._notes:
                raise ValueError("病歷或版本不符，請重新開啟。")
            return json.loads(self._notes[key])

    def asset(self, mrn, report_id, digest):
        with self._lock:
            key = mrn, report_id, digest
            if not all(isinstance(k, str) for k in key) or key not in self._assets:
                raise ValueError("找不到此病人的報告附件。")
            path, mime = self._assets[key]
            try:
                data = parse_binary_asset(self._archive.read(path), media_type=mime)
                if data.sha256 != digest:
                    raise ValueError("內容不符。")
                return data.content, mime
            except _INVALID as exc:
                raise ValueError("附件校驗失敗。") from exc


def main():
    """Validate an existing v1 archive locally without exposing its contents."""
    args = sys.argv[1:]
    if len(args) != 2 or args[0] != "--verify":
        # Do not echo unknown arguments, which may contain patient identifiers.
        print("用法為 python -m vghks_bot.glaucoma_archive --verify <ZIP>", file=sys.stderr)
        return 2
    try:
        with closing(GlaucomaArchive(args[1])) as archive:
            count = len(archive.members)
    except Exception:
        print("青光眼資料包驗證失敗。", file=sys.stderr)
        return 1
    print(f"青光眼資料包驗證通過，共 {count} 人。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
