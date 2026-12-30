"""Keep encounter-specific readings separate from patient-wide PRQ orders."""
from .settings import today

SCOPE_KEY = "orders-cataract-scope"


def is_eye_visit(raw):
    name = raw.get("section_name", "").strip()
    return ("眼科" in name or name.casefold().startswith("ophthalmology")
            or not name and raw.get("section_code", "").strip() == "70")


def patient_visits(visits, mrn):
    last_day = today().isoformat()
    return [raw for raw in visits or [] if isinstance(raw, dict)
            and (raw.get("lookup_mrn") or raw.get("mrn")) == mrn
            and raw.get("case_no") and (not raw.get("visit_date") or raw["visit_date"] <= last_day)]


def latest_eye_outpatient(visits, mrn):
    """Choose one dated eye encounter from the patient's verified PRQ index."""
    from vghks_sdk.models import VisitCase

    from .analysis_fetch import model

    candidates = (raw for raw in patient_visits(visits, mrn)
                  if raw.get("case_type") == "O" and raw.get("visit_date") and is_eye_visit(raw))
    # PRQ order breaks same-day ties when the clinic names provide no later time.
    selected = max(candidates, default=None,
                   key=lambda raw: (raw["visit_date"], "下午" in raw.get("section_name", "")))
    return model(VisitCase, selected) if selected else None


def order_in_context(order, contexts, *, history_mrn=None):
    """History proves the requested MRN even without a visit or case number.

    A legacy MRN still needs its verified encounter. Single-case queries
    always require that exact case. Navigation links must agree in both modes.
    """
    if not isinstance(order, dict):
        return False
    key = (order.get("mrn"), order.get("case_type"), order.get("case_no"))
    if not key[0] or not all(isinstance(part, str) for part in key):
        return False
    return (key[0] == history_mrn or key in contexts) and all(
        order.get(name) is None or (isinstance(order[name], dict) and key[1] and key[2]
                                    and (order[name].get("mrn"), order[name].get("case_type"),
                                         order[name].get("case_no")) == key)
        for name in ("detail_ref", "report_ref"))
