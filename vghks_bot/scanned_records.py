"""Account-scoped, cache-first access to the complete PRQ scan index."""
from __future__ import annotations

from datetime import date

from vghks_sdk import AuthenticationError, VisitCase
from vghks_sdk.models import PdfAttachmentRef

from .analysis_fetch import clean, model
from .analysis_store import digest
from .bot_store import fresh
from .connection_state import should_pause
from .ophthalmic_orders import is_eye_visit
from .scanner import Cancelled, safe_failure
from .storage import StorageError
from .tool_policy import CACHE


def scan_id(ref):
    return digest([ref.mrn, ref.file_path])


def reuse_pdf(resources, mrn, ref, *, for_scan=False, dedicated=None):
    """Link an already verified PDF into the requesting category, without copying its bytes.

    Callers must have checked the original reference against the patient's own
    scan index or verified visit aliases. Never match by filename or SHA alone.
    """
    from .clinical_resources import _intact

    if not isinstance(ref, PdfAttachmentRef):
        raise ValueError("掃描 PDF 參照不正確。")
    store, account = resources.app.analysis.store, resources.app.username
    scan = "scan-asset:" + scan_id(ref)
    order = "download_pdf:" + digest(clean(ref))
    order_keys = (order, "history-asset:" + order)
    sources, targets = (order_keys, (scan,)) if for_scan else ((scan,), order_keys)

    def candidate(db):
        entries = store.steps_for(mrn, (*targets, *sources))
        if any(key in entries for key in targets):
            return None
        for entry in sorted(entries.values(), key=lambda row: row["saved_at"], reverse=True):
            value, assessment = entry["payload"], entry["assessment"]
            if (entry["kind"] != "asset" or entry["account"] != account
                    or assessment.get("complete") is False or assessment.get("issues")
                    or not isinstance(value, dict) or value.get("mime") != "application/pdf"):
                continue
            sha, size = value.get("digest"), value.get("size")
            if not isinstance(sha, str) or not isinstance(size, int) or size <= 0:
                continue
            # The order and history descriptors share one owner reference.
            owned = db.execute("SELECT 1 FROM analysis_asset_refs r JOIN analysis_assets a USING(digest) "
                               "WHERE r.mrn=? AND r.key IN (?,?) AND r.digest=? AND a.mime=? AND a.size=?",
                               (mrn, sources[0], sources[-1], sha, value["mime"], size)).fetchone()
            if owned:
                return {"digest": sha, "mime": value["mime"], "size": size}
        return None

    with resources.condition:
        if dedicated is not None:
            if dedicated.owner is not resources or dedicated.mrn != mrn:
                raise ValueError("專屬連線的帳號或病人不符。")
            dedicated.check()
        epochs = tuple(resources._epoch(mrn, kind) for kind in ("scans", "orders"))
    with store.library.read_snapshot() as db:
        value = candidate(db)
        if not value:
            return
        try:
            path, _ = store.asset(value["digest"])
        except ValueError:
            return
    # Do not hold the account's transaction or resource registry while hashing.
    if not _intact(path, value["digest"], value["size"]):
        return
    with resources.condition:
        if dedicated is not None:
            dedicated.check()
        if resources.closed or epochs != tuple(resources._epoch(mrn, kind) for kind in ("scans", "orders")):
            raise Cancelled()
        with store.library.batch() as db:
            if candidate(db) != value:
                return
            db.execute("INSERT OR IGNORE INTO analysis_asset_refs VALUES(?,?,?)", (mrn, targets[0], value["digest"]))
            for key in targets:
                store.save_step(mrn, key, "asset", value, account)


class ScanArchive:
    def __init__(self, app):
        self.app = app
        self.store = app.analysis.store

    def _visits(self, mrn):
        review = getattr(self.app, "review", None)
        if review:
            saved = review.db.get("visits", mrn, required=False)
            if saved:
                return saved["cases"]
        saved = self.store.step(mrn, "visits")
        return saved["payload"] if saved else None

    def _eye_cases(self, mrn, *, visits=None):
        if visits is None:
            visits = self._visits(mrn)
        cases = []
        for raw in visits or []:
            case = model(VisitCase, raw)
            if case.patient_mrn != mrn:
                raise ValueError("掃描病歷的就診索引與病人不符。")
            if case.case_type == "O" and is_eye_visit(raw):
                cases.append(case)
        return sorted({case.identity: case for case in cases}.values(),
                      key=lambda case: (case.visit_date.isoformat() if case.visit_date else "", case.identity), reverse=True)

    def case(self, mrn, reference):
        if not isinstance(reference, str) or len(reference) != 24:
            raise ValueError("掃描病歷就診代碼不正確。")
        from .review import case_key

        for raw in self._visits(mrn) or []:
            case = model(VisitCase, raw)
            if case.patient_mrn == mrn and case_key(case) == reference and case.case_type == "O":
                return case
        raise ValueError("就診不在已核對的病人索引。")

    @staticmethod
    def _refs(records, source_mrn):
        refs = []
        for raw in records:
            ref = model(PdfAttachmentRef, raw["pdf_ref"] if "pdf_ref" in raw else raw)
            if ref.mrn != source_mrn:
                raise ValueError("掃描 PDF 參照的病歷號不符。")
            refs.append(ref)
        return tuple(dict.fromkeys(refs))

    def _case_refs(self, mrn, case, *, verify_visit=False):
        key = "scans-case:" + digest(case.identity)
        step = self.store.step(mrn, key)
        if step:
            if verify_visit and (step["kind"] != "scan_index" or step["account"] != self.app.username
                                 or step["assessment"].get("complete") is False or step["assessment"].get("issues")):
                raise ValueError("無法核對單次掃描病歷來源。")
            return self._refs(step["payload"], case.mrn)
        from .review import case_key

        saved = self.app.store.library.get_record(case_key(case), include_versions=False)
        structure = saved.get("soap_structure") if saved and saved.get("mrn") == mrn else None
        if isinstance(structure, dict) and isinstance(structure.get("scanned_pdf_refs"), list):
            if verify_visit and not self.app.resources.cached_soap_record(
                    saved, mrn, case, allow_stale=True, allow_partial=True):
                return None
            return self._refs(structure["scanned_pdf_refs"], case.mrn)
        return None

    def case_data(self, mrn, reference):
        case = self.case(mrn, reference)
        if self.app.eye_offline:
            from .eye_scans import catalog

            return catalog(self, mrn, case=case)[0]
        refs = self._case_refs(mrn, case)
        try:
            history, _ = self._history_refs(mrn)
        except (ValueError, TypeError, KeyError):
            history = None
        by_ref = {scan_id(ref): row for row, ref in history or []}
        return ({"case": {"date": case.visit_date.isoformat() if case.visit_date else "",
                          "section": case.section_name, "case_no": case.case_no},
                 "scans": [self._public(key, self._asset(mrn, key), by_ref.get(key), case)
                           for key in dict.fromkeys(scan_id(ref) for ref in refs)]}
                if refs is not None else None)

    def _history_refs(self, mrn):
        step = self.store.step(mrn, "scans-history")
        if not step:
            return None, False
        if step["kind"] != "scan_index" or step["account"] != self.app.username:
            raise ValueError("歷年掃描索引與帳號不符。")
        payload = step["payload"]
        upgraded = isinstance(payload, dict) and payload.get("schema") == 2
        records = payload.get("records") if upgraded else payload
        if not isinstance(records, list):
            raise ValueError("歷年掃描索引格式不正確。")
        rows = []
        for raw in records:
            rows.append((raw, self._validate_history_record(raw, mrn)))
        return rows, upgraded

    @staticmethod
    def _validate_history_record(raw, mrn):
        if not isinstance(raw, dict) or not isinstance(raw.get("pdf_ref"), dict):
            raise ValueError("歷年掃描索引項目不正確。")
        ref = model(PdfAttachmentRef, raw["pdf_ref"])
        if ref.mrn != mrn:
            raise ValueError("歷年掃描索引的病歷號不符。")
        for key in ("record_type", "category_label", "section_label", "record_date"):
            if raw.get(key) is not None and not isinstance(raw[key], str):
                raise ValueError("歷年掃描類別或日期格式不正確。")
        if raw.get("record_date"):
            date.fromisoformat(raw["record_date"])
        return ref

    def _asset_entry(self, mrn, identifier):
        key = "scan-asset:" + identifier
        with self.store.library.read_snapshot() as db:
            step = self.store.step(mrn, key)
            if (not step or step["account"] != self.app.username or step["kind"] != "asset"
                    or step["assessment"].get("complete") is False or step["assessment"].get("issues")):
                return None
            try:
                asset = step["payload"]
                path, mime = self.store.asset(asset["digest"])
                if (not path.is_symlink() and mime == asset["mime"] and db.execute(
                        "SELECT 1 FROM analysis_asset_refs WHERE mrn=? AND key=? AND digest=?",
                        (mrn, key, asset["digest"])).fetchone()):
                    return step
            except (KeyError, TypeError, ValueError):
                pass
        return None

    def _asset(self, mrn, identifier):
        entry = self._asset_entry(mrn, identifier)
        return entry["payload"] if entry else None

    @staticmethod
    def _public(identifier, asset, record=None, case=None):
        record = record or {}
        return {"id": identifier, "record_type": record.get("record_type") or "",
                "category_label": record.get("category_label") or "",
                "section_label": record.get("section_label") or "",
                "date": record.get("record_date") or (case.visit_date.isoformat() if case and case.visit_date else ""),
                "section": case.section_name if case else "", "case_no": case.case_no if case else "",
                "asset": asset}

    @staticmethod
    def _is_eye(row):
        if row["section_label"] not in {"", "病歷類別"} or not row["category_label"]:
            return False
        return tuple(part.strip() for part in row["category_label"].split("-"))[:3] == (
            "門診", "記錄", "眼科紀錄")

    def history_data(self, mrn, *, eye_only=False):
        return self.history_catalog(mrn, eye_only=eye_only)[0]

    def history_catalog(self, mrn, *, eye_cases=None, eye_only=False):
        """Read the public history and its verified references in one pass."""
        if self.app.eye_offline:
            from .eye_scans import catalog

            return catalog(self, mrn, eye_only=eye_only)
        cache_error = False
        try:
            history, upgraded = self._history_refs(mrn)
        except (ValueError, TypeError, KeyError):
            history, upgraded, cache_error = None, False, True
        link_error = False
        visits = None
        if eye_cases is not None:
            from .review import case_key

            cases = eye_cases
            if any(case.patient_mrn != mrn or case.case_type != "O" or not is_eye_visit(
                    {"section_code": case.section_code, "section_name": case.section_name}) for case in cases):
                raise ValueError("掃描病歷的就診索引與病人不符。")
        else:
            try:
                visits = self._visits(mrn)
                cases = self._eye_cases(mrn, visits=visits or [])
            except (ValueError, TypeError, KeyError):
                cases, link_error = [], True
        encounters = {}
        links, checked = {}, 0
        for case in cases:
            try:
                refs = self._case_refs(mrn, case, verify_visit=eye_cases is not None)
            except (ValueError, TypeError, KeyError):
                link_error = True
                continue
            if refs is None:
                continue
            checked += 1
            for ref in refs:
                links.setdefault(scan_id(ref), (ref, case))
                if eye_cases is not None:
                    encounters.setdefault(scan_id(ref), []).append(case_key(case))
        eye, pending, other, records, seen = [], [], [], [], set()
        references, assets = {}, {}
        for raw, ref in history or []:
            identifier = scan_id(ref)
            linked = links.get(identifier)
            if identifier not in references:
                references[identifier] = ref
                assets[identifier] = self._asset(mrn, identifier) if eye_cases is None else None
            row = self._public(identifier, assets[identifier], raw, linked[1] if linked else None)
            key = (identifier, row["section_label"], row["category_label"], row["date"], row["record_type"])
            if key in seen:
                continue
            seen.add(key)
            row["eye"] = self._is_eye(row) or (not row["category_label"] and bool(linked))
            records.append(row)
            (eye if row["eye"]
             else other if row["category_label"] else pending).append(row)
        for identifier, (ref, case) in links.items():
            if identifier not in references:
                references[identifier] = ref
                asset = self._asset(mrn, identifier) if eye_cases is None else None
                row = self._public(identifier, asset, case=case)
                row["eye"] = True
                records.append(row)
                eye.append(row)
        for group in (records, eye, pending, other):
            group.sort(key=lambda row: (row["date"], row["id"]), reverse=True)
        categories = {}
        for row in records:
            if not row["category_label"]:
                continue
            key = (row["section_label"], row["category_label"])
            categories[key] = categories.get(key, 0) + 1
        if eye_cases is not None:
            for row in eye:
                row["cases"] = encounters.get(row["id"], [])
        visits_loaded = not link_error and (visits is not None or eye_cases is not None)
        return {"records": records, "scans": eye, "other_history": other,
                "unclassified": pending,
                "categories": [{"section_label": section, "category_label": label, "count": count}
                               for (section, label), count in categories.items()],
                "eye_case_count": len(cases), "checked_case_count": checked,
                "index_loaded": history is not None, "history_loaded": upgraded,
                "cache_error": cache_error, "link_error": link_error,
                "visits_loaded": visits_loaded,
                "complete": upgraded,
                "links_complete": visits_loaded and checked == len(cases)}, references

    def acquire_index(self, mrn, *, force=False, recent=False, readiness=None):
        """An explicit refresh and a background chart batch share PRQ scheduling."""
        if self.app.eye_offline:
            raise ValueError("離線測試資料庫無法補查掃描病歷。")

        def load():
            step = self.store.step(mrn, "scans-history")
            if (not step or recent and not fresh(step["saved_at"], CACHE.today_seconds)
                    or step["assessment"].get("complete") is False or step["assessment"].get("issues")):
                return None
            try:
                _, upgraded = self._history_refs(mrn)
            except (ValueError, TypeError, KeyError):
                return None
            return (step["payload"], step["saved_at"]) if upgraded else None

        def fetch():
            with self.app.sdk_factory(self.app.settings) as sdk:
                if readiness:
                    readiness.ensure(sdk, "prq")
                history = sdk.records.get_upload_history(mrn)
            if history.mrn != mrn:
                raise ValueError("歷年掃描索引病人不符。")
            rows = clean(history.scanned_records)
            for row in rows:
                self._validate_history_record(row, mrn)
            return {"schema": 2, "records": rows}

        def save(value, saved, _assessment):
            self.store.save_step(mrn, "scans-history", "scan_index", value, self.app.username)
            return value, saved

        return self.app.resources.acquire(("scan_index",), mrn, "scans", load=load, fetch=fetch, save=save, force=force)

    def index(self, mrn, *, force=False):
        issues = []
        try:
            self.acquire_index(mrn, force=force)
        except (AuthenticationError, StorageError, Cancelled):
            raise
        except Exception as exc:
            if should_pause(exc):
                raise
            message, code = safe_failure(exc)
            issues.append({"part": "歷年掃描索引", "code": code, "message": message})
        return {"status": "partial" if issues else "ready", "issues": issues}

    def _fetch_visits(self, mrn):
        with self.app.sdk_factory(self.app.settings) as sdk:
            cases = sdk.records.get_visit_cases(mrn)
        if any(not isinstance(case, VisitCase) or case.patient_mrn != mrn for case in cases):
            raise ValueError("眼科就診索引病人不符。")
        payload = clean(cases)
        self.store.save_step(mrn, "visits", "visits", payload, self.app.username)
        review = getattr(self.app, "review", None)
        if review:
            review.db.save("visits", {"id": mrn, "cases": payload})

    def fetch_case(self, mrn, reference):
        case = self.case(mrn, reference)
        with self.app.sdk_factory(self.app.settings) as sdk:
            records = sdk.records.get_case_scanned_records(case)
        rows = clean(records)
        self._refs(rows, case.mrn)
        self.store.save_step(mrn, "scans-case:" + digest(case.identity), "scan_index", rows, self.app.username)
        return {"status": "ready", "count": len(rows)}

    def backfill(self, mrn, *, check_cancel=lambda: None, progress=lambda *_: None):
        initial = self.index(mrn)
        issues = list(initial["issues"])
        needs_visits = self._visits(mrn) is None
        cases = []
        if not needs_visits:
            try:
                cases = self._eye_cases(mrn)
            except (ValueError, TypeError, KeyError):
                needs_visits = True
        if needs_visits:
            try:
                self._fetch_visits(mrn)
                cases = self._eye_cases(mrn)
            except (AuthenticationError, StorageError):
                raise
            except Exception as exc:
                if should_pause(exc):
                    raise
                message, code = safe_failure(exc)
                issues.append({"part": "就診索引", "code": code, "message": message})
        for case in cases:
            check_cancel()
            try:
                saved_refs = self._case_refs(mrn, case)
            except (ValueError, TypeError, KeyError):
                saved_refs = None
            if saved_refs is not None:
                continue
            from .review import case_key

            reference = case_key(case)
            try:
                self.fetch_case(mrn, reference)
                progress(reference, "ready")
            except AuthenticationError:
                raise
            except StorageError:
                raise
            except Exception as exc:
                if should_pause(exc):
                    raise
                message, code = safe_failure(exc)
                issues.append({"part": reference, "code": code, "message": message})
                progress(reference, "error")
        return {"status": "partial" if issues else "ready", "issues": issues}

    def _verified_ref(self, mrn, identifier, *, eye_only=False):
        if not isinstance(identifier, str) or len(identifier) != 64:
            raise ValueError("掃描檔案代碼不正確。")
        if self.app.eye_offline:
            if identifier in self.history_catalog(mrn, eye_only=eye_only)[1]:
                return None
            raise ValueError("掃描檔案不在已核對的病人索引。")
        try:
            history, _ = self._history_refs(mrn)
        except (ValueError, TypeError, KeyError):
            history = None
        for _, ref in history or []:
            if scan_id(ref) == identifier:
                return ref
        for raw in self._visits(mrn) or []:
            case = model(VisitCase, raw)
            if case.patient_mrn != mrn or case.case_type != "O":
                continue
            for ref in self._case_refs(mrn, case) or ():
                if scan_id(ref) == identifier:
                    return ref
        raise ValueError("掃描檔案不在已核對的病人索引。")

    def asset_data(self, mrn, identifier, *, eye_only=False):
        self._verified_ref(mrn, identifier, eye_only=eye_only)
        return self._asset(mrn, identifier)

    def _download_ref(self, ref):
        with self.app.sdk_factory(self.app.settings) as sdk:
            return sdk.orders.download_pdf(ref)

    def download(self, mrn, identifier):
        return self.download_verified(mrn, self._verified_ref(mrn, identifier))

    def download_verified(self, mrn, ref, *, verify_asset=False):
        """Share preview and extraction downloads after account/patient scope verification."""
        if self.app.eye_offline:
            raise ValueError("離線測試資料庫無法補查掃描病歷。")
        resources = self.app.resources
        with resources.coalesce(mrn, ("pdf", digest(clean(ref))), ("orders", "scans"),
                                getattr(self.app.gateway.local, "cancel", None)):
            return self._verified_download(mrn, ref, verify_asset=verify_asset)

    def _verified_download(self, mrn, ref, *, verify_asset):
        from .clinical_resources import _intact

        identifier = scan_id(ref)
        reuse_pdf(self.app.resources, mrn, ref, for_scan=True)
        repair = False

        def load():
            entry = self._asset_entry(mrn, identifier)
            if entry:
                return entry["payload"], entry["saved_at"]
            return None

        def fetch():
            nonlocal repair
            value = self._download_ref(ref)
            if verify_asset and not value.content.startswith(b"%PDF-"):
                raise ValueError("掃描病歷不是 PDF。")
            path = self.store.assets / value.sha256
            repair = path.is_symlink() or (path.exists() and not _intact(path, value.sha256, value.size))
            return value

        def save(value, saved, _assessment):
            with self.store.library.batch():
                asset = self.store.save_asset(mrn, "scan-asset:" + identifier, value, self.app.username, repair=repair)
            return asset, saved

        def read(force):
            return self.app.resources.acquire(("scan_asset", identifier), mrn, "scans", load=load,
                                              fetch=fetch, save=save, force=force)

        result = read(False)
        if verify_asset and result.source == "cache":
            asset = result.value
            sha = asset["digest"]
            if asset["mime"] != "application/pdf" or not _intact(self.store.assets / sha, sha, asset.get("size")):
                result = read(True)
        return {"status": "ready", "asset": result.value, "cached": result.source != "network"}
