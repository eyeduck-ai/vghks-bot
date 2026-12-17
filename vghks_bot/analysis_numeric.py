"""Conservative extraction: original tables remain authoritative and always visible."""
from __future__ import annotations

import math
import re
import unicodedata
from datetime import date

from .analysis_store import digest

# Titles observed in the hospital's ophthalmic numeric reports.
EYE_NUMERIC_EXAMS = (
    "IOP-pneumo", "IOP-recheck", "Va", "驗光-散瞳前", "驗光-散瞳後",
    "VAcC", "配鏡", "Endothelial No", "CCT", "ACD", "LT", "AXL",
    "KM", "Basic Schirmer", "Ishihara",
)
EMPTY_MEASUREMENT = {"", "-", "--", "—", "n/a", "na"}
CATARACT_NUMERIC_EXAMS = (
    "Va", "VAcC", "驗光-散瞳前", "KM", "Endothelial No", "IOP-pneumo",
    "IOP-recheck", "驗光-散瞳後", "配鏡", "CCT", "ACD", "LT", "AXL",
    "Basic Schirmer", "Ishihara",
)

MODULES = {
    "retina": {"name": "視網膜", "numeric": ["Va"], "orders": [
        "Fundus Color Photo Picture, eac", "Microsonography", "FAG"]},
    "glaucoma": {"name": "青光眼分析", "numeric": ["Va", "VAcC", "IOP-pneumo", "IOP-recheck", "IOP"],
                 "orders": ["Microsonography", "Visual field octopus (Hunphrey)",
                            "Fundus Color Photo Picture, eac", "Pachometry"]},
    "cataract": {"name": "白內障術前分析", "numeric": list(CATARACT_NUMERIC_EXAMS),
                 "orders": ["DBR, free charge", "Photokeratoscopy (color)",
                            "FUNCTIONAL VISUAL ANALYSIS", "Keratomery",
                            "Corneal Endothelial Microscopy"]},
    "surgery": {"name": "刀表更新", "numeric": [], "orders": []},
}


def norm(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value))).strip()


def term_match(text, term):
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(norm(term).casefold()) + r"(?![a-z0-9])",
                          norm(text).casefold()))


def glaucoma_exam(name):
    """Map known PRQ spellings and truncated labels to the comparison columns."""
    label = re.sub(r"[^a-z0-9]", "", norm(name).casefold())
    if "microsonography" in label:
        return "OCT"
    if re.search(r"visualfieldoctopushu[mn]phrey", label):
        return "VF"
    if "funduscolorphotopicture" in label.replace("colour", "color"):
        return "Color"
    if term_match(name, "Pachometry") or term_match(name, "Pachymetry"):
        return "Pachometry"
    return ""


def exam_name(value):
    value = norm(value).replace("–", "-").replace("−", "-").replace("－", "-")
    value = re.sub(r"\s*-\s*", "-", value)
    for name in EYE_NUMERIC_EXAMS:
        if term_match(value, name):
            return name
    # Some instruments omit the method. Keep those readings distinct from
    # both the pneumo and the recheck series.
    return "IOP" if term_match(value, "IOP") else ""


def iso_day(value):
    match = re.search(r"(?<!\d)(\d{3,4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", norm(value))
    if not match:
        match = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", norm(value))
    if match:
        year, month, day = map(int, match.groups())
        try:
            return date(year + 1911 if year < 1911 else year, month, day).isoformat()
        except ValueError:
            pass
    return ""


def side(value):
    found = set(re.findall(r"(?<![A-Z])(OD|OS|OU)(?![A-Z])", norm(value).upper()))
    if "右眼" in str(value):
        found.add("OD")
    if "左眼" in str(value):
        found.add("OS")
    return next(iter(found)) if len(found) == 1 else ""


def numeric(value):
    text = norm(value).replace("−", "-")
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text):
        return None
    result = float(text)
    return result if math.isfinite(result) else None


def eye_numeric_history_days(payload):
    """Dates for which the history response supplies a recognizable eye value."""
    return {cell["date"] for row in extract_tables(payload, "numeric-history") for cell in row["cells"]
            if cell["date"] and norm(cell["raw"]).casefold() not in EMPTY_MEASUREMENT}


def has_measurement_history(payload, visit_day, through, *, glaucoma=False):
    """Recognize a multi-date eye report without asserting coverage of other visits."""
    if not payload or not visit_day:
        return False
    days = {"VA": set()}
    if glaucoma:
        days["IOP"] = set()
    # Leave out case.visit_date. Only dates printed in the table count here.
    # Parsing warnings on other exams do not invalidate usable VA/IOP rows.
    exams = set(MODULES["glaucoma"]["numeric"]) if glaucoma else {"Va", "VAcC"}
    for row in extract_tables({"tables": payload.get("tables", [])}, "numeric-case"):
        if row["unparsed"] and not row["cells"] and exams.intersection(row["exams"]):
            return False
        for cell in row["cells"]:
            if cell["exam"] not in exams or norm(cell["raw"]).casefold() in EMPTY_MEASUREMENT:
                continue
            day = cell["date"]
            if not day or day > through or not cell["side"]:
                return False
            days["IOP" if cell["exam"].startswith("IOP") else "VA"].add(day)
    return all(len(series) >= 2 and min(series) < visit_day for series in days.values())


def extract_tables(payload, source_key, saved_at=""):
    """Support wide/date tables and named eye tables without guessing row context."""
    output = []
    case_day = (payload.get("case") or {}).get("visit_date", "")
    for ti, table in enumerate(payload.get("tables", [])):
        title = str(table.get("title", ""))
        legacy_headers = [str(v) for v in table.get("headers", [])]
        rows = table.get("rows", [])
        paths = table.get("column_paths") or []
        aligned = bool(rows) and (bool(paths) and all(len(paths) == len(row) for row in rows)
                                  or not paths and not table.get("header_rows")
                                  and all(len(legacy_headers) == len(row) for row in rows))
        original_headers = ([" / ".join(str(part) for part in path if str(part).strip()) for path in paths]
                            if paths else legacy_headers)
        headers = (original_headers if aligned else
                   [f"欄 {i + 1}" for i in range(max((len(row) for row in rows), default=0))])
        title_exam = exam_name(title)
        header_days = [iso_day(header) for header in original_headers]
        date_cols = [i for i, header in enumerate(original_headers) if not header_days[i]
                     and re.search(r"date|日期|時間|就診日|檢查日|測量日", norm(header).casefold())]
        # A single-case response can contain older measurements. Use the visit
        # date only when the table has no date field or dated columns of its own.
        table_day = iso_day(title) or (case_day if not date_cols and not any(header_days) else "")
        normalized = [norm(h).casefold() for h in headers]
        eye_cols = [i for i, h in enumerate(normalized) if h in {"eye", "眼別", "側別", "laterality"}]
        unit_cols = [i for i, h in enumerate(normalized) if h in {"unit", "units", "單位"}]
        item_cols = [i for i, h in enumerate(normalized) if h in {"item", "test", "項目", "檢查項目", "名稱"}]
        detected = {exam_name(h) for h in headers} - {""}
        for ri, row in enumerate(rows):
            values = [str(v) for v in row]
            if not aligned:
                exams = ({title_exam} | {exam_name(h) for h in legacy_headers}) - {""}
                if exams:
                    output.append({"id": digest([source_key, ti, ri, "unaligned"])[:24],
                                   "source": source_key, "saved_at": saved_at, "title": title,
                                   "headers": headers, "header_rows": table.get("header_rows", []),
                                   "parsing_issues": table.get("parsing_issues", []),
                                   "values": values, "date": table_day, "exams": sorted(exams),
                                   "cells": [], "unparsed": True})
                continue
            def get(i, values=values):
                return values[i] if i < len(values) else ""
            row_exam = next((exam_name(get(i)) for i in item_cols if exam_name(get(i))), "")
            row_day = next(filter(None, (iso_day(get(i)) for i in date_cols)), "")
            row_side = next((side(get(i)) for i in eye_cols + item_cols if side(get(i))), "") or side(title)
            row_unit = next((get(i) for i in unit_cols if get(i)), "")
            cells = []
            for ci, value in enumerate(values):
                header = headers[ci] if ci < len(headers) else ""
                if ci in date_cols + eye_cols + unit_cols + item_cols or not value.strip():
                    continue
                category = exam_name(header) or row_exam or (title_exam if not detected else "")
                if category == "IOP":
                    # A generic column heading must not erase a known method.
                    category = next((exam for exam in (row_exam, title_exam) if exam.startswith("IOP-")), category)
                # Never infer a measurement from a bare unrelated numeric column.
                if not category:
                    continue
                when = row_day or header_days[ci] or table_day
                eye = side(header) or row_side
                units = re.search(r"[\[(]([^\])]+)[\])]", header)
                unit = row_unit or (units.group(1) if units and not side(units.group(1)) else "")
                metric = (next((get(i) for i in item_cols if get(i)), "") or title) if header_days[ci] else norm(header) or title
                # Preserve correction/measurement subtype in the trend key.
                trend = "|".join((category, metric.casefold(), unit.casefold(), eye))
                cells.append({"exam": category, "date": when, "side": eye, "unit": unit,
                              "metric": metric, "raw": value, "value": numeric(value),
                              "trend": trend, "column": ci})
            exams = ({c["exam"] for c in cells} | detected | {title_exam, row_exam}) - {""}
            if not exams:
                continue
            # Transposed tables put dates in columns; make each date selectable
            # and filterable, while retaining the complete source row.
            days = sorted({c["date"] for c in cells}) or [row_day or table_day]
            for day in days:
                dated = [c for c in cells if c["date"] == day]
                output.append({"id": digest([source_key, ti, ri, day])[:24], "source": source_key,
                               "saved_at": saved_at, "title": title, "headers": headers,
                               "header_rows": table.get("header_rows", []),
                               "parsing_issues": table.get("parsing_issues", []),
                               "values": values, "date": day, "exams": sorted(exams), "cells": dated,
                               "unparsed": not dated or not day})
    return output
