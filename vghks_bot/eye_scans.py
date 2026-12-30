"""Portable, explicitly selected scans. No PRQ file paths are exported."""
from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime

from vghks_sdk.models import BinaryAsset

from .review import case_key

LABELS = ("category_label", "section_label", "record_type", "date")
SCAN_TYPES = {"scans": "眼科紀錄", "inpatient_scans": "住院病歷／入院紀錄",
              "discharge_scans": "出院病歷／摘要", "progress_scans": "病程紀錄"}
SCOPE_NOTE = "僅收錄院方已上傳且明確分類的住院相關掃描 PDF，未包含住院系統原生病歷全文。"
_DOCUMENTS = {
    "住院病歷": "inpatient_scans", "入院病歷": "inpatient_scans", "入院紀錄": "inpatient_scans",
    "出院病歷": "discharge_scans", "出院摘要": "discharge_scans", "出院病歷摘要": "discharge_scans",
    "病程紀錄": "progress_scans",
}


def _scope(options):
    if options is None:
        return ["scans"]
    return [key for key in SCAN_TYPES if options.get(key) is True]


def _category(scans, row):
    if scans._is_eye(row) or not row["category_label"] and row.get("cases"):
        return "scans"
    # A ward, filename, record subtype or generic 住院 branch is not evidence
    # of a particular document. Use the hospital's explicit category only.
    if row["section_label"] not in {"", "病歷類別"}:
        return None
    label = row["category_label"].replace("記錄", "紀錄")
    *parents, leaf = (part.strip() for part in re.split("[-－＞>/／]", label))
    if any(parent not in {"住院", "住院病歷", "病歷", "紀錄"} for parent in parents):
        return None
    return _DOCUMENTS.get(leaf.removesuffix("單"))


def _documents(patient, history, selected):
    """One file can have duplicate rows or conflicting classifications."""
    rows, kinds = {}, {}
    for row in history["records"]:
        key, kind = row["id"], _category(patient.app.scans, row)
        if kind or row["category_label"]:
            kinds.setdefault(key, set()).add(kind)
        if kind in selected:
            rows.setdefault(key, (kind, row))
    for key, (kind, row) in rows.items():
        if len(kinds[key]) == 1:
            yield kind, row
        else:
            for part in selected:
                if part in kinds[key]:
                    patient.issue(part, "UNVERIFIED")


def collect(patient, cases):
    """Reuse the scan index and any links from already verified eye encounters."""
    scans, mrn = patient.app.scans, patient.mrn
    selected = _scope(patient.options)
    if not selected:
        return
    patient.data["scans"] = []
    if selected != ["scans"]:
        patient.data["scan_coverage"] = {"categories": selected, "native_text": False, "note": SCOPE_NOTE}
    for kind in selected:
        patient.counts[kind] = 0
    if "scans" in selected:
        patient.counts["scan_files"] = 0
    yield "核對歷年掃描病歷"
    patient.check()
    before = len(patient.issues)
    if patient.online:
        with patient.attempt(selected[0]):
            scans.acquire_index(mrn, recent=True, readiness=patient.readiness)
        if len(patient.issues) > before:
            for part in selected[1:]:
                patient.issue(part, patient.issues[before]["code"])
    with patient.store.library.read_snapshot():
        history, references = scans.history_catalog(mrn, eye_cases=cases if "scans" in selected and cases else [])
        step = patient.store.step(mrn, "scans-history")
    if not step or not history["history_loaded"]:
        if len(patient.issues) == before:
            for part in selected:
                patient.issue(part, "UNVERIFIED" if history["cache_error"] else "MISSING")
        return
    patient.data["scans_checked_at"] = step["saved_at"]
    for part in selected:
        if (part == "scans" and history["link_error"]
                or step["assessment"].get("complete") is False or step["assessment"].get("issues")):
            patient.issue(part, "PARTIAL")
    documents = list(_documents(patient, history, selected))
    if "scans" in selected:
        patient.counts["scans"] = sum(kind == "scans" for kind, _ in documents)
    for position, (kind, row) in enumerate(documents, 1):
        yield f"核對{SCAN_TYPES[kind]} PDF {position} / {len(documents)}"
        patient.check()
        identifier = row["id"]
        ref = references[identifier]
        key = "scan-asset:" + identifier
        part = "scan_files" if kind == "scans" else kind
        item = {name: row[name] for name in ("id", *LABELS)}
        item.update(mrn=mrn, source_mrn=ref.mrn, scan_type=kind, cases=row.get("cases", []), attachments=[])
        if not patient.online:
            patient.data["scans"].append(item)
        with patient.attempt(part, position):
            if patient.online:
                asset = scans.download_verified(mrn, ref, verify_asset=True)["asset"]
            else:
                asset = scans._asset(mrn, identifier)
            if not asset or asset.get("mime") != "application/pdf":
                patient.issue(part, "FILE_UNAVAILABLE", position)
                continue
            patient._file(asset, item, part, position, key=key)


def restore(work, patient, read_asset, *, options=None):
    """Save only local identifiers. No SDK reference is reconstructed."""
    mrn = patient["mrn"]
    observed = patient.get("scans_checked_at")
    if not observed and not patient.get("scans"):
        return
    selected = _scope(options)
    if not work.eye_offline or not observed or not selected:
        raise ValueError("掃描病歷缺少可用的離線索引。")
    coverage = patient.get("scan_coverage")
    if coverage is not None and (not isinstance(coverage, dict) or coverage.get("categories") != selected
                                 or coverage.get("native_text") is not False):
        raise ValueError("掃描病歷的收錄範圍不符。")
    datetime.fromisoformat(observed)
    scans, store = work.scans, work.analysis.store
    cases = {case_key(case): case.mrn for case in scans._eye_cases(mrn)} if "scans" in selected else {}
    records = {}
    gaps = {"scans" if item["part"] == "scan_files" else item["part"] for item in patient["issues"]}
    incomplete = gaps.intersection(selected)
    for row in patient["scans"]:
        kind = row.get("scan_type", "scans")
        identifier, links = row["id"], row["cases"]
        if (row["mrn"] != mrn or not re.fullmatch("[0-9a-f]{64}", identifier) or identifier in records
                or not all(isinstance(row[field], str) for field in LABELS)
                or not isinstance(links, list) or len(set(links)) != len(links)
                or kind not in selected or _category(scans, row) != kind
                or kind != "scans" and links
                or any(key not in cases or cases[key] != row["source_mrn"] for key in links)
                or not links and row["source_mrn"] != mrn):
            raise ValueError("掃描索引的病人、就診或分類不符。")
        if row["date"]:
            date.fromisoformat(row["date"])
        records[identifier] = {"scan_type": kind, **{name: row[name] for name in ("id", "cases", *LABELS)}}
        if not row["attachments"]:
            incomplete.add(kind)
            continue
        source, = row["attachments"]
        if source["mime"] != "application/pdf":
            raise ValueError("掃描病歷必須是 PDF。")
        binary = BinaryAsset(read_asset(source), source["mime"])
        asset = store.save_asset(mrn, "scan-asset:" + identifier, binary, work.username)
        if (asset["digest"], asset["mime"], asset["size"]) != (source["sha256"], source["mime"], source["size"]):
            raise ValueError("掃描病歷附件校驗不符。")
    store.save_step(mrn, "scans-history", "scan_index",
                    {"scope": "eye_export", "mrn": mrn, "records": list(records.values()),
                     "scan_types": selected}, work.username,
                    assessment={"complete": False, "packaged_complete": not incomplete,
                                "incomplete": sorted(incomplete)}, observed_at=observed)


def catalog(scans, mrn, *, case=None, eye_only=False):
    """Serve the verified subset without certifying a full all-department scan index."""
    step = scans.store.step(mrn, "scans-history")
    value = step["payload"] if step else {}
    if step and (value.get("scope") != "eye_export" or value.get("mrn") != mrn):
        raise ValueError("離線掃描索引的病人不符。")
    selected = value.get("scan_types", ["scans"] if step else [])
    if case or eye_only:
        selected = ["scans"] if "scans" in selected else []
    cases = {case_key(v): v for v in scans._eye_cases(mrn)} if "scans" in selected else {}
    records, references, checked, categories, counts = [], {}, set(), Counter(), Counter()
    for row in value.get("records", []):
        kind = row.get("scan_type", "scans")
        if kind not in selected or kind != _category(scans, row):
            continue
        links = [key for key in row["cases"] if key in cases]
        if case and case_key(case) not in links:
            continue
        linked = case or (cases[links[0]] if links else None)
        if kind == "scans" and not linked and not scans._is_eye(row):
            continue
        checked.update(links)
        identifier = row["id"]
        references[identifier] = None
        public = scans._public(identifier, scans._asset(mrn, identifier), {**row, "record_date": row["date"]}, linked)
        records.append({**public, "eye": kind == "scans", "scan_type": kind})
        if public["asset"]:
            counts[kind] += 1
        if row["category_label"]:
            categories[row["section_label"], row["category_label"]] += 1
    if case:
        return ({"case": {"date": case.visit_date.isoformat() if case.visit_date else "",
                          "section": case.section_name, "case_no": case.case_no},
                 "scans": records} if records else None), references
    assessment = step["assessment"] if step else {}
    gaps = assessment.get("incomplete", [] if assessment.get("packaged_complete") else selected)
    scope = [{"label": SCAN_TYPES[kind], "key": kind, "count": counts[kind]} for kind in selected]
    return {"eye_offline": True, "records": records, "scans": [r for r in records if r["eye"]],
            "other_history": [r for r in records if not r["eye"]], "unclassified": [],
            "scan_scope": scope, "scope_note": SCOPE_NOTE if selected and selected != ["scans"] else "",
            "categories": [{"section_label": section, "category_label": label, "count": count}
                           for (section, label), count in categories.items()],
            "eye_case_count": len(cases), "checked_case_count": len(checked),
            "index_loaded": bool(selected), "history_loaded": False, "visits_loaded": bool(cases),
            "cache_error": False, "link_error": False, "links_complete": False, "complete": False,
            "packaged_complete": bool(selected and set(selected).isdisjoint(gaps)
                                      and all(r["asset"] for r in records))}, references
