"""Read only the eye ZIP protocol into a fresh, disconnected local dataset."""
from __future__ import annotations

import hashlib
import json
import re
import stat
import uuid
import zlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from vghks_sdk.core.errors import SDKError
from vghks_sdk.identifiers import normalize_mrn

from .analysis_fetch import clean
from .analysis_store import digest
from .bot import BotApplication
from .bot_store import Registry
from .database_format import manifest
from .downloads import EXTENSIONS
from .eye_archive import (
    LEGACY_SCHEMA,
    MAX_ARCHIVE,
    MAX_ASSET,
    MAX_FILES,
    MAX_JSON,
    SCHEMA,
    V2_SCHEMA,
    V3_SCHEMA,
)
from .eye_patient import LEGACY_OPTIONS, OPTIONS, V2_OPTIONS, V3_OPTIONS, options
from .eye_restore import restore_patient
from .review import record_case
from .review_history import ARCHIVE_MIMES
from .settings import timestamp, today
from .tags import classification

INVALID = "眼科 ZIP 格式、資料歸屬或檔案校驗不符。請重新取得完整的原始 ZIP。"
SCHEMA_OPTIONS = {LEGACY_SCHEMA: LEGACY_OPTIONS, V2_SCHEMA: V2_OPTIONS, V3_SCHEMA: V3_OPTIONS.keys(),
                  SCHEMA: OPTIONS.keys()}


def _require(condition):
    if not condition:
        raise ValueError(INVALID)


def _object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _json(data):
    result = json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                        parse_constant=lambda _: _require(False))
    _require(isinstance(result, dict) and result.get("schema") in SCHEMA_OPTIONS)
    return result


class EyePackage:
    def __init__(self, source):
        self.source = source
        files = source.infolist()
        self.remaining = {f.filename for f in files}
        _require(len(self.remaining) == len(files) <= MAX_FILES)
        _require(sum(f.file_size for f in files) <= MAX_ARCHIVE * 2)
        for f in files:
            _require(f.compress_type in (ZIP_DEFLATED, ZIP_STORED) and not f.flag_bits & 1
                     and f.orig_filename == f.filename and not stat.S_ISLNK(f.external_attr >> 16))
        self.read("README.txt", 1024**2)
        self.index = _json(self.read("manifest.json", MAX_JSON))
        rows = self.index["patients"]
        _require(isinstance(rows, list) and 0 < len(rows) <= 20_000
                 and self.index["patient_count"] == len(rows))
        scope = self.index["options"]
        legacy = self.index["schema"] == LEGACY_SCHEMA
        fields = SCHEMA_OPTIONS[self.index["schema"]]
        _require(isinstance(scope, dict) and set(scope) == fields | {"contacts"} and type(scope["contacts"]) is bool)
        self.scope = {**options(scope, legacy=legacy), "contacts": scope["contacts"]}
        _require(not self.scope["contacts"] or self.scope["profile"])
        self.owners = {}
        for row in rows:
            mrn = row["mrn"]
            _require(isinstance(mrn, str) and mrn and normalize_mrn(mrn) == mrn and mrn not in self.owners)
            self.owners[mrn] = mrn
        self.budget = MAX_ARCHIVE * 2

    def read(self, name, limit, ref=None):
        info = self.source.getinfo(name)
        _require(0 < info.file_size <= limit)
        if ref is not None:
            _require(name == ref["path"] and type(ref["size"]) is int and info.file_size == ref["size"])
        raw = self.source.read(info)
        _require(len(raw) == info.file_size)
        if ref is not None:
            _require(hashlib.sha256(raw).hexdigest() == ref["sha256"])
        self.remaining.discard(name)
        return raw

    def asset(self, ref):
        sha, mime = ref["sha256"], ref["mime"]
        _require(mime in ARCHIVE_MIMES and re.fullmatch("[a-f0-9]{64}", sha))
        path = f"{self.folder}/files/{sha}{EXTENSIONS[mime]}"
        self.budget -= ref["size"]
        _require(self.budget >= 0)
        return self.read(path, MAX_ASSET, ref)

    def restore(self, work, number, row):
        self.folder = f"patients/{number:04}"
        patient = _json(self.read(self.folder + "/patient.json", MAX_JSON, row))
        mrn = row["mrn"]
        _require(patient["schema"] == self.index["schema"])
        _require(all(patient[key] == row[key] for key in ("mrn", "status", "counts", "issues")))
        _require(isinstance(patient.get("scans", []), list))
        _require(all(isinstance(patient[k], list) for k in ("visits", "orders", "surgeries", "issues")))
        if row["status"] in ("error", "forbidden"):
            return None
        _require(row["status"] in ("ready", "partial"))
        checked_admissions = self.scope["inpatient_visits"] and patient.get("visits_checked_at")
        if not checked_admissions and not any(patient.get(field) for field in (
                "profile", "visits", "numeric_history", "orders", "surgeries", "scans", "scans_checked_at", "approvals")):
            # Pausing before the first request leaves an explicit manifest
            # entry. Do not turn an unqueried MRN into an empty medical chart.
            return None
        sources = [v["mrn"] for v in patient["visits"]]
        for order in patient["orders"]:
            sources.append(order["mrn"])
            if order.get("case"):
                sources.append(order["case"]["mrn"])
        for source in sources:
            _require(isinstance(source, str) and source and normalize_mrn(source) == source
                     and self.owners.setdefault(source, mrn) == mrn)
        before = len(self.remaining)
        ids = restore_patient(work, patient, self.asset, options=self.scope)
        _require(before - len(self.remaining) == row["files"])
        return ids


def _review_item(work, task_id, row, record_ids):
    """Use the normal record classification and paged review projections, including same-day visits."""
    mrn = row["mrn"]
    profile = work.review.db.get("profile", mrn, required=False) or {}
    member = {k: profile.get(k, "") for k in ("name", "age", "sex", "birthday", "birthday_raw")}
    member.update(mrn=mrn, source_records=record_ids, registrations=[], origins=["manual"])
    records = []
    for key in record_ids:
        record = work.store.library.get_record(key, include_versions=False)
        _require(record["mrn"] == mrn)
        record.update(case=clean(record_case(record, mrn)), cached=True,
                      version=digest([record["soap"], record.get("soap_structure")]),
                      **classification(record, work.settings))
        records.append(record)
    records.sort(key=lambda record: record["date"], reverse=True)
    partial = row["status"] == "partial"
    message = "原始 ZIP 有缺漏，僅顯示已取得的資料。" if partial else ""
    if not records:
        message += "未收錄非空白 SOAP。"
    work.review.db.item(task_id, mrn, {
        **member, "records": records, "attempts": [], "message": message, "checked_at": timestamp(),
        "status": "partial" if partial else "ready" if records else "missing"})
    return member


def _populate(work, package):
    review = work.review
    task_id = uuid.uuid4().hex
    members = []
    summary = {"patients": 0, "partial": 0, "skipped": 0, "records": 0}
    for number, row in enumerate(package.index["patients"], 1):
        with work.store.library.batch():
            ids = package.restore(work, number, row)
            if ids is None:
                summary["skipped"] += 1
                continue
            members.append(_review_item(work, task_id, row, ids))
            summary["partial"] += int(row["status"] == "partial")
            summary["records"] += len(ids)
    _require(not package.remaining)
    if not members:
        return summary
    summary["patients"] = len(members)
    now = timestamp()
    group = review.db.save("set", {"name": "眼科離線測試", "members": members, "created_at": now,
                                   "account_id": work.account_id})
    task = {"id": task_id, "kind": "review", "account_id": work.account_id, "set_id": group["id"],
            "members": members, "name": group["name"], "mode": "latest", "cutoff": today().isoformat(),
            "department_keyword": "眼科", "force": False, "refresh": False,
            "categories": work.settings.public()["categories"], "created_at": now, "finished_at": now,
            "status": "completed", "message": "已載入 ZIP 內的歷次眼科門診", "error": ""}
    review.db.save("task", {**task, "progress": review.task_progress(task)})
    cohort = review.cohort({"set_id": group["id"]})
    review.db.save("draft", {"id": "tools", "modules": {
        module: {"set_id": group["id"], "cohort_id": cohort["id"]}
        for module in ("review", "retina", "glaucoma", "cataract", "surgery")}})
    return summary


def build_offline_database(zip_path, directory, settings):
    """The manager owns this fresh staging directory and only publishes it on success."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    _require(not any(directory.iterdir()) and 0 < Path(zip_path).stat().st_size <= MAX_ARCHIVE)
    manifest(directory, create=True, name="眼科離線測試 · " + timestamp()[:19].replace("T", " "))
    registry = Registry(directory / "accounts.sqlite3")
    registry.preference("eye_offline", True)
    key = registry.save("eye-offline", "眼科離線測試", "高榮", "", False)["id"]
    app = BotApplication(settings, directory)
    try:
        app.offline(key)
        with ZipFile(zip_path) as source:
            summary = _populate(app.workspace(key), EyePackage(source))
    except (BadZipFile, SDKError, ValueError, KeyError, IndexError, AttributeError, TypeError, OverflowError,
            EOFError, RecursionError, NotImplementedError, zlib.error) as exc:
        raise ValueError(INVALID) from exc
    finally:
        app.close()
    if not summary["patients"]:
        raise ValueError("整批皆未取得可匯入的病歷，請確認打包結果。")
    registry.preference("eye_offline", summary)
    return summary
