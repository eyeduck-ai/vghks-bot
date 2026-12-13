"""Restore the main application's verified branch snapshots to the IVI SDK contract."""
from __future__ import annotations

from vghks_sdk import ConfigurationError
from vghks_sdk.models import (
    BinaryAsset,
    OrderDetail,
    OrderDetailRef,
    OrderReport,
    OrderReportRef,
    PacsImageRef,
    PacsStudy,
    PacsStudyRef,
    PdfAttachmentRef,
    to_jsonable,
)

from ..sdk_orders import pdf_reference


def enabled(ctx):
    return getattr(ctx, "resources", None) is not None and getattr(ctx, "dedicated", None) is not None


def _refs(data, key, constructor):
    # Missing lists in old snapshots are not evidence that there were no attachments.
    entries = data[key]
    if not isinstance(entries, list):
        raise ValueError("ORDER_REFERENCES_INVALID")
    return tuple(constructor(**entry) for entry in entries)


def _restore(ref, data):
    if data["reference"] != to_jsonable(ref):
        raise ValueError("ORDER_RESPONSE_REF_MISMATCH")
    if isinstance(ref, PacsStudyRef):
        return PacsStudy(ref, _refs(data, "images", PacsImageRef), data["data_status"], data["empty_reason"])
    fields = data["fields"]
    if not isinstance(fields, dict):
        raise ValueError("ORDER_FIELDS_INVALID")
    pacs = _refs(data, "pacs_refs", PacsStudyRef)
    pdfs = _refs(data, "pdf_refs", pdf_reference)
    if isinstance(ref, OrderDetailRef):
        return OrderDetail(ref, fields, _refs(data, "report_refs", OrderReportRef), pacs, pdfs)
    if isinstance(ref, OrderReportRef):
        return OrderReport(ref, fields, pdfs, pacs, data["report_text"], data["report_data_status"],
                           tuple(data["text_extraction_notes"]))
    raise ValueError("ORDER_REF_INVALID")


def _asset(ctx, info, mime):
    # Recheck the bytes actually handed off to the portable archive, including the
    # case where a cache file was deleted or replaced after the shared lookup.
    path, actual = ctx.resources.app.analysis.store.asset(info["digest"])
    if info["mime"] != mime or actual != mime:
        raise ValueError("ORDER_ASSET_FORMAT_INVALID")
    try:
        asset = BinaryAsset(path.read_bytes(), mime)
    except OSError as exc:
        raise ValueError("ORDER_ASSET_UNAVAILABLE") from exc
    if asset.size != info["size"] or asset.sha256 != info["digest"]:
        raise ValueError("ORDER_ASSET_CHECKSUM_MISMATCH")
    return asset


def fetch(ctx, method, ref, *, mime=None, refresh=False):
    if not enabled(ctx):
        return getattr(ctx.sdk.orders, method)(ref)
    # PdfAttachmentRef includes the application's validated phototherapy subclass.
    cls = PdfAttachmentRef if isinstance(ref, PdfAttachmentRef) else type(ref)
    # Today's report may gain links or images. Refresh its manifest only,
    # retaining verified binaries and their usual repair-on-corruption path.
    for force in ((True,) if refresh and not mime else (False, True)):
        result = ctx.resources.branch(ctx.mrn, cls, method, to_jsonable(ref),
                                      verified_cases=ctx.verified_cases, dedicated=ctx.dedicated, force=force,
                                      fast_attachment=method == "download_pacs_image")
        try:
            value = _asset(ctx, result.value, mime) if mime else _restore(ref, result.value)
        except (ConfigurationError, KeyError, TypeError, ValueError):
            # A legacy, incomplete snapshot can be replaced once via the throttled
            # SDK. Never retry a failed request or an access-review refusal here.
            if force or result.source != "cache":
                raise
            continue
        if result.source == "cache":
            ctx.controller.increment("cached")
        return value
