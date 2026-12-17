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

# KSVGH Drug Identification System, English Drug Name 1. "Isobide" alone is
# ambiguous: IsoBIDE Tab 10mg (07331) is a different product.
_HYPEROSMOTIC = {
    "Isobide": ("Isosorbide Solution 70% 1ml", "11405", "BC12963177", "施洛得內用液劑"),
    "Mannitol": ("Anol Inj 20% 100ml(Mannitol)", "11423", "AC42601255", "安露注射液200公絲/公撮"),
}


def _printed(value):
    return norm(value or "").upper().replace(" ", "").replace("_", "").replace("INJ.", "INJ")


_HYPEROSMOTIC_NAMES = {_printed(value): drug for drug, aliases in _HYPEROSMOTIC.items() for value in aliases}
_HYPEROSMOTIC_NAMES[_printed("Anol Inj 20% 100ml")] = "Mannitol"
_HYPEROSMOTIC_NAMES[_printed("Isosorbide Solution 70% 1ml(Isobide)")] = "Isobide"


# Order both halves of a fixed combination by the chart's mechanism order.
# One prescription always stays one source row and one interval.
_FORMULATIONS = {
    "Latanoprost": (("prostaglandin", "Latanoprost"),),
    "Lumigan": (("prostaglandin", "Bimatoprost"),),
    "Lumigan PF": (("prostaglandin", "Bimatoprost"),),
    "Vyzulta": (("prostaglandin", "Latanoprostene bunod"),),
    "Izba": (("prostaglandin", "Travoprost"),),
    "Xalatan": (("prostaglandin", "Latanoprost"),),
    "Taflotan-S": (("prostaglandin", "Tafluprost"),),
    "Taflotan": (("prostaglandin", "Tafluprost"),),
    "Duotrav": (("prostaglandin", "Travoprost"), ("beta", "Timolol")),
    "Xalacom": (("prostaglandin", "Latanoprost"), ("beta", "Timolol")),
    "Mikelan LA": (("beta", "Carteolol"),),
    "Timoptol XE": (("beta", "Timolol"),),
    "Combigan": (("beta", "Timolol"), ("alpha", "Brimonidine")),
    "Azarga": (("beta", "Timolol"), ("cai", "Brinzolamide")),
    "Cosopt": (("beta", "Timolol"), ("cai", "Dorzolamide")),
    "Alphagan P": (("alpha", "Brimonidine"),),
    "Simbrinza": (("alpha", "Brimonidine"), ("cai", "Brinzolamide")),
    "Azopt": (("cai", "Brinzolamide"),),
    "Trusopt": (("cai", "Dorzolamide"),),
    "Acetazolamide": (("cai", "Acetazolamide"),),
    "Isobide": (("hyperosmotic", "Isosorbide"),),
    "Mannitol": (("hyperosmotic", "Mannitol"),),
    "Eybelis": (("other", "Omidenepag isopropyl"),),  # S01EX06, EP2 agonist
    "Pilocarpine": (("other", "Pilocarpine"),),
}
_ORAL = {"PO", "ORAL", "口服"}
_INTRAVENOUS = {"IV", "IVD", "IVF", "IVPB", "IVP", "IVDRIP", "IVINF", "INTRAVENOUS",
                "靜脈", "靜脈注射", "靜脈點滴", "靜脈輸注"}
_ACETAZOLAMIDE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*MG\s+)?ACETAZOLAMIDE(?:\s+\d+(?:\.\d+)?\s*MG)?(?:\s+TAB(?:LET)?S?\.?)?"
)


def formulation(drug):
    return {"drug": drug, "mechanisms": [key for key, _ in _FORMULATIONS[drug]],
            "ingredients": [name for _, name in _FORMULATIONS[drug]], "oral": drug in {"Acetazolamide", "Isobide"}}


def drug_options():
    options = [formulation(drug) for drug in _FORMULATIONS]
    for item in options:
        if item["drug"] in _HYPEROSMOTIC:
            item["hospital_name"] = _HYPEROSMOTIC[item["drug"]][0]
    return options


def _hyperosmotic_product(row, route):
    """None means unrelated. Reject conflicts without retrying as an eye drop."""
    name = _printed(row.get("name"))
    local, nhi = (norm(row.get(field) or "").upper() for field in ("drug_code", "nhi_code"))
    drug = _HYPEROSMOTIC_NAMES.get(name) or _HYPEROSMOTIC_NAMES.get(local) or _HYPEROSMOTIC_NAMES.get(nhi)
    if not drug:
        return None
    _, code, insurance, _ = _HYPEROSMOTIC[drug]
    if (local and local != code) or (nhi and nhi != insurance):
        return ""
    # A code may disambiguate a short label, but never override a conflicting name.
    if name and name != drug.upper() and _HYPEROSMOTIC_NAMES.get(name) != drug:
        return ""
    routes = _ORAL if drug == "Isobide" else _INTRAVENOUS
    return drug if not route or route.replace(" ", "") in routes else ""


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
                    return start.isoformat(), end.isoformat(), period
            except (TypeError, ValueError):
                pass
    elif days:
        # If legacy rows could not be aligned, a cycle length may look like a full course.
        if not row.get("prescription_type") and (periods or any(
            "慢性病連續處方箋" in block or "慢箋" in block for block in structure.get("blocks") or []
        )):
            return day, "", None
        try:
            return day, (date.fromisoformat(day) + timedelta(days=days - 1)).isoformat(), None
        except (OverflowError, ValueError):
            pass
    return day, "", None


def _cycles(period, days):
    # Preserve the SDK distinction between a printed count and an estimate.
    printed = [period[key] for key in ("printed_months", "printed_period_count", "printed_dispense_count")
               if period.get(key) is not None]
    if printed:
        if all(type(count) is int and count in (2, 3) and count == printed[0] for count in printed):
            return {"months": printed[0]}
    elif days and 28 <= days <= 31 and period.get("estimated_cycle_days") == days:
        count = period.get("estimated_cycles")
        span = date.fromisoformat(period["end_date"]) - date.fromisoformat(period["start_date"])
        if type(count) is int and count in (2, 3) and span.days == days * count:
            return {"months": count, "estimated": True}
    return {}


def _packs(row):
    # X2 is a package multiplier. Never read a dose of two drops or two tablets as X2.
    dose = norm(row.get("dose") or "").upper().replace("×", "X")
    quantity = norm(row.get("total_quantity") or "")
    explicit = re.fullmatch(r"X\s*0*([12])", dose)
    total = re.fullmatch(r"0*([12])(?:\.0+)?", quantity)
    if explicit:
        return int(explicit[1]) if not quantity or (total and total[1] == explicit[1]) else None
    if total and not dose.startswith("X") and norm(row.get("unit") or "").upper() in {"BOT", "BOX"}:
        return int(total[1])
    return None


def _mark_supplies(items, rows):
    """Annotate unambiguous same-visit pairs without changing source rows or coverage."""
    groups = {}
    for item in items:
        if item["oral"] or item["drug"] in _HYPEROSMOTIC:
            continue
        if item["chronic"] and _packs(rows[item["row_index"]]) == 2:
            item["double"] = True
        if item["eye"]:
            groups.setdefault((item["drug"], item["eye"]), []).append(item)
    for group in groups.values():
        if len(group) != 2:
            continue
        chronic, extra = sorted(group, key=lambda m: not m["chronic"])
        regular = rows[extra["row_index"]]
        # A missing duration still identifies the extra package. Retain its unknown
        # end in the tooltip, and never conceal a known longer regular course.
        if (chronic.get("months") and not chronic.get("double") and regular.get("prescription_type") == "regular"
                and _packs(regular) == 1 and chronic["frequency"] == extra["frequency"]
                and chronic["start"] == extra["start"] and (not extra["end"] or extra["end"] <= chronic["end"])):
            chronic["extra"] = {"start": extra["start"], "end": extra["end"]}
            extra["supplement"] = True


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
    rows = structure.get("medications") or []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        route = norm(row.get("route") or "").upper().replace(".", "")
        drug = _hyperosmotic_product(row, route)
        if drug is not None:
            if not drug:
                continue
            eye = ""
        elif route in _ORAL:
            # Require both an explicit oral route and an unambiguous product name.
            if not _ACETAZOLAMIDE.fullmatch(norm(row.get("name") or "").upper()):
                continue
            drug, eye = "Acetazolamide", ""
        else:
            drug = _product(row)
            if not drug:
                continue
            eye = side(route.replace("雙眼", "OU").replace("兩眼", "OU"))
        match = re.fullmatch(r"([0-9]{1,3})(?:\.0+)?", norm(row.get("days") or ""))
        days = (int(match[1]) or None) if match else None
        start, end, period = _period(row, structure, day, days)
        result.append({
            **formulation(drug), "name": row.get("name") or "", "row_index": index,
            "eye": eye, "frequency": row.get("frequency") or "",
            "start": start, "end": end, "days": days,
            "chronic": row.get("prescription_type") == "chronic",
            **(_cycles(period, days) if period else {}),
        })
    _mark_supplies(result, rows)
    return result
