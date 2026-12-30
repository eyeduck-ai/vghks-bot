"""Local longitudinal store scoped to a single workspace. ZIP members never become paths."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .database_format import FORMAT
from .performance import measure
from .retina_case import (
    DRUGS,
    EYES,
    all_images,
    clinical_records,
    default_period,
    edited_data,
    project,
)
from .retina_download.archive import digest, encoded, verify_zip
from .retina_ivi import IVI_REVISION, extract, review_summaries, update_events
from .retina_reports import (
    archive_manifest,
    complete_manifest,
    hide_thickness,
    image_edit,
    report_history,
)
from .retina_schema import check_retina_schema
from .retina_vision import SECTORS, supports_cst
from .settings import timestamp, today

MAX_FILE = 128 * 1024**2
MAX_BUNDLE = 8 * 1024**3


def _validate(patient):
    mrn = patient["mrn"]
    if not re.fullmatch(r"(?:[0-9]{1,12}|DEMO[1-4])", mrn):
        raise ValueError("病歷號格式異常。")
    if patient["status"] == "skipped":
        return
    for row in patient["visits"]:
        visit = row["visit"]
        if (visit.get("lookup_mrn") or visit["mrn"]) != mrn or visit["case_type"] != "O":
            raise ValueError("就診清單與病人不符。")
    if any(o["mrn"] != mrn for o in patient["orders"]):
        raise ValueError("醫囑與病人不符。")
    for row in (patient.get("reviews") or {}).get("records", []):
        for part in ("case", "detail"):
            if row.get(part) and row[part].get("mrn") != mrn:
                raise ValueError("審查與病人不符。")


def verified_patients(archive):
    """Read only verified, non-skipped IVI rows from the same open ZIP handle."""
    entries = archive.infolist()
    if (len(entries) > 100_000 or sum(i.file_size for i in entries) > MAX_BUNDLE
            or any(i.file_size > MAX_FILE or i.flag_bits & 1 for i in entries)):
        raise ValueError("資料包過大或已加密。")
    manifest = verify_zip(archive)
    found = False
    for summary in manifest["patients"]:
        patient = json.loads(archive.read(summary["path"]))
        _validate(patient)
        if patient["status"] != "skipped":
            found = True
            yield patient
    if not found:
        raise ValueError("資料包沒有已核對的病人。")


def _merge_rows(old, new, key, combine=None):
    """Preserve existing positions (including SOAP evidence indices)."""
    if not new:
        return old
    rows = {key(row): row for row in old}
    for row in new:
        k = key(row)
        rows[k] = combine(rows[k], row) if combine and k in rows else row
    return list(rows.values())


def _with_scans(old, new):
    if not old.get("attachments"):
        return new
    return {**new, "attachments": _merge_rows(old["attachments"], new.get("attachments"),
                                             lambda a: a["sha256"])}


def _visit_key(row):
    return tuple(row["visit"].get(k) for k in ("mrn", "case_type", "case_no", "visit_date", "section_code"))


def _merge_visit(old, new):
    row = {**old, **new}
    for field in ("soap", "numeric"):
        item = new.get(field)
        if old.get(field) and (not item or item.get("status") in ("unavailable", "failed")):
            row[field] = old[field]
        elif field == "soap" and item and old.get(field):
            row[field] = _with_scans(old[field], item)
    return row


def _merge_order(old, new):
    # An index-only pass or a failed download is not a replacement for a
    # previously downloaded report. A ready replacement keeps its own SHA.
    if old.get("selection") == "selected" and new.get("selection") in ("history", "unselected"):
        return old
    row = {**old, **new}
    if new.get("report_status") == "not_executed" or complete_manifest(new):
        # A complete manifest is authoritative for this one order, including
        # removals, reordering, and a new binary under an existing reference.
        for field in ("attachments", "details", "reports", "studies", "manifest_complete", "issues"):
            if field in old and field not in new:
                row.pop(field, None)
        return row
    if "manifest_complete" in row or new.get("report_status"):
        row["manifest_complete"] = False
    if old.get("attachments"):
        row["attachments"] = _merge_rows(
            old["attachments"], new.get("attachments"), lambda a: a.get("id") or a.get("sha256"),
            lambda prev, item: prev if item.get("status") != "ready" and prev.get("status") == "ready" else item)
    for field in ("details", "reports", "studies"):
        if not new.get(field) and old.get(field):
            row[field] = old[field]
    return row


def _procedure_key(record):
    return record.get("surgery_date"), record.get("procedure"), tuple(record.get("titles", []))


def _merge_index(old, new, key, combine, *, partial):
    if not new or new.get("status") == "unavailable":
        return old or new
    if not old:
        return new
    if partial or new.get("status") == "partial":
        records = _merge_rows(old["records"], new["records"], key, combine)
    else:
        # A completed, unscoped index can correct or remove earlier records.
        previous = {key(r): r for r in old["records"]}
        records = [combine(previous[key(r)], r) if key(r) in previous else r for r in new["records"]]
    return {**new, "records": records}


def _merge_review(old, new):
    # Never carry the previous decision's quantity or detail into a changed
    # application while its replacement is still being fetched.
    if any(old["case"].get(k) != new["case"].get(k) for k in (
            "application_date", "verify_code", "application_status", "processing_status")):
        return new
    return {**old, **{field: value for field, value in new.items() if value is not None}}


def _merge_reviews(previous, reviews, *, partial=False):
    if previous and reviews.get("observed_at") and previous.get("observed_at", "") > reviews["observed_at"]:
        return previous
    return _merge_index(previous, reviews, lambda r: r["apply_seq"], _merge_review, partial=partial)


def _join(previous, current, *, partial=False):
    """Merge a verified batch without mutating the collector's still-live payload."""
    result = {**previous, **current}
    result["orders"] = _merge_rows(previous["orders"], current.get("orders"), lambda o: o["id"], _merge_order)
    result["files"] = _merge_rows(previous["files"], current.get("files"), lambda a: (a["path"], a["sha256"]))
    result["visits"] = _merge_rows(previous["visits"], current.get("visits"), _visit_key, _merge_visit)
    result["surgery"] = _merge_index(previous.get("surgery"), current.get("surgery"),
                                     _procedure_key, _with_scans, partial=partial)
    # A new visit advances the start of the supplement. Keep prior windows
    # outside its scope, without appending a copy on every refresh.
    recent = current.get("recent_numeric") or {}
    if not recent.get("tables"):
        result["recent_numeric"] = previous.get("recent_numeric")
    elif prior := previous.get("recent_numeric"):
        prior = dict(prior)
        windows = [*prior.pop("earlier", []), prior]
        earlier = [window for window in windows if window["start"] < recent["start"]]
        if earlier:
            result["recent_numeric"] = {**recent, "earlier": earlier}
    history = current.get("numeric_history") or {}
    if not history.get("tables") or history.get("status") == "unavailable":
        result["numeric_history"] = previous.get("numeric_history")
    elif (history.get("status") == "available" and not history.get("issues")
          and history != previous.get("numeric_history")):
        # Replaying the same cached history during a range fetch must not undo
        # later measurements. A new complete history supersedes the supplement.
        result.pop("recent_numeric", None)
    return result


class RetinaLibrary:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder / "retina.sqlite3"
        self.performance = None

    @contextmanager
    def _connection(self, write):
        if write:
            self.folder.mkdir(parents=True, exist_ok=True)
        elif not self.path.exists():
            yield None
            return
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db, db:
            yield db

    @contextmanager
    def db(self, *, write=False):
        with self._connection(write) as db:
            if db is None:
                yield None
                return
            if write:
                version = check_retina_schema(db, allow_empty=True)
                db.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS ivi_sources(
                        mrn TEXT, source TEXT, signature TEXT, data BLOB, PRIMARY KEY(mrn,source));
                    CREATE TABLE IF NOT EXISTS ivi_evidence(
                        mrn TEXT, day TEXT, data BLOB, PRIMARY KEY(mrn,day));
                    CREATE TABLE IF NOT EXISTS report_versions(
                        revision INTEGER PRIMARY KEY, mrn TEXT, report TEXT, signature TEXT,
                        superseded TEXT, edit_revision INTEGER, data BLOB);
                    CREATE UNIQUE INDEX IF NOT EXISTS active_report ON report_versions(mrn,report)
                        WHERE superseded IS NULL;
                    CREATE INDEX IF NOT EXISTS retired_reports ON report_versions(mrn,report,revision)
                        WHERE superseded IS NOT NULL;
                    CREATE TABLE IF NOT EXISTS subjects(
                        mrn TEXT PRIMARY KEY, raw BLOB, data BLOB, saved TEXT, version TEXT);
                    CREATE TABLE IF NOT EXISTS blobs(
                        mrn TEXT, sha TEXT, mime TEXT, content BLOB, prediction BLOB,
                        PRIMARY KEY(mrn,sha));
                    CREATE TABLE IF NOT EXISTS changes(
                        revision INTEGER PRIMARY KEY, mrn TEXT, kind TEXT, key TEXT, data BLOB, edited TEXT);
                    CREATE INDEX IF NOT EXISTS changes_by_subject ON changes(mrn, revision);
                    CREATE TABLE IF NOT EXISTS intake(
                        cohort TEXT PRIMARY KEY, day TEXT, progress TEXT);
                    CREATE TABLE IF NOT EXISTS intake_rows(
                        cohort TEXT, mrn TEXT, progress TEXT, PRIMARY KEY(cohort,mrn));
                    CREATE TABLE IF NOT EXISTS resource_gaps(
                        tool TEXT,mrn TEXT,kind TEXT,item TEXT,target TEXT,attempts INTEGER,due REAL,
                        PRIMARY KEY(tool,mrn,kind,item));
                    CREATE TABLE IF NOT EXISTS subject_state(
                        mrn TEXT, kind TEXT, data BLOB, PRIMARY KEY(mrn,kind));
                """)
                if not version:
                    db.execute(f"PRAGMA user_version={FORMAT}")
                    # Failed first imports roll back the clinical batch, not
                    # the empty database needed for subsequent reads.
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
            else:
                # Keep the timeline, edits and predictions on one snapshot
                # even if a background batch commits while the reader runs.
                db.execute("BEGIN")
                if db.execute("PRAGMA user_version").fetchone()[0] != FORMAT:
                    check_retina_schema(db)
            yield db

    def members(self):
        with self.db() as db:
            return [] if db is None else [r[0] for r in db.execute("SELECT mrn FROM subjects ORDER BY rowid")]

    def contains(self, mrn):
        with self.db() as db:
            return db is not None and db.execute("SELECT 1 FROM subjects WHERE mrn=?", (mrn,)).fetchone() is not None

    def intake(self, cohort, day):
        with self.db() as db:
            if db is None or not db.execute("PRAGMA table_info(intake)").fetchone():
                return {}
            row = db.execute("SELECT progress FROM intake WHERE cohort=? AND day=?", (cohort, day)).fetchone()
            if not row:
                return {}
            snapshot = json.loads(row[0])
            if snapshot.pop("row_store", False):
                snapshot["items"] = {key: json.loads(value) for key, value in db.execute(
                    "SELECT mrn,progress FROM intake_rows WHERE cohort=?", (cohort,))}
            return snapshot

    def intake_results(self, day, mrns):
        """Latest check across today's lists, restricted to current members with a local chart."""
        with self.db() as db:
            if db is None or not db.execute("PRAGMA table_info(intake_rows)").fetchone():
                return {}
            # SQLite ties the ungrouped progress column to the row with MAX.
            rows = db.execute("""
                SELECT r.mrn,r.progress,MAX(json_extract(r.progress,'$.checked_at'))
                FROM intake i JOIN intake_rows r ON r.cohort=i.cohort JOIN subjects s ON s.mrn=r.mrn
                WHERE i.day=? AND r.mrn IN (SELECT value FROM json_each(?))
                  AND json_extract(r.progress,'$.state') IN ('done','partial')
                GROUP BY r.mrn""", (day, json.dumps(list(mrns))))
            return {mrn: json.loads(progress) for mrn, progress, _ in rows}

    def save_intake(self, cohort, day, progress, *, changes=None):
        with self.db(write=True) as db:
            db.execute("DELETE FROM intake_rows WHERE cohort IN (SELECT cohort FROM intake WHERE day < ?)", (day,))
            db.execute("DELETE FROM intake WHERE day < ?", (day,))
            if changes is None:
                db.execute("DELETE FROM intake_rows WHERE cohort=?", (cohort,))
            if "items" in progress or changes is not None:
                progress = dict(progress, row_store=True)
                items = progress.pop("items", {}) if changes is None else changes
                db.executemany("INSERT OR REPLACE INTO intake_rows VALUES(?,?,?)",
                               ((cohort, key, json.dumps(row)) for key, row in items.items()))
            db.execute("INSERT OR REPLACE INTO intake VALUES(?,?,?)", (cohort, day, json.dumps(progress)))

    @staticmethod
    def _state(db, mrn, kind):
        if db is None or not db.execute("PRAGMA table_info(subject_state)").fetchone():
            return None
        row = db.execute("SELECT data FROM subject_state WHERE mrn=? AND kind=?", (mrn, kind)).fetchone()
        return json.loads(row[0]) if row else None

    def coverage(self, mrn):
        with self.db() as db:
            return self._state(db, mrn, "coverage")

    def save_coverage(self, mrn, data):
        with self.db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO subject_state VALUES(?,?,?)", (mrn, "coverage", encoded(data)))

    @staticmethod
    def _review_source(db, mrn):
        if db is None:
            return None
        row = db.execute("SELECT raw FROM subjects WHERE mrn=?", (mrn,)).fetchone()
        return json.loads(row[0]).get("reviews") if row else None

    def reviews(self, mrn):
        with self.db() as db:
            source = self._state(db, mrn, "reviews") or self._review_source(db, mrn)
            return review_summaries({"reviews": source})

    def save_reviews(self, mrn, reviews):
        """Review lookups run independently of the timeline and its edit version."""
        _validate({"mrn": mrn, "status": "collected", "visits": [], "orders": [], "reviews": reviews})
        with self.db(write=True) as db:
            return self._save_reviews(db, mrn, reviews)

    def _save_reviews(self, db, mrn, reviews, *, partial=False):
        if not reviews or reviews.get("status") == "unavailable":
            return False
        previous = self._state(db, mrn, "reviews") or self._review_source(db, mrn)
        merged = _merge_reviews(previous, reviews, partial=partial)
        if previous == merged:
            return False
        db.execute("INSERT OR REPLACE INTO subject_state VALUES(?,?,?)", (mrn, "reviews", encoded(merged)))
        return True

    def import_zip(self, path):
        try:
            with ZipFile(path) as z, self.db(write=True) as db:
                loaded = []
                for patient in verified_patients(z):
                    self._put(db, patient, z.read, merge=False)
                    loaded.append(patient["mrn"])
                return loaded
        except (ValueError, OSError, BadZipFile, TypeError, KeyError, IndexError, AttributeError,
                RuntimeError, RecursionError) as exc:
            raise ValueError("匯入失敗。請確認舊版 IVI ZIP 完整，並檢查校驗碼和病人歸屬。") from exc

    def save_live(self, patient, root, *, partial=False, incremental=False, repaired=None, milestones=None):
        """Partial is an unfinished stage. Incremental only checks today's records."""
        patient = {"visits": [], "orders": [], "files": [], **patient}
        _validate(patient)
        if patient["status"] == "skipped":
            return False
        with measure(self.performance, "retina_write"), self.db(write=True) as db:
            if repaired is not None:
                prior = db.execute("SELECT raw FROM subjects WHERE mrn=?", (patient["mrn"],)).fetchone()
                if not prior:
                    return False
                previous = json.loads(prior[0])
                remaining = [i for i in previous.get("issues", []) if (i.get("kind"), i.get("item")) not in repaired]
                patient["issues"] = _merge_rows(remaining, patient.get("issues", []), digest)
                patient["status"] = "partial" if patient["issues"] else "collected"
            return self._put(db, patient, lambda path: (root / path).read_bytes(), merge=True,
                             partial=partial, incremental=incremental, milestones=milestones, repairing=repaired is not None)

    @staticmethod
    def _store_assets(db, mrn, files, read):
        if not files:
            return
        # One covering-index scan instead of one lookup per attachment. Prior
        # images and predictions stay in SQLite even if the cache was pruned.
        seen = {s for s, in db.execute("SELECT sha FROM blobs WHERE mrn=?", (mrn,))}
        for info in files:
            sha, mime = info["sha256"], info["media_type"]
            if sha in seen:
                continue
            content = read(info["path"])
            if hashlib.sha256(content).hexdigest() != sha:
                raise ValueError("檔案內容不符。")
            db.execute("INSERT INTO blobs VALUES(?,?,?,?,NULL)", (mrn, sha, mime, content))
            seen.add(sha)

    def _put(self, db, patient, read, *, merge, partial=False, incremental=False, milestones=None, repairing=False):
        mrn = patient["mrn"]
        self._store_assets(db, mrn, patient["files"], read)
        version = None
        incomplete = partial or patient["status"] == "partial"
        complete_base = None
        data = None
        old = saved = None
        previous = db.execute("SELECT raw,version,data FROM subjects WHERE mrn=?", (mrn,)).fetchone()
        if previous:
            saved = json.loads(previous[2])
            legacy = any(row.get("reports") for row in saved["dates"]) and not db.execute(
                "SELECT 1 FROM report_versions WHERE mrn=? LIMIT 1", (mrn,)).fetchone()
            if merge or legacy:
                old = json.loads(previous[0])
            if legacy:
                # A pre-versioning library may receive a partial result first.
                # Capture its last complete manifest before merging any new photos.
                archive_manifest(db, old, saved)
        if merge:
            reviews_changed = self._save_reviews(db, mrn, patient.pop("reviews", None), partial=partial or incremental)
            if previous:
                patient = _join(old, patient, partial=partial or incremental or repairing)
                fields = ("visits", "orders", "files", "surgery", "numeric_history", "recent_numeric")
                unchanged = all(old.get(k) == patient.get(k) for k in fields)
                if incremental:
                    # A daily check never fills historical gaps. Only a chart
                    # complete before this day's first stage can regain that
                    # state after the final batch. Failed checks clear the marker.
                    day = today().isoformat()
                    if not saved.get("partial", old["status"] == "partial") or saved.get("_daily_base") == day:
                        if partial:
                            complete_base = day
                    else:
                        incomplete = True
                        patient["issues"] = _merge_rows(old.get("issues", []), patient.get("issues"), digest)
                if unchanged:
                    version = previous[1]
                if (unchanged and old.get("issues", []) == patient.get("issues", [])
                        and saved.get("ivi_revision") == IVI_REVISION):
                    # A status change needs neither IVI extraction nor VA parsing.
                    data = saved
                    if data.get("partial", False) == incomplete and data.get("_daily_base") == complete_base:
                        return reviews_changed
            elif incremental:
                incomplete = True
        else:
            db.execute("DELETE FROM subject_state WHERE mrn=?", (mrn,))
            db.execute("DELETE FROM resource_gaps WHERE mrn=?", (mrn,))
            # A replacement ZIP cannot inherit the preceding live chart's checks.
            db.execute("DELETE FROM intake_rows WHERE mrn=? AND json_extract(progress,'$.state') IN ('done','partial')",
                       (mrn,))
        if data is None:
            events = update_events(db, patient, saved)
            data = project(patient, previous=old if merge else None, saved=saved, events=events)
            archive_manifest(db, patient, data, replace=not merge, previous=old if merge else None)
        if milestones:
            milestones(data)
        data["partial"] = incomplete
        if complete_base:
            data["_daily_base"] = complete_base
        else:
            data.pop("_daily_base", None)
        raw = encoded(patient)
        db.execute("""INSERT INTO subjects VALUES(?,?,?,?,?) ON CONFLICT(mrn) DO UPDATE SET
                   raw=excluded.raw,data=excluded.data,saved=excluded.saved,version=excluded.version""",
                   (mrn, raw, encoded(data), timestamp(), version or hashlib.sha256(raw).hexdigest()))
        if merge:
            return True  # _join keeps all historical files. Only complete ZIP replacements can orphan blobs.
        db.execute("CREATE TEMP TABLE IF NOT EXISTS keep(sha TEXT PRIMARY KEY)")
        db.execute("DELETE FROM keep")
        db.executemany("INSERT OR IGNORE INTO keep VALUES(?)", [(i["sha256"],) for i in patient["files"]])
        db.execute("""INSERT OR IGNORE INTO keep
                      SELECT json_extract(i.value,'$.asset')
                      FROM report_versions v, json_each(CAST(v.data AS TEXT),'$.images') i
                      WHERE v.mrn=? AND v.superseded IS NOT NULL""", (mrn,))
        db.execute("DELETE FROM blobs WHERE mrn=? AND sha NOT IN (SELECT sha FROM keep)", (mrn,))
        return True

    def _read(self, db, mrn, *, review_preview=None, lazy_evidence=False):
        from .image_analysis import ImageAnalysis

        cst_enabled = supports_cst()
        row = db.execute("SELECT data,version,saved FROM subjects WHERE mrn=?", (mrn,)).fetchone() if db else None
        reviews = self._state(db, mrn, "reviews")
        if review_preview:
            reviews = _merge_reviews(reviews or self._review_source(db, mrn), review_preview)
        if not row:
            return {"mrn": mrn, "dates": [], "events": [], "reviews": review_summaries({"reviews": reviews}),
                    "partial": False, "soap": {"date": "", "text": ""},
                    "supports_cst": cst_enabled, "issues": [], "version": "", "visits": 0, **default_period()}
        changes = defaultdict(dict)
        reviewed = {}
        image_revisions = {}
        rev = 0
        for revision, kind, key, value in db.execute(
                "SELECT revision,kind,key,data FROM changes WHERE mrn=? ORDER BY revision", (mrn,)):
            rev = revision
            if kind == "image":
                image_revisions[key] = revision
                image_edit(changes[kind], reviewed, key, value)
            else:
                changes[kind][key] = json.loads(value)
        predictions = {sha: json.loads(v) for sha, v in db.execute(
            "SELECT sha,prediction FROM blobs WHERE mrn=? AND prediction IS NOT NULL", (mrn,))}
        data = json.loads(row[0])
        rebuild = data.get("ivi_revision") != IVI_REVISION
        if rebuild or "partial" not in data:
            # Old imports retain their raw index. Rebuild IVI evidence and
            # review decisions in memory, including on a read-only library.
            raw, = db.execute("SELECT raw FROM subjects WHERE mrn=?", (mrn,)).fetchone()
            patient = json.loads(raw)
            data.setdefault("partial", patient.get("status") == "partial")
            if rebuild:
                data.update(clinical_records(patient), events=extract(patient), reviews=review_summaries(patient),
                            ivi_revision=IVI_REVISION)
        if not lazy_evidence and any("lazy_evidence" in e for e in data["events"]):
            evidence = {day: json.loads(raw) for day, raw in db.execute(
                "SELECT day,data FROM ivi_evidence WHERE mrn=?", (mrn,))}
            for event in data["events"]:
                event["evidence"] = evidence[event["date"]] if event.pop("lazy_evidence", False) else []
        if reviews is not None:
            data["reviews"] = review_summaries({"reviews": reviews})
        data.pop("_daily_base", None)
        data.pop("_acuity_issues", None)
        if db.execute("PRAGMA table_info(report_versions)").fetchone():
            retired = {rid for rid, in db.execute(
                "SELECT DISTINCT report FROM report_versions WHERE mrn=? AND superseded IS NOT NULL", (mrn,))}
            if retired:
                for day in data["dates"]:
                    for report in day["reports"]:
                        if report["id"] in retired:
                            report["has_history"] = True
        data = edited_data(data, changes, predictions)
        assets, pending = set(), False
        for image in all_images(data):
            image["image_revision"] = digest([mrn, image["id"], image["asset"],
                                              image_revisions.get(image["id"]), predictions.get(image["asset"])])
            if not cst_enabled:
                # Filter this view only. The same database can be opened by either build.
                hide_thickness(image)
            elif image["mime"].startswith("image/"):
                assets.add(image["asset"])
                prior = predictions.get(image["asset"], {})
                keys = prior.get("processors", {})
                if not pending and (keys.get("laterality"), keys.get("cst")) != ImageAnalysis.retina_keys(image, prior):
                    pending = True
        if pending:
            # Stable during partial recognition. A newly published image changes the input.
            data["capture_key"] = digest(sorted(assets))
        data.update(supports_cst=cst_enabled, version=digest([row[1], rev, IVI_REVISION]), saved=row[2])
        return data

    def read(self, mrn, *, review_preview=None, lazy_evidence=False):
        with measure(self.performance, "retina_read"), self.db() as db:
            return self._read(db, mrn, review_preview=review_preview, lazy_evidence=lazy_evidence)

    def evidence(self, mrn, version, event_id):
        """Both sides of the original injection date even after a manual edit."""
        with self.db() as db:
            view = self._read(db, mrn, lazy_evidence=True)
            if not version or version != view["version"]:
                raise ValueError("病程已更新，請關閉視窗後重新開啟。")
            event = next((r for r in view["events"] if r["id"] == event_id), None)
            if not event:
                raise ValueError("找不到注射記錄。")
            if not event.get("lazy_evidence"):
                return event.get("evidence", [])
            row = db.execute("SELECT data FROM ivi_evidence WHERE mrn=? AND day=?",
                             (mrn, event_id[4:14])).fetchone()
            if not row:
                raise ValueError("查無注射來源，請重新取得病歷。")
            return json.loads(row[0])

    @staticmethod
    def _check_version(db, mrn, version):
        row = db.execute("""SELECT version,(SELECT COALESCE(MAX(revision),0) FROM changes WHERE mrn=?),
                            json_extract(CAST(data AS TEXT),'$.ivi_revision') FROM subjects WHERE mrn=?""",
                         (mrn, mrn)).fetchone() if db else None
        if not row or version != digest([row[0], row[1], IVI_REVISION]):
            raise ValueError("資料已變更，請重新載入再檢視。")
        return row[2]

    def records(self, mrn, version, *, date="", soap_id=""):
        """Fetch a note against the exact chart version that issued the link."""
        with self.db() as db:
            if self._check_version(db, mrn, version) != IVI_REVISION:
                raw, = db.execute("SELECT raw FROM subjects WHERE mrn=?", (mrn,)).fetchone()
                return [r for r in clinical_records(json.loads(raw))["records"]
                        if (not date or r["date"] == date) and (not soap_id or r.get("soap_id") == soap_id)]
            return [json.loads(value) for value, in db.execute("""
                SELECT r.value FROM subjects s, json_each(CAST(s.data AS TEXT),'$.records') r
                WHERE s.mrn=? AND (?='' OR json_extract(r.value,'$.date')=?)
                AND (?='' OR json_extract(r.value,'$.soap_id')=?) ORDER BY r.key""",
                (mrn, date, date, soap_id, soap_id))]

    def report_history(self, mrn, report_id, *, version=None):
        with self.db() as db:
            if version is not None:
                self._check_version(db, mrn, version)
            return report_history(db, mrn, report_id, cst=supports_cst())

    def blob(self, mrn, sha):
        with self.db() as db:
            row = db.execute("SELECT content,mime FROM blobs WHERE mrn=? AND sha=?", (mrn, sha)).fetchone() if db else None
            if not row:
                raise ValueError("找不到附件。")
            return row

    def annotate(self, mrn, version, change):
        with self.db(write=True) as db:
            data = self._read(db, mrn)
            # While other dates are arriving an open image is safe to edit if
            # its identity, bytes, predictions and last human decision match.
            image = None
            if change.get("kind") == "image":
                image = next((i for i in all_images(data) if i["id"] == change.get("id")), None)
            matches = version == data["version"]
            if image is not None and change.get("image_revision"):
                matches = change["image_revision"] == image["image_revision"]
            if not version or not matches:
                raise ValueError("資料已變更，請重新載入再核對。")
            kind, key, eye = change["kind"], change["id"], change["eye"]
            if eye not in ("", *EYES, "OU"):
                raise ValueError("眼別無效。")
            if kind == "image":
                if image is None:
                    raise ValueError("請選擇這位病人的影像。")
                saved = {"eye": eye}
                if not data["supports_cst"] and change.get("cst") is not None:
                    raise ValueError("此版本僅支援核對影像眼別。")
                if data["supports_cst"] and "cst" in change:
                    cst = change["cst"]
                    if cst is not None and (eye not in EYES or type(cst) is not int or not 1 <= cst <= 9999):
                        raise ValueError("CST 請選擇單眼並填入正整數。")
                    saved["cst"] = cst
                if "sectors" in change:
                    sectors = change["sectors"]
                    if not data["supports_cst"] or image["exam"] != "Microsonography":
                        raise ValueError("請在 OCR 版核對 OCT 厚度分區。")
                    if not isinstance(sectors, dict) or any(name not in SECTORS for name in sectors):
                        raise ValueError("視網膜厚度分區無效。")
                    if any(v is not None and (eye not in EYES or type(v) is not int or not 1 <= v <= 9999)
                           for v in sectors.values()):
                        raise ValueError("分區厚度請選擇單眼並填入 1–9999 的正整數，或留白。")
                    saved["sectors"] = sectors
            elif kind == "event":
                if key and key not in {e["id"] for e in data["events"]}:
                    raise ValueError("找不到注射事件。")
                key = key or "manual-" + uuid.uuid4().hex
                saved = {k: change.get(k, "") for k in ("date", "eye", "drug", "billing")}
                saved["excluded"] = change.get("excluded", False) is True
                if (not all(isinstance(v, str) and len(v) <= 60 for k, v in saved.items() if k != "excluded")
                        or saved["drug"] not in ("", *DRUGS)
                        or not re.fullmatch(r"\d{4}-\d\d-\d\d", saved["date"])):
                    raise ValueError("請核對注射日期、藥物和計價。")
                try:
                    date.fromisoformat(saved["date"])
                except ValueError as exc:
                    raise ValueError("注射日期無效。") from exc
            else:
                raise ValueError("核對項目無效。")
            db.execute("INSERT INTO changes(mrn,kind,key,data,edited) VALUES(?,?,?,?,?)",
                       (mrn, kind, key, encoded(saved), timestamp()))
            return self._read(db, mrn)

    def analyze(self, mrn, *, ocr, progress, cancel, feature_model=None, validate=None):
        from .image_analysis import ImageAnalysis

        return ImageAnalysis(self.performance).analyze_chart(
            self, mrn, ocr=ocr, progress=progress, cancel=cancel, feature_model=feature_model, validate=validate)
