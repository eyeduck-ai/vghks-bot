"""Account-local clinical cache inventory and deliberate, previewed deletion."""
from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from datetime import date

from .demographics import without_profile_contacts
from .library import encoded
from .patient_handoff import purge_sources
from .settings import timestamp

CATEGORIES = {
    "numeric": "數值", "orders": "醫囑", "scans": "掃描", "visits": "就診索引",
    "profile": "基本資料", "registrations": "掛號紀錄", "analysis": "進階工具資料",
}
DEPENDENTS = {"numeric", "orders", "scans", "analysis"}
ANALYSIS_MEMBER_TABLES = ("analysis_cohorts", "analysis_runs")


def step_category(key, kind=""):
    if key.startswith(("scan-", "scans-")) or kind == "scan_index":
        return "scans"
    if key.startswith("numeric-") or kind == "numeric":
        return "numeric"
    if key == "visits" or kind == "visits":
        return "visits"
    if key.startswith(("orders-", "history-order:", "history-order-text:", "collected-order:", "history-asset:",
                       "get_order_", "get_pacs_", "download_")) or kind in {
        "order", "order_index", "order_report", "report", "asset"
    }:
        return "orders"
    return "analysis"


def biometry_sources(requested, categories):
    return {"orders", "scans"} if "analysis" in requested else categories & {"orders", "scans"}


def profile_copies(db, mrns):
    """Find private profile fields duplicated into older workbench snapshots."""
    selected, known, documents, items = set(mrns), set(), [], []
    packed = json.dumps(sorted(selected))
    removed_inputs = {}
    for row in db.execute("SELECT i.task_id,i.key,i.payload,json_extract(d.payload,'$.kind') AS kind "
        "FROM bot_task_items i JOIN bot_documents d ON d.kind='task' AND d.id=i.task_id "
        "WHERE json_extract(i.payload,'$.mrn') IN (SELECT value FROM json_each(?)) "
        "AND json_extract(d.payload,'$.kind') IN ('review','resolve','profile') ORDER BY i.task_id,i.key", (packed,)):
        value = json.loads(row["payload"])
        mrn = value["mrn"]
        known.add(mrn)
        if row["kind"] == "review":
            updated = without_profile_contacts(value)
        elif value.get("status") == "resolved":
            updated = {"status": "deleted", "mrn": mrn}
            if row["kind"] == "resolve" and row["key"] != mrn:
                removed_inputs.setdefault(row["task_id"], set()).add(row["key"])
                updated = None  # The item key itself can contain the national ID.
        else:
            continue
        if value != updated:
            items.append((dict(row), updated))
    members_selected = ("EXISTS (SELECT 1 FROM json_each(payload,'$.members') WHERE json_extract(value,'$.mrn') "
                        "IN (SELECT value FROM json_each(:mrns)))")
    sources = ["SELECT kind,id,payload FROM bot_documents WHERE "
               "((kind='set' OR kind='task' AND json_extract(payload,'$.kind')='review') AND " + members_selected + ") "
               "OR (kind='task' AND id IN (SELECT value FROM json_each(:resolve_tasks)))"]
    sources.extend(f"SELECT '{table}' AS kind,id,payload FROM {table} WHERE " + members_selected
                   for table in ANALYSIS_MEMBER_TABLES)
    for row in db.execute(" UNION ALL ".join(sources) + " ORDER BY kind,id",
                          {"mrns": packed, "resolve_tasks": json.dumps(list(removed_inputs))}):
        value = json.loads(row["payload"])
        if row["kind"] == "task" and (inputs := removed_inputs.get(row["id"])):
            updated = {**value, **{field: [item for item in value[field] if item not in inputs]
                                  for field in ("identifiers", "retry_only") if field in value}}
        else:
            members = value["members"]
            known.update(member["mrn"] for member in members if member["mrn"] in selected)
            updated = {**value, "members": [without_profile_contacts(member) if member["mrn"] in selected else member
                                             for member in members]}
        if value != updated:
            documents.append((dict(row), updated))
    return known, documents, items


class LibraryData:
    def __init__(self, app):
        self.app = app
        with self.library.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS clinical_cache_deletions "
                       "(mrn TEXT, category TEXT, deleted_at TEXT, PRIMARY KEY(mrn,category))")

    @property
    def library(self):
        return self.app.store.library

    def cleared(self, mrn, *, category=None, since=""):
        with self.library.connect() as db:
            return bool(db.execute("SELECT 1 FROM clinical_cache_deletions WHERE mrn=? AND deleted_at>=? "
                                   "AND (? IS NULL OR category=?)", (mrn, since, category, category)).fetchone())

    def soap_cleared(self, ids, mrns):
        resources = getattr(self.app, "resources", None)
        with resources.invalidation(mrns, {"soap"}) if resources else nullcontext(), self.library.connect() as db:
            purge_sources(db, record_ids=ids)
            keys = [(row["mrn"], row["key"]) for row in db.execute("SELECT mrn,key FROM analysis_steps WHERE kind='cataract_soap' "
                    "AND json_extract(payload,'$.record_id') IN (SELECT value FROM json_each(?))", (json.dumps(ids),))]
            for table in ("analysis_steps", "analysis_versions"):
                db.executemany(f"DELETE FROM {table} WHERE mrn=? AND key=?", keys)
            db.executemany("INSERT OR REPLACE INTO clinical_cache_deletions VALUES(?,?,?)",
                           [(mrn, "soap", timestamp()) for mrn in mrns])

    def _snapshot(self, mrns, list_keys):
        packed = json.dumps(mrns)
        where = "mrn IN (SELECT value FROM json_each(?))"
        with self.library.read_snapshot() as db:
            steps = [dict(row) for row in db.execute("SELECT * FROM analysis_steps WHERE " + where, (packed,))]
            versions = [dict(row) for row in db.execute("SELECT * FROM analysis_versions WHERE " + where, (packed,))]
            # Other patients' references matter only when they share a selected
            # attachment. Include those references in the deletion fingerprint.
            refs = [dict(row) for row in db.execute("SELECT * FROM analysis_asset_refs WHERE digest IN "
                "(SELECT digest FROM analysis_asset_refs WHERE " + where + ") ORDER BY mrn,key,digest", (packed,))]
            digests = json.dumps(list({row["digest"] for row in refs}))
            assets = {row["digest"]: dict(row) for row in db.execute("SELECT * FROM analysis_assets "
                "WHERE digest IN (SELECT value FROM json_each(?))", (digests,))}
            lists = [dict(row) for row in db.execute("SELECT * FROM list_cache WHERE (account,day) IN "
                "(SELECT json_extract(value,'$.account'),json_extract(value,'$.day') FROM json_each(?))", (json.dumps(list_keys),))]
            records = [dict(row) for row in db.execute("SELECT DISTINCT mrn FROM records WHERE " + where, (packed,))]
            reviews = [dict(row) for row in db.execute(
                "SELECT mrn,source,document_id,digest,capture_id,revision FROM cataract_pdf_review WHERE "
                + where + " ORDER BY mrn,source,document_id,digest", (packed,))]
            has_documents = db.execute("SELECT 1 FROM sqlite_master WHERE name='bot_documents'").fetchone()
            documents = [dict(row) for row in db.execute("SELECT * FROM bot_documents WHERE kind IN "
                "('profile','registrations','visits','numeric') AND coalesce(nullif(json_extract(payload,'$.mrn'),''),id) "
                "IN (SELECT value FROM json_each(?)) ORDER BY kind,id", (packed,))] if has_documents else []
        return steps, versions, refs, assets, lists, records, documents, reviews

    def read(self, values):
        from .library_inventory import read

        return read(self, values)

    def preview(self, values):
        mrns, selected = values.get("mrns", []), values.get("categories", [])
        list_keys = values.get("lists", [])
        if not isinstance(mrns, list) or len(mrns) > 1000 or any(not isinstance(m, str) for m in mrns):
            raise ValueError("請選擇此帳號的病人。")
        if not isinstance(selected, list) or len(selected) > len(CATEGORIES) or any(
                not isinstance(c, str) or c not in CATEGORIES for c in selected):
            raise ValueError("資料類型不正確。")
        if not isinstance(list_keys, list) or len(list_keys) > 1000:
            raise ValueError("請選擇門診掛號清單。")
        if bool(mrns) == bool(list_keys) or mrns and not selected:
            raise ValueError("請選擇病人與資料類型，或門診掛號清單。")
        if any(not isinstance(row, dict) or not isinstance(row.get("account"), str)
               or not isinstance(row.get("day"), str) for row in list_keys):
            raise ValueError("請選擇門診掛號清單。")
        steps, versions, refs, assets, lists, records, documents, reviews = self._snapshot(mrns, list_keys)
        known = {row["mrn"] for row in steps + versions + refs + records + reviews}
        known.update(json.loads(row["payload"]).get("mrn") or row["id"] for row in documents)
        copies = []
        if "profile" in selected and getattr(self.app, "review", None):
            with self.library.read_snapshot() as db:
                copy_mrns, copy_documents, copy_items = profile_copies(db, mrns)
            known.update(copy_mrns)
            copies = [row for row, _ in copy_documents + copy_items]
        if not set(mrns).issubset(known):
            raise ValueError("病人不存在於此帳號的本機資料。")
        categories = set(selected)
        if "visits" in categories:
            categories.update(DEPENDENTS)
        if categories & {"numeric", "orders", "scans"}:
            categories.add("analysis")
        kinds = {(row["mrn"], row["key"]): row["kind"] for row in steps}
        keys = {(row["mrn"], row["key"]) for row in steps + versions + refs
                if row["mrn"] in mrns and step_category(row["key"], kinds.get((row["mrn"], row["key"]), "")) in categories}
        removed_steps = [row for row in steps if (row["mrn"], row["key"]) in keys]
        removed_versions = [row for row in versions if (row["mrn"], row["key"]) in keys]
        sources = biometry_sources(selected, categories)
        removed_reviews = [row for row in reviews if row["source"] in sources]
        removed_documents = []
        for row in documents:
            raw = json.loads(row["payload"])
            mrn = raw.get("mrn") or row["id"]
            if mrn in mrns and row["kind"] in categories & {"numeric", "visits", "profile", "registrations"}:
                removed_documents.append(row)
        keep_refs = [row for row in refs if (row["mrn"], row["key"]) not in keys]
        live = {row["digest"] for row in keep_refs}
        freed = {row["digest"] for row in refs if (row["mrn"], row["key"]) in keys} - live
        allowed_lists = {(row["account"], row["day"]): row for row in lists}
        picked_lists = []
        for row in list_keys:
            if not isinstance(row, dict) or not isinstance(row.get("account"), str) or not isinstance(row.get("day"), str) or (row["account"], row["day"]) not in allowed_lists:
                raise ValueError("門診清單不存在於此帳號。")
            date.fromisoformat(row["day"])
            picked_lists.append(allowed_lists[(row["account"], row["day"])])
        fingerprint = hashlib.sha256(encoded([str(self.library.path), sorted(set(mrns)), sorted(set(selected)),
                                             sorted(categories), sorted(keys), removed_steps, removed_versions,
                                             removed_documents, refs, picked_lists, copies, removed_reviews]).encode()).hexdigest()
        return {"mrns": sorted(set(mrns)), "categories": sorted(categories),
                "requested_categories": sorted(set(selected)), "cascaded": sorted(categories - set(selected)),
                "records": (sum(row["kind"] != "numeric_structured" for row in removed_steps)
                            + len(removed_documents) + len(copies) + len(removed_reviews)),
                "versions": len(removed_versions),
                "attachments": len(freed), "attachment_bytes": sum(assets.get(sha, {}).get("size", 0) for sha in freed),
                "lists": [{"account": row["account"], "day": row["day"]} for row in picked_lists],
                "fingerprint": fingerprint}

    def delete(self, values, *, compatibility=False):
        from .jobs import BusyError

        review = getattr(self.app, "review", None)
        with self.app.lock, review.lock if review else nullcontext():
            self.app._available()
            if getattr(getattr(self.app, "root", None), "read_only", False):
                raise ValueError("目前是唯讀檢閱，無法清除資料。")
            if not self.app.idle.is_set() or self.app.analysis.sheet_busy or review and review.foreground:
                raise BusyError("請先等待或暫停此帳號的任務，再清除資料。")
            preview = self.preview(values)
            if not compatibility and values.get("fingerprint") != preview["fingerprint"]:
                raise ValueError("資料已變更，請重新預覽清除範圍。")
            selected = set(preview["mrns"])
            categories = set(preview["categories"])
            self.app.store.purge_index_copies(selected if "visits" in categories else [], preview["lists"])
            self.app.analysis.store.invalidate_previews(selected)
            resources = getattr(self.app, "resources", None)
            with resources.invalidation(selected, categories) if resources else nullcontext(), self.library.connect() as db:
                sources = biometry_sources(preview["requested_categories"], categories)
                self.app.analysis.biometry.invalidate(mrns=selected, sources=sources)
                if "analysis" in categories:
                    if hasattr(self.app, "glaucoma_capture"):
                        self.app.glaucoma_capture.invalidate(mrns=selected)
                    purge_sources(db, mrns=selected)
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='surgery_drafts'").fetchone():
                        db.execute("DELETE FROM surgery_drafts WHERE json_extract(payload,'$.fields.mrn') "
                                   "IN (SELECT value FROM json_each(?))", (json.dumps(sorted(selected)),))
                packed = json.dumps(sorted(selected))
                scope = "mrn IN (SELECT value FROM json_each(?))"
                if sources:
                    db.execute("DELETE FROM cataract_pdf_review WHERE " + scope +
                               " AND source IN (SELECT value FROM json_each(?))", (packed, json.dumps(sorted(sources))))
                keys = [(row["mrn"], row["key"]) for row in db.execute("SELECT * FROM analysis_steps WHERE " + scope, (packed,))
                        if row["mrn"] in selected and step_category(row["key"], row["kind"]) in categories]
                known_kinds = {(row["mrn"], row["key"]): row["kind"] for row in db.execute("SELECT * FROM analysis_steps WHERE " + scope, (packed,))}
                for table in ("analysis_versions", "analysis_asset_refs"):
                    keys.extend((row["mrn"], row["key"]) for row in db.execute(f"SELECT * FROM {table} WHERE " + scope, (packed,))
                                if row["mrn"] in selected and step_category(row["key"], known_kinds.get((row["mrn"], row["key"]), "")) in categories)
                for table in ("analysis_steps", "analysis_versions", "analysis_asset_refs"):
                    db.executemany(f"DELETE FROM {table} WHERE mrn=? AND key=?", sorted(set(keys)))
                db.executemany("INSERT OR REPLACE INTO clinical_cache_deletions VALUES(?,?,?)",
                               [(mrn, category, timestamp()) for mrn in selected for category in categories])
                if review:
                    if "profile" in categories:
                        _, copy_documents, copy_items = profile_copies(db, selected)
                        db.executemany("UPDATE bot_documents SET payload=? WHERE kind=? AND id=?",
                                       [(encoded(value), row["kind"], row["id"]) for row, value in copy_documents
                                        if row["kind"] not in ANALYSIS_MEMBER_TABLES])
                        for table in ANALYSIS_MEMBER_TABLES:
                            db.executemany(f"UPDATE {table} SET payload=? WHERE id=?",
                                           [(encoded(value), row["id"]) for row, value in copy_documents if row["kind"] == table])
                        db.executemany("UPDATE bot_task_items SET payload=? WHERE task_id=? AND key=?",
                                       [(encoded(value), row["task_id"], row["key"]) for row, value in copy_items if value is not None])
                        db.executemany("DELETE FROM bot_task_items WHERE task_id=? AND key=?",
                                       [(row["task_id"], row["key"]) for row, value in copy_items if value is None])
                    for row in db.execute("SELECT * FROM bot_documents WHERE kind IN ('profile','registrations','visits','numeric','task') "
                        "AND coalesce(nullif(json_extract(payload,'$.mrn'),''),id) IN (SELECT value FROM json_each(?))", (packed,)).fetchall():
                        raw = json.loads(row["payload"])
                        mrn = raw.get("mrn") or row["id"]
                        if mrn in selected and row["kind"] in categories & {"numeric", "visits", "profile", "registrations"}:
                            db.execute("DELETE FROM bot_documents WHERE kind=? AND id=?", (row["kind"], row["id"]))
                        elif row["kind"] == "task" and raw.get("mrn") in selected:
                            resource = raw.get("resource", "")
                            kind = raw.get("kind", "")
                            category = {"profile": "profile", "resolve": "profile", "numeric": "numeric",
                                        "registrations": "registrations"}.get(kind) or (
                                "scans" if "scan" in resource else "numeric" if "numeric" in resource else
                                "orders" if "order" in resource else "visits" if resource in {"visits", "visit_soap"} else "")
                            if category in categories:
                                db.execute("UPDATE bot_task_items SET payload=? WHERE task_id=?",
                                           (encoded({"status": "deleted", "mrn": mrn, "message": "本機資料已清除"}), row["id"]))
                db.executemany("DELETE FROM list_cache WHERE account=? AND day=?",
                               [(row["account"], row["day"]) for row in preview["lists"]])
            self.app.analysis.store.prune_assets()
            return {"ok": True, **preview, "patients": len(selected), "deleted": len(preview["lists"])}
