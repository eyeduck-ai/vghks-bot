"""Project prescribed intervals from structured PRQ medication rows, never narrative history."""
from __future__ import annotations

import re
from datetime import date, timedelta

from .analysis_numeric import norm, side
from .soap_data import display_chronic_prescriptions

# Hospital product name, local code, NHI code and distinctive printed names.
# S01E also includes other miotics. Keep a product list, not an ATC prefix match.
_PRODUCTS = {
    "Latanoprost": ("20657", "BC28016414", "諾舒坦"),
    "Lumigan": ("20092", "BC25294416", "露明目點眼液"),
    "Lumigan PF": ("20635", "BC262604CR", "露明目單支裝"),
    "Vyzulta": ("20645", "BC27825421", "凡視達"),
    "Azopt": ("20072", "BC22934421", "愛舒壓點眼懸液劑"),
    "Alphagan P": ("20064", "BC23695421", "Alphagan", "艾弗目P"),
    "Azarga": ("20098", "BC25115421", "複方(愛舒壓)"),
    "Combigan": ("20079", "BC24294421", "康皕庚"),
    "Cosopt": ("20065", "BC23337421", "康舒目"),
    "Duotrav": ("20086", "BC24766414", "複方舒壓坦"),
    "Eybelis": ("20649", "BC27906414", "愛倍力"),
    "Izba": ("20629", "BC26678414", "易舒壓"),
    "Xalatan": ("20054", "BC22540414", "舒而坦眼藥水"),
    "Mikelan LA": ("20083", "BC24977414", "Mikelan", "美特朗"),
    "Pilocarpine": ("20640", "AC26604435", "毛果芸香"),
    "Simbrinza": ("20634", "BC26946421", "勝克壓"),
    "Taflotan-S": ("20642", "BC26615405", "泰福羅坦(單支裝)"),
    "Trusopt": ("20051", "BC22107421", "舒露瞳"),
    "Taflotan": ("20630", "BC25377414", "泰福羅坦眼藥水"),
    "Timoptol XE": ("20048", "BC21545414", "Timoptol", "青眼露"),
    "Xalacom": ("20062", "BC23537414", "複方舒而坦"),
}
_KEYS = {key.upper(): drug for drug, aliases in _PRODUCTS.items() for key in (drug, *aliases)}
# Match the longest product first, including formulation suffixes and compound names.
_NAME = re.compile(r"(?<![A-Z0-9])(?:" + "|".join(
    re.escape(key) for key in sorted(_KEYS, key=len, reverse=True)) + r")(?![A-Z0-9])")


def _product(row):
    name = norm(row.get("name") or "").upper().replace("_", " ")
    name = re.sub(r"TAFLOTAN[\s‐–—-]+S\b", "TAFLOTAN-S", name)
    name = re.sub(r"LUMIGAN[\s‐–—-]*PF\b", "LUMIGAN PF", name)
    if re.search(r"\b(?:TAB(?:LET)?S?|CAP(?:SULE)?S?)\b|錠|膠囊", name):
        return ""
    matches = {_KEYS[token] for token in _NAME.findall(name)}
    for field in ("drug_code", "nhi_code"):
        if drug := _KEYS.get(norm(row.get(field) or "").upper()):
            matches.add(drug)
    # One English name is printed as "Latanoprost Eye Drop (Xalatan)".
    if "Xalatan" in matches or "Xalacom" in matches or "TIMOLOL" in name:
        matches.discard("Latanoprost")
    return matches.pop() if len(matches) == 1 else ""


def _period(row, structure, day, days):
    periods = structure.get("chronic_prescription_periods") or []
    if row.get("prescription_type") == "chronic":
        # Never apply an adjacent drug's period or expand a cycle by an assumed count.
        index = row.get("chronic_period_index")
        if type(index) is int and 0 <= index < len(periods) and isinstance(periods[index], dict):
            period = periods[index]
            try:
                start = date.fromisoformat(period.get("start_date"))
                end = date.fromisoformat(period.get("end_date"))
                if end >= start:
                    return start.isoformat(), end.isoformat()
            except (TypeError, ValueError):
                pass
    elif days:
        # If legacy rows could not be aligned, a cycle length may look like a full course.
        if not row.get("prescription_type") and (periods or any(
            "慢性病連續處方箋" in block or "慢箋" in block for block in structure.get("blocks") or []
        )):
            return day, ""
        try:
            return day, (date.fromisoformat(day) + timedelta(days=days - 1)).isoformat()
        except (OverflowError, ValueError):
            pass
    return day, ""


def medications(soap: dict, day: str) -> list[dict]:
    """One item per matching source row. `days` is the printed row value, possibly per cycle.

    Intervals retain both printed boundaries for chronic prescriptions. An empty end
    means only the prescribing visit is known. Eye is taken from route, not frequency.
    """
    if not soap:
        return []
    record = soap.get("record", soap) or {}
    info = {"soap_structure": record.get("soap_structure", record)}
    display_chronic_prescriptions(info)  # Enrich a local copy of older SDK snapshots.
    structure = info["soap_structure"] or {}
    result = []
    for index, row in enumerate(structure.get("medications") or []):
        if not isinstance(row, dict) or not (drug := _product(row)):
            continue
        route = norm(row.get("route") or "").upper().replace(".", "")
        if route in {"PO", "ORAL", "口服"}:
            continue
        eye = side(route.replace("雙眼", "OU").replace("兩眼", "OU"))
        match = re.fullmatch(r"([0-9]{1,3})(?:\.0+)?", norm(row.get("days") or ""))
        days = (int(match[1]) or None) if match else None
        start, end = _period(row, structure, day, days)
        result.append({
            "drug": drug, "name": row.get("name") or "", "row_index": index,
            "eye": eye, "frequency": row.get("frequency") or "",
            "start": start, "end": end, "days": days,
            "chronic": row.get("prescription_type") == "chronic",
        })
    return result
