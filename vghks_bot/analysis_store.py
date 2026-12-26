"""Shared, durable analysis data. SDK sessions and credentials never enter SQLite."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from contextlib import contextmanager

from .library import encoded
from .settings import timestamp
from .storage import StorageError


def digest(value):
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValueError("分析清單或作業代碼不正確。")
    return value


class AnalysisStore:
    def __init__(self, library):
        self.library = library
        self._status_cache = threading.local()
        self.assets = library.path.parent / "assets"
        self.assets.mkdir(exist_ok=True)
        with library.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS analysis_cohorts (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS analysis_runs (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS analysis_steps (
                    mrn TEXT NOT NULL, key TEXT NOT NULL, kind TEXT NOT NULL,
                    payload TEXT NOT NULL, saved_at TEXT NOT NULL, account TEXT NOT NULL,
                    PRIMARY KEY(mrn,key));
                CREATE TABLE IF NOT EXISTS analysis_versions (
                    mrn TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
                    payload TEXT NOT NULL, saved_at TEXT NOT NULL,
                    PRIMARY KEY(mrn,key,digest));
                CREATE TABLE IF NOT EXISTS analysis_assets (
                    digest TEXT PRIMARY KEY, mime TEXT NOT NULL, size INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS analysis_asset_refs (
                    mrn TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
                    PRIMARY KEY(mrn,key,digest));
                CREATE TABLE IF NOT EXISTS cataract_pdf_review (
                    mrn TEXT NOT NULL, source TEXT NOT NULL, document_id TEXT NOT NULL,
                    digest TEXT NOT NULL, slot TEXT NOT NULL, capture_id TEXT NOT NULL,
                    category TEXT NOT NULL, document TEXT NOT NULL, draft TEXT NOT NULL,
                    revision INTEGER NOT NULL, updated_at TEXT NOT NULL,
                    PRIMARY KEY(mrn,source,document_id,digest));
                CREATE TABLE IF NOT EXISTS sheet_previews (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS sheet_preview_recent ON sheet_previews(updated_at DESC,id);
                CREATE TABLE IF NOT EXISTS surgery_drafts (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT NOT NULL);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(analysis_steps)")}
            if "assessment" not in columns:
                db.execute("ALTER TABLE analysis_steps ADD COLUMN assessment TEXT NOT NULL DEFAULT '{}'")
            from .analysis_metadata import initialize

            initialize(db)
            for row in db.execute("SELECT id,payload FROM analysis_runs WHERE json_extract(payload,'$.status') IN ('queued','running','cancelling')").fetchall():
                value = json.loads(row["payload"])
                if value.get("status") in {"queued", "running", "cancelling"}:
                    value.update(status="interrupted", message="上次中斷，可接續已保存資料。")
                    db.execute("UPDATE analysis_runs SET payload=? WHERE id=?", (encoded(value), row["id"]))
        self.prune_assets()

    def prune_assets(self):
        # Recover interrupted deletions/writes. Only application-named blobs
        # inside this data directory are eligible; referenced content is retained.
        with self.library.connect() as db:
            live = {r[0] for r in db.execute("SELECT DISTINCT digest FROM analysis_asset_refs")}
            db.execute("DELETE FROM analysis_assets WHERE digest NOT IN (SELECT digest FROM analysis_asset_refs)")
        removed = 0
        for path in self.assets.iterdir():
            if path.is_file() and (re.fullmatch(r"[a-f0-9]{64}", path.name) and path.name not in live
                                   or re.fullmatch(r"[a-f0-9]{64}\.[a-f0-9]{32}\.tmp", path.name)):
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    def save_document(self, table, value):
        if table not in {"analysis_cohorts", "analysis_runs", "sheet_previews", "surgery_drafts"}:
            raise ValueError("資料種類不正確。")
        identifier(value["id"])
        with self.library.connect() as db:
            db.execute(f"INSERT OR REPLACE INTO {table} VALUES(?,?,?)",
                       (value["id"], encoded(value), timestamp()))
        return value

    def document(self, table, key):
        if table not in {"analysis_cohorts", "analysis_runs", "sheet_previews", "surgery_drafts"}:
            raise ValueError("資料種類不正確。")
        identifier(key)
        with self.library.connect() as db:
            row = db.execute(f"SELECT payload FROM {table} WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ValueError("資料已刪除或不存在。")
        return json.loads(row[0])

    def documents(self, table, *, cohort_id=None, limit=None, offset=0):
        if table not in {"analysis_cohorts", "analysis_runs", "sheet_previews", "surgery_drafts"}:
            raise ValueError("資料種類不正確。")
        with self.library.connect() as db:
            clause, args = (" WHERE json_extract(payload,'$.cohort_id')=?", [cohort_id]) if cohort_id else ("", [])
            suffix = " LIMIT ? OFFSET ?" if limit is not None else ""
            if limit is not None:
                args += [limit, offset]
            return [json.loads(r[0]) for r in db.execute(f"SELECT payload FROM {table}" + clause + " ORDER BY updated_at DESC" + suffix, args)]

    def run_summaries(self, cohort_id=None):
        with self.library.connect() as db:
            where, args = (" WHERE cohort_id=?", (cohort_id,)) if cohort_id else ("", ())
            return [json.loads(r[0]) for r in db.execute("SELECT payload FROM analysis_run_metadata" + where + " ORDER BY updated_at DESC", args)]

    def unresolved_automatic_sources(self):
        with self.library.connect() as db:
            rows = db.execute("""SELECT DISTINCT source.value FROM sheet_previews p,
                json_each(p.payload,'$.source_records') source
                WHERE json_extract(p.payload,'$.automatic')=1
                  AND json_extract(p.payload,'$.status') IN ('applying','uncertain')
                  AND source.type='text'""")
            return {row[0] for row in rows}

    def marker_receipts(self, spreadsheet_id):
        with self.library.connect() as db:
            rows = db.execute("""SELECT payload FROM sheet_previews WHERE json_extract(payload,'$.spreadsheet_id')=?
                AND json_extract(payload,'$.status') IN ('applied','applied_changed')
                AND NOT EXISTS (SELECT 1 FROM json_each(sheet_previews.payload,'$.retired_markers')
                    WHERE value=sheet_previews.id) ORDER BY updated_at LIMIT 100""", (spreadsheet_id,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def preview_summaries(self):
        with self.library.connect() as db:
            rows = db.execute("""SELECT json_remove(payload,'$.requests','$.expectations','$.baseline','$.source_digest',
                '$.confirmed_markers','$.retired_markers') FROM sheet_previews ORDER BY updated_at DESC,id LIMIT 30""").fetchall()
        return [json.loads(row[0]) for row in rows]

    @contextmanager
    def status_cache(self, mrns):
        """Prefetch one consistent cohort snapshot, including file existence."""
        previous = getattr(self._status_cache, "value", None)
        if previous is not None:
            yield
            return
        selection = encoded(list(mrns))
        steps, records, documents, deletions, refs, assets = {}, {}, {}, {}, {}, {}
        with self.library.connect() as db:
            for row in db.execute("SELECT * FROM analysis_step_metadata WHERE mrn IN (SELECT value FROM json_each(?))", (selection,)):
                steps[(row["mrn"], row["key"])] = {**dict(row), "payload": json.loads(row["payload"]), "assessment": json.loads(row["assessment"])}
            for row in db.execute("SELECT id,mrn,updated_at FROM records WHERE mrn IN (SELECT value FROM json_each(?)) AND id NOT IN (SELECT record_id FROM pending_deletions)", (selection,)):
                records[row["id"]] = dict(row)
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "bot_documents" in tables:
                for row in db.execute("SELECT kind,id,updated_at FROM bot_documents WHERE kind IN ('visits','profile') AND id IN (SELECT value FROM json_each(?))", (selection,)):
                    documents[(row["kind"], row["id"])] = row["updated_at"]
            if "clinical_cache_deletions" in tables:
                for row in db.execute("SELECT * FROM clinical_cache_deletions WHERE mrn IN (SELECT value FROM json_each(?))", (selection,)):
                    deletions.setdefault(row["mrn"], []).append((row["category"], row["deleted_at"]))
            for row in db.execute("SELECT DISTINCT r.mrn,r.digest,a.mime FROM analysis_asset_refs r LEFT JOIN analysis_assets a ON a.digest=r.digest WHERE r.mrn IN (SELECT value FROM json_each(?))", (selection,)):
                refs.setdefault(row["mrn"], set()).add(row["digest"])
                sha = row["digest"]
                if sha not in assets:
                    exists = bool(re.fullmatch(r"[a-f0-9]{64}", sha) and (self.assets / sha).is_file())
                    assets[sha] = {"exists": exists, "mime": row["mime"]}
        self._status_cache.value = {"steps": steps, "records": records, "documents": documents,
                                    "deletions": deletions, "refs": refs, "assets": assets}
        try:
            yield
        finally:
            self._status_cache.value = None

    def record_exists(self, mrn, key):
        cache = getattr(self._status_cache, "value", None)
        if cache is not None:
            return cache["records"].get(key, {}).get("mrn") == mrn
        with self.library.connect() as db:
            return bool(db.execute("SELECT 1 FROM records WHERE id=? AND mrn=? AND id NOT IN (SELECT record_id FROM pending_deletions)", (key, mrn)).fetchone())

    def cleared(self, mrn):
        cache = getattr(self._status_cache, "value", None)
        if cache is not None:
            return bool(cache["deletions"].get(mrn))
        with self.library.connect() as db:
            return bool(db.execute("SELECT 1 FROM clinical_cache_deletions WHERE mrn=?", (mrn,)).fetchone())

    def step(self, mrn, key):
        cache = getattr(self._status_cache, "value", None)
        if cache is not None:
            return cache["steps"].get((mrn, key))
        with self.library.connect() as db:
            row = db.execute("SELECT * FROM analysis_steps WHERE mrn=? AND key=?", (mrn, key)).fetchone()
        if row:
            return {**dict(row), "payload": json.loads(row["payload"]), "assessment": json.loads(row["assessment"])}
        return None

    def steps_for(self, mrn, keys):
        """Read only the requested keys, preserving the cohort status snapshot."""
        keys = list(dict.fromkeys(keys))
        if not keys:
            return {}
        cache = getattr(self._status_cache, "value", None)
        if cache is not None:
            return {key: cache["steps"][mrn, key] for key in keys if (mrn, key) in cache["steps"]}
        with self.library.connect() as db:
            rows = db.execute("SELECT * FROM analysis_steps WHERE mrn=? AND key IN (SELECT value FROM json_each(?))",
                              (mrn, encoded(keys))).fetchall()
        return {row["key"]: {**dict(row), "payload": json.loads(row["payload"]),
                             "assessment": json.loads(row["assessment"])} for row in rows}

    def steps(self, mrn, kind=None):
        with self.library.connect() as db:
            rows = db.execute("SELECT * FROM analysis_steps WHERE mrn=?" + (" AND kind=?" if kind else ""),
                              (mrn, kind) if kind else (mrn,)).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"]), "assessment": json.loads(r["assessment"])} for r in rows]

    def patient_revision(self, mrn):
        """A local cache token, including SOAP edits/deletions outside analysis."""
        cache = getattr(self._status_cache, "value", None)
        if cache is not None:
            steps = sorted((key, row["saved_at"]) for (patient, key), row in cache["steps"].items() if patient == mrn)
            records = sorted((key, row["updated_at"]) for key, row in cache["records"].items() if row["mrn"] == mrn)
            visits = [(cache["documents"][("visits", mrn)],)] if ("visits", mrn) in cache["documents"] else []
            profile = [(cache["documents"][("profile", mrn)],)] if ("profile", mrn) in cache["documents"] else []
            cleared = sorted(cache["deletions"].get(mrn, []))
            files = [(sha, cache["assets"][sha]["exists"]) for sha in sorted(cache["refs"].get(mrn, []))]
            return digest([steps, records, visits, profile, cleared, files])
        with self.library.connect() as db:
            steps = [tuple(r) for r in db.execute(
                "SELECT key,saved_at FROM analysis_steps WHERE mrn=? ORDER BY key", (mrn,))]
            records = [tuple(r) for r in db.execute(
                "SELECT id,updated_at FROM records WHERE mrn=? "
                "AND id NOT IN (SELECT record_id FROM pending_deletions) ORDER BY id", (mrn,))]
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            visits = ([tuple(r) for r in db.execute(
                "SELECT updated_at FROM bot_documents WHERE kind='visits' AND id=?", (mrn,))]
                if "bot_documents" in tables else [])
            profile = ([tuple(r) for r in db.execute(
                "SELECT updated_at FROM bot_documents WHERE kind='profile' AND id=?", (mrn,))]
                if "bot_documents" in tables else [])
            cleared = ([tuple(r) for r in db.execute(
                "SELECT category,deleted_at FROM clinical_cache_deletions WHERE mrn=? ORDER BY category", (mrn,))]
                if "clinical_cache_deletions" in tables else [])
            files = [r[0] for r in db.execute(
                "SELECT DISTINCT digest FROM analysis_asset_refs WHERE mrn=? ORDER BY digest", (mrn,))]
        return digest([steps, records, visits, profile, cleared,
                       [(sha, bool(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{64}", sha)
                                   and (self.assets / sha).is_file())) for sha in files]])

    def raw_data(self, mrn):
        with self.library.connect() as db:
            versions = [dict(r) for r in db.execute(
                "SELECT key,digest,payload,saved_at FROM analysis_versions WHERE mrn=? ORDER BY key,saved_at", (mrn,))]
        for value in versions:
            value["payload"] = json.loads(value["payload"])
        return {"steps": self.steps(mrn), "versions": versions}

    def save_step(self, mrn, key, kind, payload, account, *, assessment=None, version=True):
        content, saved = encoded(payload), timestamp()
        with self.library.connect() as db:
            if version:
                db.execute("INSERT OR IGNORE INTO analysis_versions VALUES(?,?,?,?,?)",
                           (mrn, key, digest(payload), content, saved))
            db.execute("INSERT OR REPLACE INTO analysis_steps(mrn,key,kind,payload,saved_at,account,assessment) VALUES(?,?,?,?,?,?,?)",
                       (mrn, key, kind, content, saved, account, encoded(assessment or {})))
            if kind == "numeric":
                self._save_numeric_structure(db, mrn, key, payload, saved, account)

    @staticmethod
    def cataract_review_draft(row):
        return {"revision": row["revision"], **json.loads(row["draft"])}

    def cataract_pdf_review(self, mrn, source, document_id, sha, *, draft_only=False):
        columns = "capture_id,revision,draft" if draft_only else "*"
        with self.library.connect() as db:
            return db.execute(f"SELECT {columns} FROM cataract_pdf_review WHERE mrn=? AND source=? AND document_id=? AND digest=?",
                              (mrn, source, document_id, sha)).fetchone()

    def cataract_pdf_previous(self, mrn, source, document_id, slot):
        with self.library.connect() as db:
            return {row[0] for row in db.execute("SELECT digest FROM cataract_pdf_review "
                "WHERE mrn=? AND source=? AND document_id=? AND slot=?", (mrn, source, document_id, slot))}

    def save_cataract_pdf_capture(self, mrn, source, slot, capture_id, category, document):
        from .image_analysis import same_biometry_capture

        draft = {"confirmed": False, "edits": []}
        with self.library.batch() as db:
            if document.get("processor_key"):
                previous = self.cataract_pdf_review(mrn, source, document["id"], document["digest"])
                if previous and same_biometry_capture(json.loads(previous["document"]), document, category):
                    # New edit session, same immutable measurements. Invalidate
                    # stale browser windows without losing the latest draft.
                    draft = json.loads(previous["draft"])
            db.execute("""INSERT INTO cataract_pdf_review VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(mrn,source,document_id,digest) DO UPDATE SET
                slot=excluded.slot,capture_id=excluded.capture_id,category=excluded.category,
                document=excluded.document,draft=excluded.draft,revision=0,updated_at=excluded.updated_at""",
                (mrn, source, document["id"], document["digest"], slot, capture_id,
                 category, encoded(document), encoded(draft), 0, timestamp()))
        return {"revision": 0, **draft}

    def save_cataract_pdf_draft(self, mrn, source, document_id, sha, capture_id, revision, draft):
        key = (mrn, source, document_id, sha)
        with self.library.batch() as db:
            row = db.execute("SELECT capture_id,revision,draft FROM cataract_pdf_review "
                             "WHERE mrn=? AND source=? AND document_id=? AND digest=?", key).fetchone()
            if row is None or row["capture_id"] != capture_id:
                return {"state": "changed"}
            content, current = encoded(draft), row["revision"]
            if row["draft"] == content:
                return {"state": "saved", "saved_review": self.cataract_review_draft(row)}
            if revision != current:
                return {"state": "conflict", "saved_review": self.cataract_review_draft(row)}
            db.execute("UPDATE cataract_pdf_review SET draft=?,revision=?,updated_at=? "
                       "WHERE mrn=? AND source=? AND document_id=? AND digest=?",
                       (content, current + 1, timestamp(), *key))
            return {"state": "saved", "saved_review": {"revision": current + 1, **draft}}

    @staticmethod
    def _numeric_structure(key, payload, saved):
        from .analysis_numeric import extract_tables
        from .numeric_measurements import PARSER_VERSION, enrich_rows

        return {"source_key": key, "source_digest": digest(payload), "source_saved_at": saved,
                "parser_version": PARSER_VERSION,
                "rows": enrich_rows(extract_tables(payload, key, saved)) if isinstance(payload, dict) else []}

    def _save_numeric_structure(self, db, mrn, key, payload, saved, account):
        value = self._numeric_structure(key, payload, saved)
        db.execute("INSERT OR REPLACE INTO analysis_steps(mrn,key,kind,payload,saved_at,account) VALUES(?,?,?,?,?,?)",
                   (mrn, "numeric-structured:" + key, "numeric_structured", encoded(value), saved, account))
        return value

    def numeric_rows(self, step, *, persist=True):
        from .numeric_measurements import PARSER_VERSION

        key, mrn = step["key"], step["mrn"]
        projection = self.step(mrn, "numeric-structured:" + key)
        expected = digest(step["payload"])
        if (projection and projection["payload"].get("source_digest") == expected
                and projection["payload"].get("parser_version") == PARSER_VERSION):
            return projection["payload"]["rows"]
        value = self._numeric_structure(key, step["payload"], step["saved_at"])
        if persist:
            with self.library.connect() as db:
                current = db.execute("SELECT payload FROM analysis_steps WHERE mrn=? AND key=?", (mrn, key)).fetchone()
                # A concurrent refresh/deletion must never restore a stale projection.
                if current and digest(json.loads(current[0])) == expected:
                    db.execute("INSERT OR REPLACE INTO analysis_steps(mrn,key,kind,payload,saved_at,account) VALUES(?,?,?,?,?,?)",
                               (mrn, "numeric-structured:" + key, "numeric_structured", encoded(value),
                                step["saved_at"], step["account"]))
        return value["rows"]

    def save_asset(self, mrn, key, asset, account, *, repair=False):
        content = asset.content
        if not content:
            raise ValueError("附件內容為空。")
        # Only serve validated raster/PDF bytes, never active HTML from an endpoint.
        if content.startswith(b"%PDF-"):
            mime = "application/pdf"
        elif content.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif content.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif content.startswith((b"GIF87a", b"GIF89a")):
            mime = "image/gif"
        else:
            raise ValueError("附件不是可辨識的 PDF 或影像。")
        sha = hashlib.sha256(content).hexdigest()
        path = self.assets / sha
        if repair or not path.exists():
            temporary = self.assets / (sha + "." + uuid.uuid4().hex + ".tmp")
            try:
                with temporary.open("xb") as file:
                    file.write(content)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temporary, path)
            except OSError as exc:
                raise StorageError("無法保存附件，已停止抓取。") from exc
            finally:
                temporary.unlink(missing_ok=True)
        value = {"digest": sha, "mime": mime, "size": len(content)}
        with self.library.connect() as db:
            db.execute("INSERT OR IGNORE INTO analysis_assets VALUES(?,?,?)", (sha, mime, len(content)))
            db.execute("INSERT OR IGNORE INTO analysis_asset_refs VALUES(?,?,?)", (mrn, key, sha))
        self.save_step(mrn, key, "asset", value, account)
        return value

    def asset(self, sha):
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
            raise ValueError("附件代碼不正確。")
        cache = getattr(self._status_cache, "value", None)
        if cache is not None:
            value = cache["assets"].get(sha)
            if value and value["exists"] and value["mime"]:
                return self.assets / sha, value["mime"]
            raise ValueError("附件已刪除或尚未取得。")
        with self.library.connect() as db:
            row = db.execute("""SELECT * FROM analysis_assets WHERE digest=?
                AND EXISTS(SELECT 1 FROM analysis_asset_refs WHERE digest=?)""", (sha, sha)).fetchone()
        path = self.assets / sha
        if row is None or not path.is_file():
            raise ValueError("附件已刪除或尚未取得。")
        return path, row["mime"]

    def records(self, mrn, *, include_updated=False):
        with self.library.connect() as db:
            rows = db.execute("""SELECT payload,updated_at FROM records
                WHERE mrn=? AND id NOT IN (SELECT record_id FROM pending_deletions)
                ORDER BY day DESC,updated_at DESC""", (mrn,))
            records = []
            for payload, updated_at in rows:
                record = json.loads(payload)
                if include_updated:
                    record["updated_at"] = updated_at
                records.append(record)
            return records

    def invalidate_previews(self, mrns):
        selected = set(mrns)
        with self.library.connect() as db:
            for row in db.execute("SELECT id,payload FROM sheet_previews").fetchall():
                payload = json.loads(row["payload"])
                if selected.intersection(payload.get("mrns", [])):
                    db.execute("DELETE FROM sheet_previews WHERE id=?", (row["id"],))

    def delete_patients(self, mrns):
        self.invalidate_previews(mrns)
        with self.library.connect() as db:
            for mrn in mrns:
                for table in ("analysis_steps", "analysis_versions", "analysis_asset_refs"):
                    db.execute(f"DELETE FROM {table} WHERE mrn=?", (mrn,))
            # Remove derived per-patient progress/errors, including historical runs.
            for row in db.execute("SELECT id,payload FROM analysis_runs").fetchall():
                value = json.loads(row["payload"])
                value["issues"] = [v for v in value.get("issues", []) if v.get("mrn") not in mrns]
                value["members"] = [v for v in value.get("members", []) if v["mrn"] not in mrns]
                value["message"] = "資料已手動刪除；其餘已保存資料保留。"
                db.execute("UPDATE analysis_runs SET payload=? WHERE id=?", (encoded(value), row["id"]))
            unused = [r[0] for r in db.execute("""SELECT digest FROM analysis_assets
                WHERE digest NOT IN (SELECT digest FROM analysis_asset_refs)""")]
            db.execute("DELETE FROM analysis_assets WHERE digest NOT IN (SELECT digest FROM analysis_asset_refs)")
        for sha in unused:
            (self.assets / sha).unlink(missing_ok=True)
        return {"ok": True, "patients": len(mrns), "attachments": len(unused)}
