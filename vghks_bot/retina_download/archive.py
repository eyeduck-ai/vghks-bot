"""Account-local checkpoints and an explicit, portable export of selected clinical data."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from vghks_sdk import __version__ as sdk_version
from vghks_sdk.models import BinaryAsset

from ..settings import timestamp, today

SCHEMA = "retina-offline-v1"
GLAUCOMA_SCHEMA = "glaucoma-offline-v1"
MIME = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png",
        "application/pdf": "pdf", "image/tiff": "tif", "image/gif": "gif"}
PRIVATE = {
    "hid", "ssid", "keyone", "keytwo", "keythree", "password", "passwd", "cookie",
    "cookies", "session", "sessionid", "jsessionid", "authorization", "credentials",
    "access_token", "token", "csrf", "csrf_token", "detail_params", "request_headers",
    "username", "user_id", "session_id", "auth_token", "refresh_token", "accesskey",
    "set-cookie", "raw_html", "html", "pacs_launch_refs", "pacs_launch_ref",
}
REMOTE = {"file_path", "filepath", "url", "uri", "img_url", "href", "link", "src",
          "pdf_refs", "scanned_pdf_refs", "pacs_refs", "report_refs", "detail_ref",
          "report_ref", "pacs_ref", "_links", "request_url"}


def encoded(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def digest(obj):
    return hashlib.sha256(encoded(obj)).hexdigest()


def valid_glaucoma_roster(mrns, *, demo=False):
    """Validate the unmodified identifiers at both the job and archive boundaries."""
    if (not isinstance(mrns, (tuple, list)) or not 1 <= len(mrns) <= 20
            or not all(isinstance(n, str) for n in mrns)):
        return False
    if demo is True and set(mrns) <= {"DEMO1", "DEMO2"}:
        return len(set(mrns)) == len(mrns)
    return (all(re.fullmatch("[0-9]{1,12}", n) and int(n) for n in mrns)
            and len({int(n) for n in mrns}) == len(mrns))


def visit_key(case):
    # The PRQ link contains a per-login HID. Keep clinical selectors but never
    # bind the checkpoint to that session, or a re-login re-fetches every order.
    selectors = filtered(dict(case.detail_params or {}), export=False)
    return (*case.identity, digest([case.index, case.doctor_card, case.doctor_name,
                                    case.section_name, selectors]))


def filtered(obj, *, export):
    """Navigation references may be needed to resume an unfinished download, never to view it."""
    if isinstance(obj, dict):
        return {k: filtered(v, export=export) for k, v in obj.items()
                if k.lower() not in PRIVATE and not (export and k.lower() in REMOTE)}
    if isinstance(obj, (list, tuple)):
        return [filtered(v, export=export) for v in obj]
    if isinstance(obj, str):
        if re.search(r"(?i)(?:[?&;]|^)(hid|ssid|keyone|keytwo|keythree|jsessionid|token|password)=", obj):
            return "[已排除連線參數]"
        if export and obj.lstrip().lower().startswith(("http://", "https://", "javascript:", "\\\\")):
            return "[已排除來源連結]"
    return obj


def asset_path(slot, sha, mime):
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or mime not in MIME:
        raise ValueError("無法驗證附件格式")
    return f"patients/{slot:02}/files/{sha}.{MIME[mime]}"


def file_ok(path, info):
    if not path.is_file() or path.stat().st_size != info["size"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == info["sha256"]


@contextmanager
def checkpoints(folder, account, *, schema=SCHEMA):
    root = folder / "cache" / digest([schema, account])[:32]
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "history.sqlite", timeout=10)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS entries "
                   "(id TEXT PRIMARY KEY, day TEXT, payload BLOB, checksum TEXT)")
        yield Storage(root, db, schema=schema)


class Storage:
    def __init__(self, root, db, *, schema=SCHEMA):
        self.root, self.db = root, db
        self.schema = schema

    def get(self, key, *, max_days=0, max_seconds=None):
        row = self.db.execute("SELECT day, payload, checksum FROM entries WHERE id=?", (key,)).fetchone()
        if not row or hashlib.sha256(row[1]).hexdigest() != row[2]:
            return None
        if max_days is None:
            return json.loads(row[1])  # Assets are rehashed, complete historical visits are immutable.
        day = today()
        saved = row[0][:10]
        if not (day - timedelta(days=max_days)).isoformat() <= saved <= day.isoformat():
            return None
        if max_seconds is not None:
            try:
                age = datetime.fromisoformat(timestamp()) - datetime.fromisoformat(row[0])
            except (TypeError, ValueError):
                return None  # No usable time of day in this checkpoint.
            if not 0 <= age.total_seconds() <= max_seconds:
                return None
        data = json.loads(row[1])
        if saved != day.isoformat() and (data.get("status", "").lower() == "empty"
                                        or data.get("rows") == []):
            return None
        return data

    def put(self, key, value):
        raw = encoded(value)
        saved = timestamp() if self.schema == GLAUCOMA_SCHEMA else today().isoformat()
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO entries VALUES(?,?,?,?)",
                            (key, saved, raw, hashlib.sha256(raw).hexdigest()))

    def save_asset(self, slot, asset):
        if not isinstance(asset, BinaryAsset) or not asset.size:
            raise ValueError("附件為空")
        mime = asset.media_type.split(";")[0].lower().strip()
        path = asset_path(slot, asset.sha256, mime)
        info = {"path": path, "sha256": asset.sha256, "size": asset.size, "media_type": mime}
        target = self.root / path
        if not file_ok(target, info):
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix(".part")
            temp.write_bytes(asset.content)
            os.replace(temp, target)
        return info

    def valid(self, slot, info):
        try:
            if asset_path(slot, info["sha256"], info["media_type"]) == info["path"]:
                return file_ok(self.root / info["path"], info)
        except (KeyError, ValueError, TypeError):
            pass
        return False

    def for_slot(self, slot, info):
        """A verified MRN's checkpoint survives roster edits. ZIP paths stay slot-local."""
        try:
            target = asset_path(slot, info["sha256"], info["media_type"])
            mapped = dict(info, path=target)
            if self.valid(slot, mapped):
                return mapped
            old = int(info["path"].split("/")[1])
            if old == slot or not 1 <= old <= 20 or not self.valid(old, info):
                return None
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            return None
        destination = self.root / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as work:
            temporary = Path(work) / "asset.part"
            try:
                os.link(self.root / info["path"], temporary)
            except OSError:
                # Common portable drives do not support hard links.
                shutil.copyfile(self.root / info["path"], temporary)
            if not file_ok(temporary, mapped):
                return None
            os.replace(temporary, destination)
        return mapped


def _verify_patients(z, manifest, checkpoint):
    patients = manifest["patients"]
    if manifest["format"] == GLAUCOMA_SCHEMA:
        if (not isinstance(patients, list) or type(manifest.get("demo")) is not bool
                or not valid_glaucoma_roster([p.get("mrn") if isinstance(p, dict) else None
                                              for p in patients], demo=manifest["demo"])):
            raise BadZipFile("青光眼病人清單不符")
    elif len(patients) != 4 or len({p["mrn"] for p in patients}) != 4:
        raise BadZipFile("病人清單不符")
    expected = set()
    for slot, summary in enumerate(patients, 1):
        checkpoint()
        name = f"patients/{slot:02}/patient.json"
        row = json.loads(z.read(name))
        if summary["path"] != name or any(row[k] != summary[k] for k in (
                "mrn", "status", "counts", "date_range", "issues")):
            raise BadZipFile("病人摘要不符")
        expected.add(name)
        for info in row["files"]:
            target = asset_path(slot, info["sha256"], info["media_type"])
            if (target != info["path"] or target in expected or
                    manifest["files"][target] != {k: info[k] for k in ("size", "sha256")}):
                raise BadZipFile("病人附件清單不符")
            expected.add(target)
    if set(manifest["files"]) != expected:
        raise BadZipFile("封裝包含清單以外的資料")


def verify_zip(path, checkpoint=lambda: None, *, schema=SCHEMA):
    """Verify contents in place. No archive paths are extracted onto the host."""
    with ZipFile(path) as z:
        manifest = json.loads(z.read("manifest.json"))
        files = manifest["files"]
        if (schema not in (SCHEMA, GLAUCOMA_SCHEMA) or manifest["format"] != schema
                or len(files) + 1 != len(z.infolist())):
            raise BadZipFile("清單與 ZIP 檔案數不符")
        if set(z.namelist()) != {"manifest.json", *files}:
            raise BadZipFile("清單與 ZIP 路徑不符")
        _verify_patients(z, manifest, checkpoint)
        for name, info in files.items():
            checkpoint()
            if z.getinfo(name).file_size != info["size"]:
                raise BadZipFile("檔案長度不符")
            with z.open(name) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != info["sha256"]:
                    raise BadZipFile("檔案校驗失敗")
        return manifest


def export_zip(folder: Path, root: Path, patients, selected, *, demo, checkpoint=lambda: None, schema=SCHEMA):
    """Only the current run's approved rows and referenced files cross this boundary."""
    folder.mkdir(parents=True, exist_ok=True)
    stamp = timestamp()[:26].replace(":", "").replace(".", "-")
    prefix = "Glaucoma" if schema == GLAUCOMA_SCHEMA else "Retina"
    name = f"{prefix}-{'DEMO-' if demo else ''}{stamp}"
    files, summaries = {}, []
    manifest = {"format": schema, "demo": demo, "created_at": timestamp(), "sdk": sdk_version,
                "scope": "ophthalmology-outpatient-all-available", "selected": sorted(selected),
                "patients": summaries, "files": files}
    with tempfile.TemporaryDirectory(dir=folder) as work:
        partial = Path(work) / "archive.part"
        with ZipFile(partial, "x", allowZip64=True) as z:
            for slot, patient in enumerate(patients, 1):
                checkpoint()
                path = f"patients/{slot:02}/patient.json"
                payload = encoded(filtered(patient, export=True))
                z.writestr(path, payload, compress_type=ZIP_DEFLATED)
                files[path] = {"size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
                summaries.append({"path": path, "mrn": patient["mrn"], "status": patient["status"],
                                  "counts": patient["counts"],
                                  "date_range": patient["date_range"], "issues": patient["issues"]})
                for asset in patient["files"]:
                    checkpoint()
                    target = asset_path(slot, asset["sha256"], asset["media_type"])
                    if asset["path"] != target:
                        raise ValueError("附件所屬個案不符")
                    z.write(root / target, target)
                    files[target] = {"size": asset["size"], "sha256": asset["sha256"]}
            if schema == GLAUCOMA_SCHEMA:
                manifest["selected"] = filtered(manifest["selected"], export=True)
            z.writestr("manifest.json", encoded(manifest), compress_type=ZIP_DEFLATED)
        verify_zip(partial, checkpoint, schema=schema)
        # Multiple exports can share a clock tick. Publish only a verified ZIP
        # and never replace another writer's file. POSIX rename would overwrite.
        publish = os.rename if os.name == "nt" else os.link
        for index in range(1000):
            suffix = f"-{index}" if index else ""
            result = folder / f"{name}{suffix}.zip"
            try:
                publish(partial, result)
            except FileExistsError:
                continue
            return result
        raise FileExistsError("匯出檔案同名次數過多，請稍後再試。")
