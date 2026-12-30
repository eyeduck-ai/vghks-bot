"""OCT labels and visit-level order coverage for a portable eye chart."""
from __future__ import annotations

import re

from .bot_store import fresh
from .retina_download.orders import selection_key
from .sdk_orders import order_index_complete
from .settings import today
from .tool_policy import CACHE

# Apply the same punctuation and full-width folding as IVI. Do not match
# "Octopus" visual fields, drug names such as "Octreotide", or embedded codes.
_OCT = re.compile(r"(?<![a-z0-9])(?:micro ?sonography|oct|optical coherence tomography|光學同調斷層)(?![a-z0-9])")


def is_oct(name: str) -> bool:
    return isinstance(name, str) and bool(_OCT.search(selection_key(name)))


def collect(patient, cases):
    """Supplement the two history indexes with verified eye visits, as IVI does.

    Some PACS studies only appear on the individual visit. The regular history
    pass already includes old visits outside the SDK's lookback. Do not retry
    failed reads from that pass. PatientData subsequently merges all sources
    through OrderIndexes.current and downloads each verified branch once.
    """
    from .retina_download.shared_index import current_index

    indexes = patient.indexes
    covered = {case.identity for _, case in indexes.history_queries() if case is not None}
    remaining = [case for case in cases if case.identity not in covered]
    if not remaining:
        return
    steps = indexes.required_steps(queries=[(None, case) for case in remaining])
    offset = patient.counts["order_queries"]
    patient.counts["order_queries"] += len(remaining)
    for i, (case, step) in enumerate(zip(remaining, steps, strict=True), 1):
        position = offset + i
        valid = order_index_complete(step)
        if not patient.online:
            if valid:
                patient.counts["order_queries_done"] += 1
            else:
                patient.issue("order_index", "PARTIAL" if step else "MISSING", position)
            continue
        if valid and current_index(case, step) and (
                case.visit_date != today() or fresh(step["saved_at"], CACHE.today_seconds)):
            patient.counts["order_queries_done"] += 1
            continue
        yield f"核對 OCT 門診醫囑 {i} / {len(remaining)}"
        patient.check()
        with patient.attempt("order_index", position):
            result = indexes.acquire(case=case, readiness=patient.readiness, force=valid)
            if result.assessment.get("issues") or result.assessment.get("complete") is False:
                patient.issue("order_index", "PARTIAL", position)
            else:
                patient.counts["order_queries_done"] += 1
