"""Display-only telephone hints from a single patient's review snapshot."""
from __future__ import annotations

import re
import unicodedata

from .soap_data import scope_sources

TEL_LINE = re.compile(r"(?:[-•*]\s*)?TEL\s*:\s*(.{1,128})", re.IGNORECASE)


def _number(value):
    """Accept complete local numbers only, retaining leading zeroes and extensions."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    number = unicodedata.normalize("NFKC", value).strip()
    number = re.sub(r"[‐‑–−]", "-", number)
    if not re.fullmatch(r"(?:\(0[2-8][0-9]{0,2}\)[ -]?)?[0-9]+(?:[ -][0-9]+)*(?: *# *[0-9]{1,6})?", number):
        return None
    digits = re.sub(r"[ ()-]", "", number)
    if re.fullmatch(r"09[0-9]{8}", digits):
        return "mobile", digits
    if re.fullmatch(r"0[2-8][0-9]{7,8}(?:#[0-9]{1,6})?", digits):
        return "landline", digits
    return None


def _tel_numbers(record):
    for source in scope_sources(record, "ap"):
        for line in unicodedata.normalize("NFKC", source["text"]).splitlines():
            if match := TEL_LINE.fullmatch(line.strip()):
                for value in re.split(r"[/、,;]", match[1]):
                    if phone := _number(value):
                        yield phone


def review_contacts(patient):
    """Choose at most one unambiguous number per type on its latest recorded date."""
    mrn = patient["mrn"]
    latest, candidates = {}, {}
    for record in patient.get("records", []):
        if record.get("mrn") != mrn or not isinstance(record.get("soap_structure"), dict):
            continue
        case = record.get("case") or {}
        if not isinstance(case, dict) or (case.get("lookup_mrn") or case.get("mrn") or mrn) != mrn:
            continue
        day = record.get("date") if isinstance(record.get("date"), str) else ""
        for kind, number in _tel_numbers(record):
            if kind not in latest or day > latest[kind]:
                latest[kind], candidates[kind] = day, set()
            if day == latest[kind]:
                candidates[kind].add(number)
    # The explicit patient information query supersedes the matching type,
    # while the initial identity lookup alone should not hide a chart TEL.
    basic_kind = ""
    if patient.get("basic_info_at"):
        if patient.get("mobile_phone"):
            candidates.pop("mobile", None)
        if patient.get("home_phone"):
            candidates.pop("landline", None)
        if phone := _number(patient.get("phone")):
            basic_kind = phone[0]
            candidates.pop(basic_kind, None)
    return {"basic_phone_kind": basic_kind,
            "ap_phones": {kind: next(iter(values)) for kind, values in candidates.items() if len(values) == 1}}
