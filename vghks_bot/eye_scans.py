"""Portable subset of the cataract scan browser. No PRQ file paths are exported."""
from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime

from vghks_sdk.models import BinaryAsset

from .review import case_key

LABELS = ("category_label", "section_label", "record_type", "date")


def collect(patient, cases):
    """Reuse the scan index and any links from already verified eye encounters."""
    scans, mrn = patient.app.scans, patient.mrn
    patient.data["scans"] = []
    yield "核對歷年眼科掃描病歷"
    patient.check()
    if patient.online:
        with patient.attempt("scans"):
            scans.acquire_index(mrn, recent=True, readiness=patient.readiness)
    with patient.store.library.read_snapshot():
        history, references = scans.history_catalog(mrn, eye_cases=cases or [])
        step = patient.store.step(mrn, "scans-history")
    if not step or not history["history_loaded"]:
        patient.issue("scans", "UNVERIFIED" if history["cache_error"] else "MISSING")
        return
    patient.data["scans_checked_at"] = step["saved_at"]
    if history["link_error"] or step["assessment"].get("complete") is False or step["assessment"].get("issues"):
        patient.issue("scans", "PARTIAL")
    # One PDF may have duplicate index rows or appear in more than one SOAP.
    selected = {}
    for row in history["scans"]:
        selected.setdefault(row["id"], row)
    patient.counts["scans"] = len(selected)
    for position, (identifier, row) in enumerate(selected.items(), 1):
        yield f"核對眼科掃描 PDF {position} / {len(selected)}"
        patient.check()
        ref = references[identifier]
        key = "scan-asset:" + identifier
        item = {name: row[name] for name in ("id", "cases", *LABELS)}
        item.update(mrn=mrn, source_mrn=ref.mrn, attachments=[])
        if not patient.online:
            patient.data["scans"].append(item)
        with patient.attempt("scan_files", position):
            if patient.online:
                asset = scans.download_verified(mrn, ref, verify_asset=True)["asset"]
            else:
                asset = scans._asset(mrn, identifier)
            if not asset or asset.get("mime") != "application/pdf":
                patient.issue("scan_files", "FILE_UNAVAILABLE", position)
                continue
            patient._file(asset, item, "scan_files", position, key=key)


def restore(work, patient, read_asset):
    """Save only local identifiers. No SDK reference is reconstructed."""
    mrn = patient["mrn"]
    observed = patient.get("scans_checked_at")
    if not observed and not patient.get("scans"):
        return
    if not work.eye_offline or not observed:
        raise ValueError("眼科掃描病歷缺少離線索引。")
    datetime.fromisoformat(observed)
    scans, store = work.scans, work.analysis.store
    cases = {case_key(case): case.mrn for case in scans._eye_cases(mrn)}
    records = {}
    complete = not any(item["part"] in {"scans", "scan_files"} for item in patient["issues"])
    for row in patient["scans"]:
        identifier, links = row["id"], row["cases"]
        if (row["mrn"] != mrn or not re.fullmatch("[0-9a-f]{64}", identifier) or identifier in records
                or not all(isinstance(row[field], str) for field in LABELS)
                or not isinstance(links, list) or len(set(links)) != len(links)
                or any(key not in cases or cases[key] != row["source_mrn"] for key in links)
                or not links and row["source_mrn"] != mrn
                or not scans._is_eye(row) and (row["category_label"] or not links)):
            raise ValueError("眼科掃描索引的病人、就診或分類不符。")
        if row["date"]:
            date.fromisoformat(row["date"])
        records[identifier] = {name: row[name] for name in ("id", "cases", *LABELS)}
        if not row["attachments"]:
            complete = False
            continue
        source, = row["attachments"]
        if source["mime"] != "application/pdf":
            raise ValueError("掃描病歷必須是 PDF。")
        binary = BinaryAsset(read_asset(source), source["mime"])
        asset = store.save_asset(mrn, "scan-asset:" + identifier, binary, work.username)
        if (asset["digest"], asset["mime"], asset["size"]) != (source["sha256"], source["mime"], source["size"]):
            raise ValueError("掃描病歷附件校驗不符。")
    store.save_step(mrn, "scans-history", "scan_index",
                    {"scope": "eye_export", "mrn": mrn, "records": list(records.values())}, work.username,
                    assessment={"complete": False, "packaged_complete": complete}, observed_at=observed)


def catalog(scans, mrn, *, case=None):
    """Serve the verified subset without certifying a full all-department scan index."""
    step = scans.store.step(mrn, "scans-history")
    value = step["payload"] if step else {}
    if step and (value.get("scope") != "eye_export" or value.get("mrn") != mrn):
        raise ValueError("離線掃描索引的病人不符。")
    cases = {case_key(v): v for v in scans._eye_cases(mrn)}
    records, references, checked, categories = [], {}, set(), Counter()
    for row in value.get("records", []):
        links = [key for key in row["cases"] if key in cases]
        if case and case_key(case) not in links:
            continue
        linked = case or (cases[links[0]] if links else None)
        if not linked and not scans._is_eye(row):
            continue
        checked.update(links)
        identifier = row["id"]
        references[identifier] = None
        public = scans._public(identifier, scans._asset(mrn, identifier), {**row, "record_date": row["date"]}, linked)
        records.append({**public, "eye": True})
        if row["category_label"]:
            categories[row["section_label"], row["category_label"]] += 1
    if case:
        return ({"case": {"date": case.visit_date.isoformat() if case.visit_date else "",
                          "section": case.section_name, "case_no": case.case_no},
                 "scans": records} if records else None), references
    return {"eye_offline": True, "records": records, "scans": records, "other_history": [], "unclassified": [],
            "categories": [{"section_label": section, "category_label": label, "count": count}
                           for (section, label), count in categories.items()],
            "eye_case_count": len(cases), "checked_case_count": len(checked),
            "index_loaded": bool(step), "history_loaded": False, "visits_loaded": bool(cases),
            "cache_error": False, "link_error": False, "links_complete": False, "complete": False,
            "packaged_complete": bool(step and step["assessment"].get("packaged_complete")
                                      and all(r["asset"] for r in records))}, references
