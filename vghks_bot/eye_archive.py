"""Create a portable, local-only eye data ZIP. Never serialize a workspace or SDK session."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from vghks_sdk import __version__ as sdk_version
from vghks_sdk.models import NumericHistoryFilter, OrderHistoryFilter, SurgeryHistoryFilter

from . import __version__
from .downloads import EXTENSIONS
from .eye_patient import (
    ASSET_GROUPS,
    EXTENDED_ORDERS,
    INPATIENT_SCANS,
    OPTIONS,
    PatientData,
    has_orders,
    linked_file,
    options,
)
from .retina_download.archive import filtered
from .settings import timestamp, today

LEGACY_SCHEMA = "vghks-eye-export-v1"
V2_SCHEMA = "vghks-eye-export-v2"
V3_SCHEMA = "vghks-eye-export-v3"
SCHEMA = "vghks-eye-export-v4"
MAX_ARCHIVE = 8 * 1024**3
MAX_JSON = 64 * 1024**2
MAX_ASSET = 256 * 1024**2
MAX_FILES = 200_000
TOO_LARGE = "本批超過離線匯入容量，請縮小批次或取消不需要的附件後重新打包。"
INSTRUCTIONS = """眼科資料打包

本檔未加密，含病歷號、姓名、病歷原文和可能印有個資的附件。僅限授權環境保管與測試。
請在測試機使用 6.53.0 或以上版本，開啟「資料庫管理」並選擇「匯入眼科 ZIP」，載入整批資料至獨立離線資料庫。
請先讀取 manifest.json，依 patients 陣列的 path 開啟各人 UTF-8 JSON。
每個病人資料夾以序號命名。附件 path 從 ZIP 根目錄起算，同一病人的相同檔案只保存一份。
可用 sha256 與 size 核對檔案。病歷號為字串，請保留前導零。

manifest.json 的 options 記錄此次選取的分類。未選項目不代表院方沒有資料。
profile 為已核對的基本資料。visits 收錄所選就診識別。門診（O）可含眼科 SOAP 和各科單次數值原表。
non_eye_numeric 為其他科門診單次數值。inpatient_visits 為住院（A）就診清單，不含住院全文。
numeric_history 為院方提供的全科歷年數值原表，可能與單次表重疊。
orders 沿用病歷檢閱的分類，依檢查名稱區分眼科及其他醫囑（non_eye），不限開立科別。
history_only 表示歷年眼科醫囑找不到對應就診。無就診號與序號的直接附件以 direct_digest 區分同日同名項目。
每筆醫囑的 order_type 對應一個檢查類別。oct 為 OCT，visual_field 為視野，fundus 為眼底攝影，
fag 為螢光眼底血管攝影，cornea 為角膜檢查，other 為其他眼科檢查（含 DBR、視功能等）。
order_<類別>_text 收錄醫囑與文字報告，order_<類別>_files 收錄影像與 PDF。只選附件仍保留對應醫囑識別。
scans 依 scan_type 收錄眼科掃描病歷（scans）、住院病歷（inpatient_scans）、出院摘要（discharge_scans）、
病程紀錄（progress_scans）。住院相關文件僅限已上傳且分類可辨識的 PDF，不代表完整電子病歷。
approvals 是 IVI 可用的事審資料。
surgeries 預設依手術名稱和標題辨識眼科相關手術。options.all_surgeries 為 true 時收錄全科手術。
類別 other 表示未辨識為眼科。附件依本次選項收錄。
coverage 記錄 SDK 查詢天數。所選門診另查單次數值，更早的門診另查醫囑。
早期住院、急診和院方未提供的內容可能不在索引內。

ready 代表所選範圍已完成查詢，empty 代表來源回傳空白，no_links 代表沒有報告連結。
partial、error 或 forbidden 代表有缺漏。issues 列出資料類別、原因與可用的項次（從 1 開始）。
查詢失敗或未取得檔案時，不能據此判定病人沒有該項紀錄。
"""
_LINK = re.compile(r"(?i)(?:https?://|file://|javascript:|\\\\|[a-z]:[\\/])\S+")
_SECRET = re.compile(r"(?i)(?:^|[?&;\s])(?:hid|ssid|keyone|keytwo|keythree|jsessionid|"
                     r"(?:access_?|refresh_?|csrf_?)?token|password|cookie|authorization)\s*[:=]")
_PRIVATE = {"account", "accountid", "csrf", "session", "sessionid", "secret", "requestheaders",
            "headersraw", "localpath", "path", "filepath", "rawhtml", "debug", "password", "credentials",
            "token", "authorization", "cookie", "cookies", "username", "userid", "url", "href", "link"}


def clinical(value):
    """Free-text labels may themselves contain technical fields or navigation URLs."""
    if isinstance(value, dict):
        return {k: clinical(v) for k, v in value.items()
                if re.sub(r"[\s_\-:：]", "", k).casefold() not in _PRIVATE
                and not _LINK.search(k) and not _SECRET.search(k)}
    if isinstance(value, (list, tuple)):
        return [clinical(item) for item in value]
    if isinstance(value, str):
        if _SECRET.search(value):
            value = "\n".join("[已排除連線參數]" if _SECRET.search(line) else line
                              for line in value.split("\n"))
        return _LINK.sub("[已排除來源連結]", value)
    return value


def encode(value):
    raw = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    if len(raw) > MAX_JSON:
        raise ValueError(TOO_LARGE)
    return raw


class PatientFiles:
    def __init__(self, output, folder, store, mrn):
        self.output, self.folder, self.store, self.mrn = output, folder, store, mrn
        self.files = {}

    def add(self, asset, *, key=None):
        """Require a patient-owned, current descriptor and hash the actual bytes."""
        sha, size, mime = (asset.get(k) for k in ("digest", "size", "mime"))
        path = linked_file(self.store, self.mrn, asset, key=key)
        if not path:
            return None
        if sha in self.files:
            return self.files[sha]
        try:
            if path.stat().st_size != size:
                return None
            if self.output is None:
                # A local preview reads descriptors only. Hash actual bytes at export.
                return {"size": size}
            handle = path.open("rb")
        except OSError:
            return None
        with handle:
            if path.is_symlink() or hashlib.file_digest(handle, "sha256").hexdigest() != sha:
                return None
            handle.seek(0)
            name = self.folder + "/files/" + sha + EXTENSIONS[mime]
            copied = hashlib.sha256()
            with self.output.open(name, "w", force_zip64=True) as destination:
                while chunk := handle.read(256 * 1024):
                    copied.update(chunk)
                    destination.write(chunk)
            if copied.hexdigest() != sha:
                raise ValueError("附件在打包時已變更，請重新下載。")
        self.files[sha] = {"path": name, "sha256": sha, "size": size, "mime": mime}
        return self.files[sha]


def _selection(service, values):
    _, members, task = service.context(values)
    if not values.get("task_id"):
        service._check_roster(values, members)
    if task:
        # A later handoff can append patients. The old batch never covers them.
        members = {m["mrn"]: members[m["mrn"]] for m in task["members"]}
    selected = values.get("mrns", list(members))
    if (not isinstance(selected, list) or not 1 <= len(selected) <= len(members)
            or any(not isinstance(k, str) or k not in members for k in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError("請選取目前清單中的病人。")
    if type(values.get("contacts", False)) is not bool:
        raise ValueError("基本資料選項不正確。")
    scope = options(task or values)
    if "categories" in values:
        chosen = values["categories"]
        if not isinstance(chosen, dict) or chosen.keys() != OPTIONS.keys():
            raise ValueError("請確認要下載的資料項目。")
        requested = options(chosen)
        if requested != chosen or any(enabled and not scope[key] for key, enabled in requested.items()):
            raise ValueError("選擇的項目超出本次抓取範圍，請重新確認。")
        scope = requested
    if values.get("contacts") and not scope["profile"]:
        raise ValueError("需先勾選基本資料才能匯出聯絡資訊。")
    return task, [members[mrn] for mrn in selected], scope


def _local_patient(service, files, member, task, scope, contacts=False):
    mrn = member["mrn"]
    previous = service.db.item(task["id"], mrn) if task else None
    previous = previous or {}
    patient = PatientData(service.app, member, scope, previous, files=files, contacts=contacts)
    if previous.get("status") in {"forbidden", "error"}:
        patient.fail(previous["status"], "READ_FAILED")
    else:
        for _ in patient.collect():
            pass
        if files.output and task and (not previous or previous.get("processing")):
            patient.issue("patient", "INCOMPLETE_TASK")
        # Positions and gaps from a broader batch are not valid after filtering.
        same_scope = not task or scope == options(task)
        for issue in previous.get("issues", []) if same_scope else ():
            if issue not in patient.issues:
                patient.issue(issue["part"], issue["code"], issue.get("position"))
    return patient


def local_summary(service, values):
    """Show one patient's existing resources without exposing any chart body."""
    with service.store.library.read_snapshot():
        mrn = values.get("mrn")
        task, (member,), scope = _selection(service, {**values, "mrns": [mrn]})
        files = PatientFiles(None, "", service.store, mrn)
        patient = _local_patient(service, files, member, task, scope)
        return {"mrn": mrn, "counts": dict(patient.counts), "issues": patient.issues,
                "status": patient.status, "task_id": task["id"] if task else ""}


def _write_patient(service, output, i, member, task, options, contacts):
    mrn = member["mrn"]
    folder = f"patients/{i:04}"
    files = PatientFiles(output, folder, service.store, mrn)
    patient = _local_patient(service, files, member, task, options, contacts)
    # Scrub the clinical sources first. Restore only our own generated relative paths.
    data = clinical(filtered(patient.data, export=True))
    for field in ASSET_GROUPS:
        for row, original in zip(data[field], patient.data[field], strict=True):
            row["attachments"] = original.get("attachments", [])
    referenced_bytes = sum(ref["size"] for k in ASSET_GROUPS
                           for row in data[k] for ref in row["attachments"])
    summary = {"status": patient.status, "counts": dict(patient.counts), "issues": patient.issues}
    raw = encode({"schema": SCHEMA, **data, **summary})
    name = folder + "/patient.json"
    output.writestr(name, raw, compress_type=ZIP_DEFLATED)
    return {"mrn": mrn, "path": name, "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw),
            "files": len(files.files), "referenced_bytes": referenced_bytes, **summary}


def _fence(db, task, members, scope):
    """Revoke an in-progress download if its sources or access decisions changed."""
    keys = json.dumps([m["mrn"] for m in members])
    cleared = db.execute("SELECT max(deleted_at) FROM clinical_cache_deletions "
                         "WHERE mrn IN (SELECT value FROM json_each(?))", (keys,)).fetchone()[0]
    blocked = set()
    if task:
        blocked = set(row[0] for row in db.execute(
            "SELECT mrn FROM bot_task_item_summary WHERE task_id=? AND status IN ('forbidden','error') "
            "AND mrn IN (SELECT value FROM json_each(?))", (task["id"], keys)))
    return task and task["id"], members, scope, cleared, blocked


@contextmanager
def archive(service, values):
    app = service.app
    session = app.gateway.session_id
    contacts = values.get("contacts", False)
    with tempfile.TemporaryDirectory(prefix="vghks-eye-") as directory:
        path = Path(directory) / "eye.zip"
        with service.store.library.read_snapshot() as db:
            task, members, options = _selection(service, values)
            before = _fence(db, task, members, options)
            index = {"schema": SCHEMA, "version": __version__, "sdk_version": sdk_version,
                     "created_at": timestamp(), "options": {**options, "contacts": contacts},
                     "coverage": {"numeric_history_days": NumericHistoryFilter().lookback_days if options["numeric_history"] else 0,
                                  "order_history_days": OrderHistoryFilter().lookback_days if has_orders(options) else 0,
                                  "surgery_history_days": SurgeryHistoryFilter().lookback_days if options["surgeries"] else 0,
                                  "eye_outpatient_visits": "all" if options["soap"] or options["numeric"] or options["scans"] else "selected",
                                  "older_outpatient_orders": has_orders(options),
                                  "eye_visit_orders": has_orders(options),
                                  "other_outpatient_orders": any(options[k] for k in EXTENDED_ORDERS),
                                  "other_outpatient_numeric": options["non_eye_numeric"],
                                  "inpatient_visits": options["inpatient_visits"],
                                  "inpatient_pdf_types": [k for k in INPATIENT_SCANS if options[k]],
                                  "inpatient_native_text": False},
                     "patients": []}
            with ZipFile(path, "w", compression=ZIP_STORED) as output:
                remaining = MAX_ARCHIVE * 2
                for i, member in enumerate(members, 1):
                    if not app.entered or app.gateway.session_id != session:
                        raise ValueError("帳號已切換，請重新下載。")
                    row = _write_patient(service, output, i, member, task, options, contacts)
                    remaining -= row.pop("referenced_bytes")
                    if remaining < 0 or len(output.infolist()) + 2 > MAX_FILES:
                        raise ValueError(TOO_LARGE)
                    index["patients"].append(row)
                missing = sum(item["status"] != "ready" for item in index["patients"])
                index.update(patient_count=len(members), incomplete_count=missing)
                output.writestr("manifest.json", encode(index), compress_type=ZIP_DEFLATED)
                output.writestr("README.txt", INSTRUCTIONS.encode("utf-8-sig"), compress_type=ZIP_DEFLATED)
            entries = output.infolist()
            if (path.stat().st_size > MAX_ARCHIVE or sum(f.file_size for f in entries) > MAX_ARCHIVE * 2
                    or any(f.file_size > MAX_ASSET for f in entries)):
                raise ValueError(TOO_LARGE)
        # Recheck outside the snapshot. A transfer/removal during ZIP creation
        # must not be authorized by an earlier task header or roster.
        with service.store.library.read_snapshot() as db:
            if before != _fence(db, *_selection(service, values)):
                raise ValueError("病人清單或本機資料已變更，請重新確認後下載。")
            if not app.entered or app.gateway.session_id != session:
                raise ValueError("帳號已切換，請重新下載。")
        yield path, f"VGHKS-eye-{today().isoformat()}.zip", missing
