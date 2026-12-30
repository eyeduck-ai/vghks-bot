"""Reuse full order indexes before filtering rows to the IVI date/eye selection."""
from __future__ import annotations

from datetime import timedelta
from functools import cached_property

from vghks_sdk.core.errors import SDKError
from vghks_sdk.models import (
    ClinicalOrder,
    OrderDetailRef,
    OrderReportRef,
    PacsLaunchRef,
    PacsStudyRef,
    PdfAttachmentRef,
    VisitCase,
)

from ..analysis_fetch import (
    clean,
    model,
    validate_case_orders,
    validate_order_index,
    validate_visits,
)
from ..analysis_store import digest
from ..clinical_resources import Acquisition
from ..order_indexes import OrderIndexes, history_selector, order_visit_key
from ..sdk_orders import assess_order_index, order_index_complete
from ..settings import timestamp, today
from ..tool_policy import CACHE


def _order(row):
    data = dict(row)
    for field, cls in (("detail_ref", OrderDetailRef), ("report_ref", OrderReportRef),
                       ("pacs_ref", PacsStudyRef), ("pacs_launch_ref", PacsLaunchRef)):
        if data.get(field) is not None:
            data[field] = model(cls, data[field])
    data["pdf_refs"] = tuple(model(PdfAttachmentRef, ref) for ref in data.get("pdf_refs", ()))
    order = ClinicalOrder(**data)
    if clean(order) != row:
        raise ValueError("ORDER_INDEX_INVALID")
    return order


class OrderScope:
    """Compute expensive visit proofs once per scan, including legacy main-app rows."""

    def __init__(self, ctx, verified):
        if ctx.dedicated.owner is not ctx.resources or ctx.dedicated.mrn != ctx.mrn:
            raise ValueError("ORDER_PATIENT_MISMATCH")
        self.ctx = ctx
        self.allowed = {ctx.mrn, *(c.mrn for c in verified)}
        self.verified = verified

    @cached_property
    def selector(self):
        # Case-only passes need the individual selector, not a hash of every visit.
        return history_selector(self.verified)

    @cached_property
    def stored_visits(self):
        mrn = self.ctx.mrn
        visits = self.ctx.resources.app.analysis.store.step(mrn, "visits")
        if not visits or visits["assessment"].get("complete") is False:
            return None
        validate_visits(visits["payload"], mrn)
        keys = [order_visit_key(model(VisitCase, raw)) for raw in visits["payload"] if raw.get("case_no") and raw.get("mrn")]
        return visits["assessment"].get("same_since") or visits["saved_at"], set(keys), digest(sorted(keys))

    def matches(self, case, selector, step):
        proof = step["assessment"].get("query_selector_sha256")
        if proof:
            return proof == selector
        # Existing main-app indexes were collected against the stored visit list.
        if not self.stored_visits:
            return False
        saved, keys, history = self.stored_visits
        return saved <= step["saved_at"] and (order_visit_key(case) in keys if case else history == selector)


def current_index(case, step):
    """Only nonempty historical case indexes are reusable beyond the current day."""
    day = today()
    historical = case and case.visit_date and case.visit_date < day - timedelta(days=CACHE.order_history_days)
    oldest = day - timedelta(days=CACHE.order_history_days if historical and step["payload"] else 0)
    return oldest.isoformat() <= step["saved_at"][:10] <= day.isoformat()


def shared_index(scope, operation, source, case, *, refresh_day="", refresh_end=""):
    """Scope proof includes the encounter selectors, never the login's HID."""
    ctx = scope.ctx
    ctx.dedicated.check("visits")
    mrn, app = ctx.mrn, ctx.resources.app
    store = app.analysis.store
    key = "orders-case:" + digest(case.identity) if case else "orders-history:" + source
    selector = digest(order_visit_key(case)) if case else scope.selector
    if refresh_day and not case:
        # A recent supplement never replaces the complete history index.
        key = "orders-recent:" + source
        selector = digest([scope.selector, refresh_day, refresh_end])

    def validate(rows):
        if case:
            validate_case_orders(rows, case)
        else:
            validate_order_index(rows, scope.allowed)

    def load():
        step = store.step(mrn, key)
        if not order_index_complete(step) or not current_index(case, step):
            return None
        try:
            if not scope.matches(case, selector, step):
                return None
            validate(step["payload"])
            return [_order(row) for row in step["payload"]], step["saved_at"], step["assessment"]
        except (SDKError, ValueError, TypeError, KeyError, AttributeError):
            return None

    def fetch():
        rows = operation()
        if not isinstance(rows, list) or any(not isinstance(row, ClinicalOrder) for row in rows):
            raise ValueError("ORDER_INDEX_INVALID")
        assessment = clean(assess_order_index(rows))
        assessment["query_selector_sha256"] = selector
        return Acquisition(rows, "network", timestamp(), assessment)

    def save(rows, saved_at, assessment):
        ctx.dedicated.check("visits")
        payload = clean(rows)
        validate(payload)
        if refresh_day and not case:
            OrderIndexes(app, mrn, scope.verified).save_recent(
                source, payload, refresh_day, refresh_end, saved_at, assessment)
        else:
            store.save_step(mrn, key, "order_index", payload, app.username, assessment=assessment)
        return rows, saved_at

    acquired = ctx.dedicated.acquire((key, selector), "orders", load=load, fetch=fetch, save=save,
                                     force=bool(refresh_day))
    if acquired.source != "network":
        ctx.controller.increment("cached")
    return acquired.value
