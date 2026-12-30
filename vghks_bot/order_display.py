"""Shared ophthalmic order classification for chart display and export."""
from .analysis_numeric import MODULES, term_match
from .eye_oct import is_oct

COMMON_OPHTHALMIC_ORDERS = tuple(dict.fromkeys(
    term for module in ("retina", "cataract") for term in MODULES[module]["orders"]))
ORDER_TYPES = ("oct", "visual_field", "fundus", "fag", "cornea", "other")
_FIELD_ALIASES = ("Visual Field", "Perimetry", "視野")
_FUNDUS_ALIAS = "眼底攝影"
COMMON_ALIASES = (*_FIELD_ALIASES, _FUNDUS_ALIAS)
_CORNEA = {"Photokeratoscopy (color)", "Keratomery", "Corneal Endothelial Microscopy"}


def order_category(name: str) -> str:
    """Return an export category only for orders recognized by chart review."""
    fundus = term_match(name, "Fundus")
    if fundus and (any(term_match(name, word) for word in ("gastric", "stomach")) or "胃" in name):
        return ""
    if is_oct(name):
        return "oct"
    if any(term_match(name, term) for term in _FIELD_ALIASES):
        return "visual_field"
    photographed_fundus = fundus and any(term_match(name, word) for word in (
        "photo", "photograph", "photography", "image", "images", "imaging"))
    if photographed_fundus or term_match(name, _FUNDUS_ALIAS):
        return "fundus"
    for term in COMMON_OPHTHALMIC_ORDERS:
        if term_match(name, term):
            if term == "FAG":
                return "fag"
            return "cornea" if term in _CORNEA else "other"
    return ""


def display_group(name):
    common = bool(order_category(name))
    return {"ophthalmic": common,
            "display_group": "常用眼科檢查" if common else "其他醫囑"}
