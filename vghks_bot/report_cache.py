"""Shared completeness rules for saved report branches and compositions."""
from __future__ import annotations

from .analysis_store import digest


def order_revision(variants):
    """Changes to the execution or report links invalidate a composed result.

    Equivalent observations from another tool do not. Binary attachment
    validation remains independent of this metadata revision.
    """
    state, refs = set(), set()
    for row in variants:
        state.add((row.get("status") or "", row.get("execution_date") or ""))
        for key in ("detail_ref", "report_ref", "pacs_ref"):
            if row.get(key):
                refs.add((key, digest(row[key])))
        refs.update(("pdf", digest(ref)) for ref in row.get("pdf_refs") or ())
    return digest([sorted(state), sorted(refs)])


def matches_order(payload, variants, revision):
    if payload.get("order_revision"):
        return payload["order_revision"] == revision
    # Old, verified compositions may not contain a list of references.
    # In particular never reuse an old pending result after execution.
    previous = payload.get("order") or {}
    current = variants[0]
    if payload.get("status") == "not_executed" and not previous:
        return False
    return all(key not in previous or (previous[key] or "") == (current.get(key) or "")
               for key in ("status", "execution_date"))


def current_reports(steps, reference, variants, *, revision=None):
    """Use a saved report in any tool only for its matching clinical order."""
    revision = revision or order_revision(variants)

    def compatible(prefix):
        step = steps.get(prefix + reference)
        return step if step and matches_order(step["payload"], variants, revision) else None

    return compatible("history-order:"), compatible("collected-order:")


def obsolete_through(steps, variants, revision):
    """Keep the invalidation boundary through partial reads and interruptions."""
    return max((step["payload"].get("obsolete_through", "") if matches_order(step["payload"], variants, revision)
                else step["saved_at"] for step in steps.values()), default="")


def stale_metadata(store, mrn, key, boundary):
    """An updated report branch from another tool can satisfy a status change."""
    if not boundary:
        return False
    steps = store.steps_for(mrn, [key, "history-asset:" + key])
    return not any(step["saved_at"] > boundary and branch_complete(step["payload"], step["assessment"])
                   for step in steps.values())


def branch_complete(payload, assessment=None):
    if (assessment or {}).get("complete") is False:
        return False
    if not isinstance(payload, dict):
        return True
    return (not payload.get("text_extraction_notes") and
            payload.get("report_data_status") not in {"PARTIAL", "UNPARSED", "TEXT_UNPARSED"})


def result_complete(payload, store, *, asset_available=None):
    if (payload.get("processing") or any(item.get("status") != "ready"
                                        for item in payload.get("attachment_items", [])) or
            payload.get("status") not in {
        "ready", "complete", "missing", "not_executed", "no_data", "no_links"
    } or payload.get("issues") or
            any(branch.get("status") != "ok" for branch in payload.get("branches", [])) or
            any(not branch_complete({"report_data_status": text.get("status"),
                                     "text_extraction_notes": text.get("text_extraction_notes")})
                for text in payload.get("texts", []))):
        return False
    # Older compositions omitted extraction notes. Recompose ambiguous legacy
    # reports once; their successful raw branches and binaries remain reusable.
    if not payload.get("report_cache_revision") and any(
            text.get("status") in {"METADATA_ONLY", "ATTACHMENT_ONLY"} and not text.get("text")
            for text in payload.get("texts", [])):
        return False
    try:
        for asset in payload.get("assets", []):
            if asset_available is not None:
                if not asset_available(asset["digest"]):
                    return False
            else:
                store.asset(asset["digest"])
    except (KeyError, TypeError, ValueError):
        return False
    return True
