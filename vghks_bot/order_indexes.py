"""Account-scoped, verified order lists shared by review, analysis and IVI."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from functools import cached_property

from vghks_sdk.core.errors import error_info
from vghks_sdk.models import OrderHistoryFilter, VisitCase
from vghks_sdk.order_status import classify_order_execution

from .analysis_fetch import (
    clean,
    order_identity,
    validate_case_orders,
    validate_order_index,
    visit_detail_params,
)
from .analysis_numeric import iso_day
from .analysis_store import digest
from .clinical_resources import Acquisition
from .connection_state import should_pause
from .ophthalmic_orders import order_in_context
from .request_scheduler import AcquisitionDeferred
from .resource_gaps import retryable
from .scanner import Cancelled
from .sdk_orders import assess_order_index, order_index_complete
from .settings import timestamp, today
from .storage import StorageError


def order_visit_key(case):
    """Same normalized encounter as the main visit store, without per-login parameters."""
    selectors = visit_detail_params(case.detail_params) or {}
    return (*case.identity, digest([case.index, case.doctor_card, case.doctor_name, case.section_name, selectors]))


def history_selector(cases):
    return digest(sorted(order_visit_key(c) for c in cases if c.mrn and c.case_no))


class OrderIndexes:
    """Keep exact query coverage separate from the latest verified state of each order.

    Call required_steps/acquire for coverage and current for display, report
    acquisition and downstream tools. A bounded read can update existing
    encounters without ever certifying that the history was fully queried.
    """

    def __init__(self, app, mrn, cases, *, visits_saved=""):
        if any(not isinstance(c, VisitCase) or c.patient_mrn != mrn for c in cases):
            raise ValueError("醫囑清單病人不符。")
        self.app, self.mrn, self.cases = app, mrn, cases
        self.store = app.analysis.store
        self.allowed = {mrn, *(c.mrn for c in cases)}
        self.visits_saved = visits_saved

    @cached_property
    def selector(self):
        return history_selector(self.cases)

    @cached_property
    def visit_keys(self):
        return {order_visit_key(c) for c in self.cases if c.case_type == "O"}

    @cached_property
    def contexts(self):
        # A new visit can renumber the list. A supplement is tied to the
        # encounter and its selectors, independently of that list position.
        contexts = {}
        for case in self.cases:
            if not case.mrn or not case.case_no:
                continue
            proof = digest([case.identity, case.doctor_card, case.doctor_name,
                            case.section_name, visit_detail_params(case.detail_params)])
            for source in (self.mrn, case.mrn):
                key = source, case.case_type, case.case_no
                if contexts.setdefault(key, proof) != proof:
                    contexts[key] = None
        return {key: proof for key, proof in contexts.items() if proof}

    def _proof(self, row):
        if not order_in_context(row, self.contexts, history_mrn=self.mrn):
            return None
        key = row["mrn"], row["case_type"], row["case_no"]
        # Never downgrade an existing encounter proof when its selectors
        # change. History-only observations have a distinct provenance.
        return self.contexts.get(key) or digest(["patient_history", *key])

    def _recent(self, step):
        if not step:
            return
        # Older cached windows had no per-encounter proof. Do not promote
        # their contents without a new, verified observation.
        metadata = step["assessment"].get("observations", {})
        if not metadata or not isinstance(metadata, dict):
            return
        for row in step["payload"]:
            try:
                self.validate([row], None)
                key, proof = order_identity(row), self._proof(row)
                observation = metadata.get(key)
                if (proof and observation and observation["visit"] == proof
                        and isinstance(observation.get("at"), str) and observation["at"]):
                    yield key, row, observation
            except (ValueError, TypeError, KeyError, AttributeError):
                continue

    def save_recent(self, category, rows, start, end, saved, assessment):
        """Persist only observed, unambiguous orders. An absent row is not a cancellation."""
        self.validate(rows, None)
        if category not in {"*", "OR"} or not start or start > end:
            raise ValueError("醫囑補查範圍不正確。")
        if assessment.get("complete") is False or assessment.get("issues"):
            return
        key = "orders-recent:" + category
        observations, records = {}, defaultdict(list)
        with self.store.library.batch():
            for identity, row, observed in self._recent(self.store.step(self.mrn, key)):
                observations[identity] = observed
                records[identity].append(row)
            updated = set()
            for row in rows:
                day = iso_day(row.get("execution_date")) or iso_day(row.get("order_date"))
                if not start <= day <= end or not (proof := self._proof(row)):
                    continue
                identity = order_identity(row)
                if identity not in updated:
                    if observations.get(identity, {}).get("at", "") >= saved:
                        continue
                    records[identity].clear()
                    updated.add(identity)
                records[identity].append(row)
                observations[identity] = {"at": saved, "visit": proof}
            if not updated:
                return
            payload = [row for variants in records.values() for row in variants]
            # Keep the version history in the main store for complete
            # snapshots, not a new copy of all prior observations per poll.
            info = dict(assessment, complete=False, observations=observations,
                        last_window=[start, end], item_count=len(payload))
            self.store.save_step(self.mrn, key, "order_index", payload, self.app.username,
                                 assessment=info, version=False)

    def current(self, *, categories=("*", "OR"), case_keys=None, single=None):
        """Read a consistent order projection in one batch, retaining alternate report links."""
        cases = {digest(c.identity): c for c in self.cases if c.case_type == "O"
                 and (single is None or c.identity == single.identity)}
        history = {"orders-history:" + category: category for category in categories}
        recent = {"orders-recent:" + category: category for category in categories}
        encounters = {"orders-case:" + key: key for key in cases}
        steps = self.store.steps_for(self.mrn, [*history, *recent, *encounters])
        grouped, latest = defaultdict(list), ""

        def include(source, row, at, complete=True):
            nonlocal latest
            if single is not None:
                if not order_in_context(row, {(single.mrn, single.case_type, single.case_no)}):
                    return
                if source in {"*", "OR"} and (single.mrn, single.case_type, single.case_no) not in self.contexts:
                    return
            status = classify_order_execution(row.get("status", ""))
            dated = bool(row.get("execution_date"))
            rank = (complete, status != "UNKNOWN" or dated, at, status == "COMPLETED", dated)
            grouped[order_identity(row)].append((rank, source, row))
            latest = max(latest, at)

        for key, source in history.items():
            step = steps.get(key)
            if not step:
                continue
            proof = step["assessment"].get("query_selector_sha256")
            if proof and proof != self.selector:
                continue
            for row in step["payload"]:
                # Old snapshots may predate validation of nested references.
                # Reject before ranking so a bad row cannot change a valid one.
                try:
                    self.validate([row], None)
                except (TypeError, ValueError):
                    continue
                include(source, row, step["saved_at"], order_index_complete(step))
        for key, source in recent.items():
            for _, row, observation in self._recent(steps.get(key)):
                include(source, row, observation["at"])
        for key, source in encounters.items():
            step = steps.get(key)
            if not step:
                continue
            case = cases[source]
            proof = step["assessment"].get("query_selector_sha256")
            if proof and proof != digest(order_visit_key(case)):
                continue
            try:
                self.validate(step["payload"], case)
            except (TypeError, ValueError):
                continue
            for row in step["payload"]:
                # A narrowly scoped analysis must not import unrelated
                # historical cases just because another tool cached them.
                if case_keys is not None and source not in case_keys and (
                        not proof or order_identity(row) not in grouped):
                    continue
                include(source, row, step["saved_at"], order_index_complete(step))

        sources = defaultdict(list)
        for variants in grouped.values():
            # Status and execution date are a pair. The variant with the
            # most links may be an older, still pending version.
            winner = max(variants, key=lambda variant: variant[0])[2]
            for _, source, row in variants:
                if row is not winner:
                    row = {**row, "status": winner.get("status", ""),
                           "execution_date": winner.get("execution_date", "")}
                sources[source].append(row)
        return dict(sources), latest

    def query_key(self, category, case):
        if case is not None:
            visit = order_visit_key(case)
            if case.patient_mrn != self.mrn or visit not in self.visit_keys:
                raise ValueError("醫囑就診不在已核對的病人索引。")
            return "orders-case:" + digest(case.identity), digest(visit)
        if category not in {"*", "OR"}:
            raise ValueError("醫囑類別不符。")
        return "orders-history:" + category, self.selector

    def matches(self, step, selector):
        proof = step["assessment"].get("query_selector_sha256")
        # Legacy rows have no proof. Only accept them when the verified
        # visit snapshot was already available when the index was obtained.
        return proof == selector if proof else bool(self.visits_saved and self.visits_saved <= step["saved_at"])

    def history_queries(self):
        yield "*", None
        yield "OR", None
        cutoff = today() - timedelta(days=OrderHistoryFilter().lookback_days)
        for case in {c.identity: c for c in self.cases if c.case_type == "O" and c.visit_date and c.visit_date < cutoff}.values():
            yield None, case

    def required_steps(self, single=None, *, queries=None):
        if queries is None:
            queries = [(None, single)] if single else self.history_queries()
        requested = [(self.query_key(category, case), case) for category, case in queries]
        cached = self.store.steps_for(self.mrn, (key for (key, _), _ in requested))
        steps = []
        for (key, selector), case in requested:
            step = cached.get(key)
            if step and self.matches(step, selector):
                try:
                    self.validate(step["payload"], case)
                    if step["assessment"].get("issues"):
                        step = {**step, "assessment": {**step["assessment"], "complete": False}}
                except (ValueError, TypeError):
                    step = None
            else:
                step = None
            steps.append(step)
        return steps

    def validate(self, rows, case):
        if case is not None:
            validate_case_orders(rows, case)
        else:
            validate_order_index(rows, self.allowed)
            if any(not order_in_context(row, self.contexts if row["mrn"] != self.mrn else (),
                                        history_mrn=self.mrn) for row in rows):
                raise ValueError("歷年醫囑的病人或報告參照不符。")

    def _save(self, key, case, rows, saved, assessment):
        if assessment["issues"]:
            # A partial response must not erase other verified rows. Do not
            # carry over an earlier result after an encounter selector change.
            previous = self.store.step(self.mrn, key)
            retained = {}
            if previous and self.matches(previous, assessment["query_selector_sha256"]):
                for order in previous["payload"]:
                    try:
                        self.validate([order], case)
                    except (TypeError, ValueError):
                        continue
                    retained[order_identity(order)] = order
            retained.update({order_identity(order): order for order in rows})
            rows = list(retained.values())
        assessment.update(item_count=len(rows), availability="AVAILABLE" if rows else "EMPTY")
        self.store.save_step(self.mrn, key, "order_index", rows, self.app.username, assessment=assessment)
        return rows, saved

    def acquire(self, *, category=None, case=None, force=False, readiness=None, retain_on_error=False):
        key, selector = self.query_key(category, case)

        def load():
            step = self.store.step(self.mrn, key)
            if not order_index_complete(step) or step["assessment"].get("issues") or not self.matches(step, selector):
                return None
            try:
                self.validate(step["payload"], case)
            except (TypeError, ValueError):
                return None
            return step["payload"], step["saved_at"], step["assessment"]

        def fetch():
            with self.app.sdk_factory(self.app.settings) as sdk:
                if readiness:
                    readiness.ensure(sdk, "prq")
                try:
                    if case is not None:
                        orders = sdk.orders.get_case_orders(case)
                    else:
                        orders = sdk.orders.get_order_history(self.mrn, OrderHistoryFilter(category=category),
                                                              verified_cases=self.cases)
                except (AcquisitionDeferred, Cancelled, StorageError):
                    raise
                except Exception as exc:
                    # Do not publish a failed transient read as a new partial
                    # snapshot to other subscribers of this shared query.
                    if not retain_on_error or should_pause(exc) or retryable(exc):
                        raise
                    assessment = clean(assess_order_index([]))
                    assessment.update(complete=False, issues=[clean(error_info(exc))], query_selector_sha256=selector)
                    return Acquisition([], "network", timestamp(), assessment)
            if not isinstance(orders, list):
                raise ValueError("醫囑索引格式不正確。")
            assessment = clean(assess_order_index(orders))
            assessment["query_selector_sha256"] = selector
            rows = []
            for order in clean(orders):
                try:
                    self.validate([order], case)
                except (TypeError, ValueError):
                    code = ("ORDER_REF_CASE_MISMATCH" if case and isinstance(order, dict)
                            and order.get("mrn") == case.mrn else "ORDER_REF_MRN_MISMATCH")
                    assessment["issues"].append({"code": code, "category": "PARSE"})
                else:
                    rows.append(order)
            if assessment["issues"]:
                assessment["complete"] = False
            return Acquisition(rows, "network", timestamp(), assessment)

        def save(rows, saved, assessment):
            return self._save(key, case, rows, saved, assessment)

        return self.app.resources.acquire((key, selector), self.mrn, "orders",
                                          load=load, fetch=fetch, save=save, force=force)
