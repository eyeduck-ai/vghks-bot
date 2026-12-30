"""Account-local clinical acquisitions shared after scope checks, never HTTP/session state."""
from __future__ import annotations

import copy
import hashlib
import threading
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from time import monotonic

from vghks_sdk import ParseError, SoapRecord, VisitCase
from vghks_sdk.core.errors import SDKError
from vghks_sdk.models import BinaryAsset, to_jsonable

from .analysis_store import digest
from .bot_store import fresh
from .library import encounter_cache
from .performance_history import owner, resource_kind
from .scanner import Cancelled
from .settings import timestamp
from .tool_policy import CACHE


@dataclass(frozen=True)
class Acquisition:
    value: object
    source: str
    saved_at: str
    assessment: dict = field(default_factory=dict)
    acquisition_id: str = ""
    producer_task_id: str = ""


def _intact(path, sha, size):
    try:
        if path.stat().st_size != size:
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == sha
    except OSError:
        return False


@dataclass(frozen=True)
class _CaseProof:
    allowed: frozenset[str]
    fingerprint: str


@dataclass(frozen=True)
class _ReportCases:
    """A local report batch may reuse one verified list only during this login."""

    owner: object
    mrn: str
    epoch: tuple
    proof: _CaseProof


def _case_proof(mrn, visits):
    from .analysis_fetch import clean, validate_visits

    cases = clean(list(visits))
    validate_visits(cases, mrn)
    return _CaseProof(frozenset({mrn, *(c["mrn"] for c in cases)}), digest(cases))


def _child_reference_error(method, ref, payload):
    # A detail may point to several report sequences for the same encounter.
    # Compare with the requested parent, independent of the visit index.
    if method == "get_order_detail":
        field, keys, code = "report_refs", ("mrn", "case_type", "case_no"), "ORDER_REF_CASE_MISMATCH"
    elif method == "get_pacs_study":
        field, keys, code = "images", ("mrn", "request_no"), "PACS_REF_REQUEST_MISMATCH"
    else:
        return ""
    children = payload.get(field) if isinstance(payload, dict) else None
    if not isinstance(children, list) or any(
        not isinstance(child, dict) or any(child.get(key) != getattr(ref, key) for key in keys)
        for child in children
    ):
        return code
    return ""


class _Dedicated:
    """Reuse the account's verified snapshots, never its SDK or background worker."""

    def __init__(self, owner, mrn, sdk, cancel):
        self.owner, self.mrn, self.sdk, self.cancel = owner, mrn, sdk, cancel
        self._proof = None
        with owner.condition:
            self.session = owner.gateway.session_id
            self.login_epoch = owner.login_epoch
            self.epochs = {k: n for (patient, k), n in owner.epochs.items() if patient == mrn}
            self.check()

    def prepare_cases(self, visits):
        """Validate and fingerprint the verified list once for all report branches."""
        self.check("visits")
        self._proof = None
        self._proof = _case_proof(self.mrn, visits)
        return self._proof

    def check(self, category=None):
        owner = self.owner
        with owner.condition:
            if (self.cancel.is_set() or owner.closed or not owner.gateway.online
                    or self.session != owner.gateway.session_id or self.login_epoch != owner.login_epoch):
                raise Cancelled()
            if category is None:
                if any(n != self.epochs.get(k, 0) for (p, k), n in owner.epochs.items() if p == self.mrn):
                    raise Cancelled()
            elif self.epochs.get(category, 0) != owner.epochs.get((self.mrn, category), 0):
                raise Cancelled()
            if self._proof and self.epochs.get("visits", 0) != owner.epochs.get((self.mrn, "visits"), 0):
                raise Cancelled()

    def _load(self, category, load):
        # Mirrored indexes, asset ownership and the selected descriptor must
        # come from a single snapshot. Never keep it open across a download.
        with self.owner.app.store.library.read_snapshot():
            cached = load()
        self.check(category)
        if cached is None:
            return None
        if len(cached) > 2 and (cached[2].get("complete") is False or cached[2].get("issues")):
            return None
        return self.owner._cached(cached)

    def acquire(self, resource, category, *, load, fetch, save, force=False):
        with self.owner.coalesce(self.mrn, resource, category, self.cancel, force=force, background=True):
            try:
                result = self._acquire(resource, category, load=load, fetch=fetch, save=save, force=force)
            except Exception:
                self.owner.gateway.performance.count("acquisition_error", tool="retina", detail=resource_kind(resource))
                raise
            self.owner._observe(resource, self.mrn, result, dedicated=True, force=force)
        return result

    def _acquire(self, resource, category, *, load, fetch, save, force):
        owner, key = self.owner, (self.mrn, *resource)
        with owner.condition:
            self.check(category)
            if not force and (cached := self._load(category, load)) is not None:
                return cached
            # A dedicated acquisition can race a foreground refresh. Reserve
            # its own generation so an older response cannot replace it.
            generation = owner.generations.get(key, 0) + 1
            owner.generations[key] = generation
        # Hospital review dialogs, SDK requests and pacing all remain on the
        # caller's thread. No registry or library lock spans a network call.
        result = fetch()
        value = result.value if isinstance(result, Acquisition) else result
        assessment = dict(result.assessment) if isinstance(result, Acquisition) else {}
        identifier, saved = uuid.uuid4().hex, timestamp()
        assessment["acquisition_ref"] = {"id": identifier, "producer_task_id": ""}
        with owner.condition:
            self.check(category)
            owner.stats["network"] += 1
            if owner.promoted.get(key, 0) >= generation:
                if (cached := self._load(category, load)) is not None:
                    return cached
                raise Cancelled()
            if assessment.get("complete") is not False and not assessment.get("issues"):
                value, saved = save(value, saved, assessment)
                owner.promoted[key] = generation
                owner.gateway.performance.published("retina", digest([self.mrn, resource]))
            elif isinstance(value, BinaryAsset):
                raise ValueError("附件內容不完整。")
        return Acquisition(value, "network", saved, assessment, identifier)


@dataclass(eq=False)
class _Flight:
    key: tuple
    resource: tuple
    mrn: str
    category: str
    epoch: tuple
    generation: int
    load: object
    fetch: object
    save: object
    task: dict
    force: bool
    order: int
    cancel: threading.Event = field(default_factory=threading.Event)
    subscribers: dict[str, tuple[bool, str]] = field(default_factory=dict)
    priority: bool = False
    kinds: frozenset[str] = frozenset()
    bypassed: int = 0
    started: bool = False
    done: bool = False
    value: object = None
    error: BaseException | None = None
    saved_at: str = ""
    source: str = "network"
    assessment: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    diagnostic_emitted: bool = False

    def update_subscriber(self, subscriber, intent=None):
        # Called under the registry condition. Network admission can read these
        # snapshots without iterating a changing dict or acquiring this lock.
        if intent is None:
            if self.subscribers.pop(subscriber, None) is None:
                return
        else:
            self.subscribers[subscriber] = intent
        self.priority = any(urgent for urgent, _ in self.subscribers.values())
        self.kinds = frozenset(kind for _, kind in self.subscribers.values() if kind)


class ClinicalResources:
    """One bounded worker preserves account serial I/O and foreground queue priority.

    Registry/fence locks are held only for short cache reads or atomic saves,
    never while waiting for the gateway or another acquisition. The worker owns
    cancellation independently of the task that happened to ask first.
    """

    def __init__(self, app, *, pending_limit=64):
        self.app, self.gateway = app, app.gateway
        self.condition = threading.Condition(threading.RLock())
        self.pending_limit = pending_limit
        self.flights, self.pending = {}, []
        self.epochs, self.generations = {}, {}
        self.promoted = {}
        self.login_epoch = self.sequence = 0
        self.closed = False
        self.worker = None
        self.stats = {"network": 0, "shared": 0, "cache": 0}
        self._active = {}

    def _observe(self, resource, mrn, result, *, dedicated=False, force=False):
        kind = getattr(self.gateway.local, "task", {}).get("task_kind", "")
        tool = "retina" if dedicated else owner(kind)
        self.gateway.performance.acquisition(result.source, tool, digest([mrn, resource]),
                                             detail=resource_kind(resource), force=force)

    @contextmanager
    def coalesce(self, mrn, resource, category, cancel=None, *, force=False, background=False):
        """Wait only for publication, never hand another connection's SDK result to a caller.

        Every consumer repeats its own scope, integrity and freshness checks.
        Force refreshes bypass the rendezvous. A blocked access dialog, slow
        peer or changed login must not hold up a clinician.
        """
        if force:
            yield
            return
        with self.condition:
            categories = (category,) if isinstance(category, str) else category
            epochs = tuple(self._epoch(mrn, c) for c in categories)
            key = (self.gateway.session_id, epochs, mrn, resource)
            limit = monotonic() + (CACHE.background_join_seconds if background else CACHE.foreground_join_seconds)
            blocked = False
            while self._active.get(key):
                if self.closed or cancel is not None and cancel.is_set():
                    raise Cancelled()
                if key[0] != self.gateway.session_id or epochs != tuple(self._epoch(mrn, c) for c in categories):
                    raise Cancelled()
                remaining = limit - monotonic()
                if remaining <= 0 or self.gateway.pending_access.is_set():
                    break
                blocked = True
                self.condition.wait(min(.04, remaining))
            if self._active.get(key) or blocked:
                self.gateway.performance.count("join_bypass" if self._active.get(key) else "joined_wait",
                                               detail=resource_kind(resource))
            self._active[key] = self._active.get(key, 0) + 1
        try:
            yield
        finally:
            with self.condition:
                self._active[key] -= 1
                if not self._active[key]:
                    del self._active[key]
                self.condition.notify_all()

    def _epoch(self, mrn, category):
        return self.login_epoch, self.epochs.get((mrn, category), 0)

    def dedicated(self, mrn, sdk, cancel):
        return _Dedicated(self, mrn, sdk, cancel)

    def _sdk(self, dedicated):
        return nullcontext(dedicated.sdk) if dedicated is not None else self.app.sdk_factory(self.app.settings)

    def _cached(self, cached):
        self.stats["cache"] += 1
        assessment = copy.deepcopy(cached[2]) if len(cached) > 2 else {}
        receipt = assessment.get("acquisition_ref", {})
        return Acquisition(copy.deepcopy(cached[0]), "cache", cached[1],
                           assessment, receipt.get("id", ""), receipt.get("producer_task_id", ""))

    @contextmanager
    def invalidation(self, mrns=(), categories=()):
        # Same order as promotion: registry/fence first, then library transaction.
        with self.condition:
            selected, kinds = set(mrns), set(categories)
            for mrn in selected:
                for category in kinds:
                    self.epochs[mrn, category] = self.epochs.get((mrn, category), 0) + 1
            for flight in self.flights.values():
                if flight.mrn in selected and flight.category in kinds:
                    flight.cancel.set()
            self.condition.notify_all()
            yield

    def reset(self):
        with self.condition:
            self.login_epoch += 1
            for flight in self.flights.values():
                flight.cancel.set()
            self.condition.notify_all()

    def close(self, *, wait=False):
        with self.condition:
            self.closed = True
            self.login_epoch += 1
            for flight in self.flights.values():
                flight.cancel.set()
            self.condition.notify_all()
            worker = self.worker
        if wait and worker and worker is not threading.current_thread():
            worker.join()

    def _rank(self, flight):
        if flight.priority:
            return 0
        return 1 if flight.bypassed >= 5 or not self.gateway.focus.kinds().isdisjoint(flight.kinds) else 2

    def _higher_priority_waiting(self, current):
        with self.condition:
            rank = self._rank(current)
            return any(not value.cancel.is_set() and self._rank(value) < rank for value in self.pending)

    def _run(self):
        from .bot_gateway import AcquisitionDeferred

        while True:
            with self.condition:
                while not self.pending and not self.closed:
                    self.condition.wait()
                if not self.pending:
                    return
                flight = min(self.pending, key=lambda value: (self._rank(value), value.order))
                self.pending.remove(flight)
                if not flight.priority:
                    for pending in self.pending:
                        if pending.order < flight.order:
                            pending.bypassed += 1
                flight.started = True
            deferred = False
            self.gateway.local.diagnostic_emitted = False
            rendezvous = ExitStack()
            try:
                if flight.cancel.is_set():
                    raise Cancelled()
                rendezvous.enter_context(self.coalesce(flight.mrn, flight.resource[1:], flight.category,
                                                        flight.cancel, force=flight.force, background=not flight.priority))
                with self.condition:
                    if flight.epoch != self._epoch(flight.mrn, flight.category):
                        raise Cancelled()
                    cached = None if flight.force else flight.load()
                if cached is not None:
                    value, saved = cached[:2]
                    assessment = cached[2] if len(cached) > 2 else {}
                    source = "cache"
                else:
                    with self.gateway.task_context(flight.task.get("task_id", ""),
                            flight.task.get("task_kind", "clinical_resource"), flight.cancel, acquisition_id=flight.id), \
                            self.gateway.query_priority(lambda flight=flight: flight.priority,
                                lambda flight=flight: self._higher_priority_waiting(flight),
                                focused=lambda flight=flight: self._rank(flight) == 1):
                        value = flight.fetch()
                    assessment = value.assessment if isinstance(value, Acquisition) else {}
                    if isinstance(value, Acquisition):
                        value = value.value
                    source, saved = "network", timestamp()
                    assessment = {**assessment, "acquisition_ref": {"id": flight.id,
                        "producer_task_id": flight.task.get("task_id", "")}}
                    with self.condition:
                        if self.closed or flight.epoch != self._epoch(flight.mrn, flight.category):
                            raise Cancelled()
                        # Never replace a newer completed refresh. A queued
                        # force still allows an earlier success to be retained.
                        if flight.generation >= self.promoted.get(flight.resource, 0):
                            value, saved = flight.save(value, saved, assessment)
                            self.promoted[flight.resource] = flight.generation
                            self.gateway.performance.published(owner(flight.task.get("task_kind", "")),
                                                               digest([flight.mrn, flight.resource[1:]]))
                        elif isinstance(value, BinaryAsset):
                            # A newer dedicated download already won. Callers
                            # expect the saved descriptor, never raw SDK bytes.
                            latest = flight.load()
                            if latest is None:
                                raise Cancelled()
                            value, saved = latest[:2]
                            assessment = latest[2] if len(latest) > 2 else {}
                        self.stats["network"] += 1
                with self.condition:
                    flight.value, flight.saved_at, flight.source = copy.deepcopy(value), saved, source
                    flight.assessment = copy.deepcopy(assessment)
            except AcquisitionDeferred:
                with self.condition:
                    deferred = True
                    flight.started = False
                    self.pending.append(flight)
            except BaseException as exc:
                with self.condition:
                    flight.error = exc
                    flight.diagnostic_emitted = getattr(self.gateway.local, "diagnostic_emitted", False)
            finally:
                rendezvous.close()
                with self.condition:
                    if not deferred:
                        flight.done = True
                        if self.flights.get(flight.key) is flight:
                            self.flights.pop(flight.key)
                    self.condition.notify_all()

    def _receipt(self, value, resource, *, failed=False):
        task_id = getattr(self.gateway.local, "task", {}).get("task_id", "")
        if task_id:
            receipt = {"logical": True, "acquisition_id": value.acquisition_id or uuid.uuid4().hex,
                       "source": value.source, "producer_task_id": value.producer_task_id}
            try:
                # This is a logical consumption receipt, not another SDK/HTTP read.
                self.app.review.db.sdk_event(session_id=self.gateway.session_id, task_id=task_id,
                    service="clinical_resources", method=resource[0], status="error" if failed else "ok",
                    assessment=receipt)
            except Exception:
                pass  # Audit storage cannot turn a verified acquisition into a failure.

    def acquire(self, resource, mrn, category, **options):
        try:
            value = self._acquire(resource, mrn, category, **options)
        except Exception as exc:
            if options.get("dedicated") is None:
                kind = getattr(self.gateway.local, "task", {}).get("task_kind", "")
                self.gateway.performance.count("acquisition_error", tool=owner(kind), detail=resource_kind(resource))
            receipt = getattr(exc, "acquisition_receipt", {})
            self._receipt(Acquisition(None, receipt.get("source", "cancelled"), "", {},
                receipt.get("id", ""), receipt.get("producer_task_id", "")), resource, failed=True)
            raise
        self._receipt(value, resource)
        if options.get("dedicated") is None:
            self._observe(resource, mrn, value, force=options.get("force", False))
        return value

    def _acquire(self, resource, mrn, category, *, load, fetch, save, force=False, pacing="normal", dedicated=None):
        from .jobs import BusyError

        if dedicated is not None:
            if dedicated.owner is not self or dedicated.mrn != mrn:
                raise ValueError("專屬連線的帳號或病人不符。")
            return dedicated.acquire(resource, category, load=load, fetch=fetch, save=save, force=force)
        cancel = getattr(self.gateway.local, "cancel", None)
        # Direct interactive readers have no queued job. Keep their priority
        # when moving the acquisition from the caller to the shared worker.
        foreground = bool(getattr(self.gateway.local, "foreground", False)
                          or not getattr(self.gateway.local, "task", None))
        subscriber = uuid.uuid4().hex
        with self.condition:
            if self.closed or cancel is not None and cancel.is_set():
                raise Cancelled()
            # Cached values never establish or restore PRQ patient context.
            if not force and (cached := load()) is not None:
                return self._cached(cached)
            resource = (mrn, *resource)
            if force:
                self.generations[resource] = self.generations.get(resource, 0) + 1
            generation = self.generations.get(resource, 0)
            key = (resource, self._epoch(mrn, category), self.gateway.session_id,
                   self.gateway.auth_generation, generation, pacing, subscriber if force else "normal")
            flight = self.flights.get(key)
            if flight is not None and flight.cancel.is_set():
                flight = None
            shared = flight is not None
            if flight is None:
                if len(self.pending) >= self.pending_limit:
                    raise BusyError("此帳號的資料取得佇列已額滿，請稍後重試。")
                self.sequence += 1
                flight = _Flight(key, resource, mrn, category, self._epoch(mrn, category), generation,
                                 load, fetch, save, dict(getattr(self.gateway.local, "task", {})),
                                 force, self.sequence)
                self.flights[key] = flight
                self.pending.append(flight)
            kind = getattr(self.gateway.local, "task", {}).get("task_kind", "")
            flight.update_subscriber(subscriber, (foreground, kind))
            if self.worker is None:
                self.worker = threading.Thread(target=self._run, name="clinical-resources", daemon=True)
                self.worker.start()
            self.condition.notify_all()
        deadline = monotonic() + self.gateway.wait_timeout
        try:
            with self.condition:
                while not flight.done:
                    if cancel is not None and cancel.is_set():
                        flight.update_subscriber(subscriber)
                        if not flight.subscribers:
                            flight.cancel.set()
                        # A cancelled interactive reader must release its gate
                        # reservation before the background owners can resume.
                        if not flight.started or (foreground and flight.subscribers):
                            raise Cancelled()
                    # Once I/O starts its original SDK timeouts/backoff apply.
                    # Pending subscriptions retain the existing bounded wait.
                    if not flight.started and monotonic() >= deadline:
                        raise BusyError("等待共用資料取得逾時，原查詢仍在執行。")
                    self.condition.wait(.1)
                if flight.error is not None:
                    if flight.diagnostic_emitted:
                        self.gateway.local.diagnostic_emitted = True
                    error = copy.copy(flight.error)
                    error.acquisition_receipt = {"id": flight.id, "source": "shared" if shared else "network",
                                                "producer_task_id": flight.task.get("task_id", "")}
                    raise error
                source = "shared" if shared and flight.source == "network" else flight.source
                self.stats[source] += int(source != "network")
                return Acquisition(copy.deepcopy(flight.value), source, flight.saved_at, copy.deepcopy(flight.assessment),
                                   flight.id, flight.task.get("task_id", ""))
        finally:
            with self.condition:
                flight.update_subscriber(subscriber)
                if not flight.subscribers and not flight.done:
                    flight.cancel.set()
                self.condition.notify_all()

    def _save_visits(self, mrn, cases, assessment):
        with self.app.store.library.batch():
            previous = self.app.analysis.store.step(mrn, "visits")
            # A patient-context check renews freshness even if the encounter
            # selectors did not change. Preserve the validity of legacy order
            # indexes built against this exact verified list.
            if (previous and previous["payload"] == cases and previous["assessment"].get("complete") is not False
                    and not previous["assessment"].get("issues")):
                assessment = {**assessment, "same_since": previous["assessment"].get("same_since") or previous["saved_at"]}
            document = self.app.review.db.save("visits", {"id": mrn, "mrn": mrn, "cases": cases,
                                                           "assessment": assessment})
            self.app.analysis.store.save_step(mrn, "visits", "visits", cases, self.app.username,
                                              assessment=assessment)
        return cases, document["updated_at"]

    def verified_visits(self, scope):
        """Verify the dedicated PRQ context live; share only its validated, sanitized list."""
        from vghks_sdk import assess_data

        from .analysis_fetch import clean, validate_visits
        from .clinical_identity import verified_visit_cases

        if scope.owner is not self:
            raise ValueError("專屬連線的帳號不符。")
        mrn = scope.mrn
        key = (mrn, "visits")
        with self.condition:
            scope.check("visits")
            generation = self.generations.get(key, 0) + 1
            self.generations[key] = generation
        visits = verified_visit_cases(scope.sdk, mrn)
        cases, assessment = clean(visits), clean(assess_data(visits))
        validate_visits(cases, mrn)
        with self.condition:
            scope.check("visits")
            if (self.promoted.get(key, 0) < generation and assessment.get("complete") is not False
                    and not assessment.get("issues")):
                self._save_visits(mrn, cases, assessment)
                self.promoted[key] = generation
        # A simultaneous main-session refresh cannot establish the dedicated
        # SDK's session context. Only return the dedicated, original models.
        return visits

    def visits(self, mrn, *, force=False, readiness=None):
        from .analysis_fetch import clean, model, validate_visits

        store, db = self.app.analysis.store, self.app.review.db
        def load():
            values = []
            document = db.get("visits", mrn, required=False)
            step = store.step(mrn, "visits")
            if any(saved and saved.get("assessment", {}).get("complete") is False for saved in (document, step)):
                return None
            for value, saved in ((document.get("cases"), document.get("updated_at")) if document else (None, ""),
                                 (step["payload"], step["saved_at"]) if step else (None, "")):
                if value is not None and fresh(saved, CACHE.visit_list_seconds):
                    if step and value is step["payload"] and step.get("assessment", {}).get("complete") is False:
                        continue
                    validate_visits(value, mrn)
                    assessment = document.get("assessment", {}) if document and value is document.get("cases") else step.get("assessment", {}) if step else {}
                    values.append((value, saved, assessment))
            return max(values, key=lambda value: value[1]) if values else None
        def fetch():
            from vghks_sdk import assess_data

            with self.app.sdk_factory(self.app.settings) as sdk:
                if readiness:
                    readiness.ensure(sdk, "prq")
                value = sdk.records.get_visit_cases(mrn)
            if not isinstance(value, list) or any(not isinstance(case, VisitCase) or case.patient_mrn != mrn for case in value):
                raise ValueError("就診索引病人不符或格式不正確。")
            return Acquisition(clean(value), "network", timestamp(), clean(assess_data(value)))
        def save(value, _saved, assessment):
            return self._save_visits(mrn, value, assessment)
        result = self.acquire(("visits",), mrn, "visits", load=load, fetch=fetch, save=save, force=force)
        # Validate old cache before use as well; never infer identity from its key.
        validate_visits(result.value, mrn)
        for value in result.value:
            model(VisitCase, value)
        return result

    @staticmethod
    def usable_numeric_history(mrn, step):
        from .analysis_fetch import validate_patient
        from .sdk_orders import order_index_complete

        if not order_index_complete(step):
            return False
        value = step["payload"]
        if (not isinstance(value, dict) or value.get("mrn") != mrn or step["assessment"].get("issues")
                or not isinstance(value.get("tables"), list)
                or any(not isinstance(t, dict) or t.get("parsing_issues") for t in value["tables"])):
            return False
        validate_patient(value, mrn)
        return True

    def numeric_history(self, mrn, *, force=False, readiness=None):
        """One all-department index for chart review and analysis.

        Never accept a department-filtered or shortened IVI supplement here.
        Index refreshes are explicit and independent of individual encounters.
        """
        from vghks_sdk import assess_data
        from vghks_sdk.models import NumericHistoryFilter, NumericHistoryReport

        from .analysis_fetch import clean, validate_patient

        store = self.app.analysis.store

        def load():
            step = store.step(mrn, "numeric-history")
            if not self.usable_numeric_history(mrn, step):
                return None
            return step["payload"], step["saved_at"], step["assessment"]

        def fetch():
            with self.app.sdk_factory(self.app.settings) as sdk:
                if readiness:
                    readiness.ensure(sdk, "prq")
                report = sdk.records.get_numeric_history(mrn, NumericHistoryFilter())
            if not isinstance(report, NumericHistoryReport) or report.mrn != mrn:
                raise ValueError("歷年數值報告病人不符。")
            value, assessment = clean(report), clean(assess_data(report))
            validate_patient(value, mrn)
            if any(t.parsing_issues for t in report.tables):
                assessment["complete"] = False
            return Acquisition(value, "network", timestamp(), assessment)

        def save(value, saved, assessment):
            store.save_step(mrn, "numeric-history", "numeric", value, self.app.username, assessment=assessment)
            return value, saved

        return self.acquire(("numeric_history",), mrn, "numeric", load=load, fetch=fetch, save=save, force=force)

    def cached_surgery_index(self, mrn, *, all_surgeries=False, allow_stale=False):
        """An eye-only snapshot covers all specialties only if no rows were excluded."""
        store = self.app.analysis.store
        if not all_surgeries:
            return store.step(mrn, "surgery-index")
        steps = store.steps_for(mrn, ["surgery-index", "surgery-index:all"])
        eye, full = steps.get("surgery-index"), steps.get("surgery-index:all")
        if eye and eye["payload"].get("source_count") == len(eye["payload"]["records"]):
            return eye
        if (full and (allow_stale or not eye or full["saved_at"] >= eye["saved_at"])
                and full["payload"].get("source_count") == len(full["payload"]["records"])):
            return full
        return None

    def surgery_index(self, mrn, *, force=False, readiness=None, dedicated=None, all_surgeries=False):
        """One patient-scoped PRQ history for IVI, glaucoma and batch downloads."""
        from .analysis_fetch import validate_patient
        from .bot_gateway import ServiceProxy
        from .retina_download.archive import filtered
        from .retina_download.special import surgery_index

        store = self.app.analysis.store

        def load():
            step = self.cached_surgery_index(mrn, all_surgeries=all_surgeries)
            if not step or not fresh(step["saved_at"], CACHE.today_seconds):
                return None
            value = step["payload"]
            if (value.get("mrn") != mrn or value.get("issues")
                    or step["assessment"].get("complete") is False):
                return None
            validate_patient(value, mrn)
            return value, step["saved_at"], step["assessment"]

        def fetch():
            with self._sdk(dedicated) as sdk:
                if readiness:
                    readiness.ensure(sdk, "prq")
                index = (sdk.records.get_surgery_history(mrn, as_index=True, all_surgeries=all_surgeries)
                         if isinstance(sdk.records, ServiceProxy)
                         else surgery_index(sdk, mrn, all_surgeries=all_surgeries))
                value = filtered(index, export=False)
            issues = [{"code": code} for code in dict.fromkeys(value["issues"])]
            return Acquisition(value, "network", timestamp(), {"complete": not issues, "issues": issues})

        def save(value, saved, assessment):
            # One SDK response can cover both scopes. Other tools must only
            # ever see the original eye-only projection and its own issues.
            with store.library.batch():
                other = all_surgeries and any(r["category"] == "other" for r in value["records"])
                eye, info = value, assessment
                if other:
                    rows = [r for r in value["records"] if r["category"] != "other"]
                    issues = [code for r in rows for code in r["issues"]]
                    eye = {**value, "records": rows, "issues": issues}
                    info = {**assessment, "complete": not issues,
                            "issues": [{"code": code} for code in dict.fromkeys(issues)]}
                store.save_step(mrn, "surgery-index", "surgery_index", eye, self.app.username, assessment=info)
                if other:
                    store.save_step(mrn, "surgery-index:all", "surgery_index", value, self.app.username,
                                    assessment=assessment)
            return value, saved

        resource = ("surgery_index", "all") if all_surgeries else ("surgery_index",)
        return self.acquire(resource, mrn, "analysis", load=load, fetch=fetch, save=save,
                            force=force, dedicated=dedicated)

    def surgery_record(self, mrn, index, reference, *, dedicated=None):
        """The SDK's surgery and order PDF readers share the same validated PRQ file."""
        from vghks_sdk.models import PdfAttachmentRef

        if (index.get("mrn") != mrn or reference.get("mrn") != mrn
                or not any(reference in row.get("refs", ()) for row in index["records"])):
            raise ValueError("手術紀錄不在此病人的手術清單。")
        PdfAttachmentRef(**reference)
        return self.branch(mrn, PdfAttachmentRef, "download_pdf", reference,
                           dedicated=dedicated, surgery=True, verify_asset=True)

    def case_numeric(self, mrn, case, *, force=False, readiness=None, dedicated=None):
        from .analysis_fetch import clean, validate_case_report
        from .review import case_key

        if not isinstance(case, VisitCase) or case.patient_mrn != mrn:
            raise ValueError("單次數值報告就診識別不符。")
        store, db = self.app.analysis.store, self.app.review.db
        key, record_id = "numeric-case:" + digest(case.identity), case_key(case)
        def load():
            value = self.cached_numeric(self.app, mrn, case)
            return (value.value, value.saved_at, value.assessment) if value else None
        def fetch():
            from vghks_sdk import assess_data

            with self._sdk(dedicated) as sdk:
                if readiness:
                    readiness.ensure(sdk, "prq")
                report = sdk.records.get_numeric_report(case)
            if report.case.identity != case.identity or report.case.patient_mrn != mrn:
                raise ValueError("數值報告就診不符。")
            if self._case_selector(report.case) != self._case_selector(case):
                raise ValueError("數值報告完整就診參照不符。")
            value = clean(report)
            validate_case_report(value, mrn, case)
            value["query_selector_sha256"] = digest(self._case_selector(case))
            assessment = clean(assess_data(report))
            if any(table.parsing_issues for table in report.tables):
                assessment["complete"] = False
            return Acquisition(value, "network", timestamp(), assessment)
        def save(value, _saved, assessment):
            with self.app.store.library.batch():
                store.save_step(mrn, key, "numeric", value, self.app.username, assessment=assessment)
                document = db.save("numeric", {"id": record_id, "mrn": mrn, "record_id": record_id,
                    "status": "ready", "payload": value, "cached": False, "assessment": assessment})
            return value, document["updated_at"]
        return self.acquire(("case_numeric", digest(self._case_selector(case))), mrn, "numeric",
                            load=load, fetch=fetch, save=save, force=force, dedicated=dedicated)

    @classmethod
    def cached_numeric(cls, app, mrn, case, *, allow_stale=False, allow_partial=False):
        """One local-only compatibility reader, with exactly the live cache guards."""
        from .review import case_key

        if not isinstance(case, VisitCase) or case.patient_mrn != mrn or not case.visit_date:
            raise ValueError("單次數值報告就診識別不符。")
        record_id = case_key(case)
        step = app.analysis.store.step(mrn, "numeric-case:" + digest(case.identity))
        document = app.review.db.get("numeric", record_id, required=False)
        return cls.select_cached_numeric(mrn, case, step, document, allow_stale=allow_stale,
                                         allow_partial=allow_partial)

    @classmethod
    def select_cached_numeric(cls, mrn, case, step, document, *, allow_stale=False, allow_partial=False):
        from .analysis_fetch import validate_case_report
        from .review import case_key

        record_id = case_key(case)
        if document and (document.get("mrn") != mrn or document.get("record_id") != record_id):
            return None
        if not allow_partial and any(saved and saved.get("assessment", {}).get("complete") is False for saved in (document, step)):
            return None
        values = []
        for value, saved, assessment in (
                (step["payload"], step["saved_at"], step.get("assessment", {})) if step else (None, "", {}),
                (document.get("payload"), document.get("updated_at"), document.get("assessment", {})) if document else (None, "", {})):
            if not isinstance(value, dict) or not (allow_stale or encounter_cache(case.visit_date.isoformat(), saved)):
                continue
            tables = value.get("tables")
            if not isinstance(tables, list) or any(not isinstance(t, dict) for t in tables):
                continue
            if not allow_partial and (assessment.get("issues") or any(t.get("parsing_issues") for t in tables)):
                continue
            try:
                validate_case_report(value, mrn, case)
                valid = cls._same_case(value.get("case", {}), case, value.get("query_selector_sha256"))
            except (TypeError, ValueError, KeyError):
                continue
            if valid:
                values.append(Acquisition(copy.deepcopy(value), "cache", saved, copy.deepcopy(assessment)))
        return max(values, key=lambda value: value.saved_at) if values else None

    @classmethod
    def soap_selector_fields(cls, case):
        """Persist the same safe visit proof from every SOAP producer."""
        selector = cls._case_selector(case)
        fields = {"query_selector_sha256": digest(selector)}
        if case.case_type != "O":
            fields["case_type"] = case.case_type
        if selector.get("detail_params"):
            fields["detail_params"] = selector["detail_params"]
        return fields

    @classmethod
    def cached_soap_record(cls, record, mrn, case, *, dedicated=False, allow_stale=False, allow_partial=False):
        if (not record or not case.visit_date or case.patient_mrn != mrn or record.get("mrn") != mrn
                or not allow_stale and not encounter_cache(case.visit_date.isoformat(), record.get("updated_at"))):
            return False
        if (record.get("source_mrn") or mrn, record.get("case_no"), record.get("date"), record.get("section_code")) != (
                case.mrn, case.case_no, case.visit_date.isoformat(), case.section_code):
            raise ValueError("已存 SOAP 就診識別不符。")
        if any(expected not in (None, "") and record.get(field) != expected for field, expected in (
                ("case_index", case.index), ("doctor_card", case.doctor_card), ("doctor", case.doctor_name),
                ("section", case.section_name))):
            return False
        selector = cls._case_selector(case)
        if record.get("query_selector_sha256") != digest(selector):
            if record.get("query_selector_sha256") or selector.get("detail_params"):
                return False
        structure = record.get("soap_structure")
        if (not str(record.get("soap") or "").strip()
                or not allow_partial and isinstance(structure, dict) and structure.get("parsing_issues")):
            return False
        # IVI needs structured orders. Older plain-text notes remain readable
        # in the chart but cannot supply the evidence for injection analysis.
        return not dedicated or (isinstance(structure, dict) and all(
            isinstance(structure.get(k), list) for k in ("orders", "medications", "scanned_pdf_refs")))

    def soap(self, mrn, case, member=None, *, force=False, readiness=None, dedicated=None, require_medications=False):
        from .analysis_fetch import clean
        from .review import case_key
        from .soap_data import snapshot

        if not isinstance(case, VisitCase) or case.patient_mrn != mrn or not case.visit_date:
            raise ValueError("SOAP 就診識別不符。")
        library, record_id = self.app.store.library, case_key(case)
        member = copy.deepcopy(member or {})
        task_id = getattr(self.gateway.local, "task", {}).get("task_id", "")
        def load():
            record = library.get_record(record_id, include_versions=False)
            if not self.cached_soap_record(record, mrn, case, dedicated=dedicated is not None):
                return None
            # A legacy text-only chart can still be read, but medication
            # extraction requires rows. Missing unrelated scans do not matter.
            structure = record.get("soap_structure")
            if require_medications and not (isinstance(structure, dict) and isinstance(structure.get("medications"), list)):
                return None
            return {"record": record, "empty": False}, record["updated_at"]
        def fetch():
            with self._sdk(dedicated) as sdk:
                if readiness:
                    readiness.ensure(sdk, "prq")
                soap = sdk.records.get_soap(case)
            if not isinstance(soap, SoapRecord) or soap.case.identity != case.identity or soap.case.patient_mrn != mrn:
                raise ParseError("SOAP identity mismatch", code="BOT_SOAP_CASE_MISMATCH")
            if self._case_selector(soap.case) != self._case_selector(case):
                raise ParseError("SOAP complete case reference mismatch", code="BOT_SOAP_CASE_MISMATCH")
            empty = not soap.full_text.strip()
            if empty and dedicated is None:
                return {"record": None, "empty": True}
            record = {key: member.get(key, "") for key in ("name", "sex", "age", "birthday", "birthday_raw")}
            record.update(id=record_id, mrn=mrn, date=case.visit_date.isoformat(), section=case.section_name,
                section_code=case.section_code, case_no=case.case_no, source_mrn=case.mrn, case_index=case.index,
                doctor=case.doctor_name, doctor_card=case.doctor_card, updated_at=timestamp(),
                **self.soap_selector_fields(case), **snapshot(soap))
            value = {"record": clean(record), "empty": empty}
            # An attachment-only SOAP is useful to the IVI viewer, but must
            # not displace a full note in the account's searchable library.
            if dedicated is not None and (empty or soap.parsing_issues):
                return Acquisition(value, "network", timestamp(), {"complete": False})
            return value
        def save(value, saved, _assessment):
            if value["empty"]:
                return value, saved
            library.save_record(value["record"], self.app.username, task_id)
            record = library.get_record(record_id, include_versions=False)
            return {"record": record, "empty": False}, record["updated_at"]
        epoch = self._epoch(mrn, "soap")
        result = self.acquire(("soap", digest(self._case_selector(case))), mrn, "soap",
                              load=load, fetch=fetch, save=save, force=force, dedicated=dedicated)
        if not result.value["empty"] and task_id and dedicated is None:
            with self.condition:
                if epoch == self._epoch(mrn, "soap"):
                    with library.connect() as db:
                        db.execute("INSERT OR IGNORE INTO sources SELECT id,?,? FROM records WHERE id=? AND mrn=?",
                                   (self.app.username, task_id, record_id, mrn))
        return result

    @staticmethod
    def _case_selector(case):
        from .analysis_fetch import visit_detail_params

        value = to_jsonable(case)
        value["lookup_mrn"] = case.patient_mrn
        value["detail_params"] = visit_detail_params(case.detail_params)
        return value

    @classmethod
    def _same_case(cls, value, case, fingerprint=None):
        from .analysis_fetch import model

        try:
            actual, expected = cls._case_selector(model(VisitCase, value)), cls._case_selector(case)
            if fingerprint:
                if fingerprint != digest(expected):
                    return False
                # Older snapshots lack the safe detail selectors. Their hash
                # must still attest the selector before they can be reused.
                actual_detail, expected_detail = actual.pop("detail_params", None), expected.pop("detail_params", None)
                return actual == expected and (not actual_detail or actual_detail == expected_detail)
            return actual == expected
        except (ValueError, TypeError, KeyError):
            return False

    def prepare_cases(self, mrn, cases):
        """Validate once per report batch instead of once per attachment."""
        with self.condition:
            if self.closed:
                raise Cancelled()
            # The epoch changes on login, logout or visit deletion. Transparent
            # same-account SDK recovery can finish the current report batch.
            epoch = self._epoch(mrn, "visits")
        return _ReportCases(self, mrn, epoch, _case_proof(mrn, cases))

    def branch(self, mrn, cls, method, reference, *, verified_cases=(), force=False, fast_attachment=False,
               readiness=None, dedicated=None, surgery=False, verify_asset=False):
        """Share only reviewed report units; keep pacing and alias proofs distinct."""
        from vghks_sdk import assess_data

        from .analysis_fetch import clean, model, validate_patient
        from .encoding import report_attachment_downloads
        from .report_cache import branch_complete

        allowed_methods = {"get_order_detail", "get_order_report", "get_pacs_study", "download_pdf", "download_pacs_image"}
        if method not in allowed_methods:
            raise ValueError("此查詢不支援共用取得。")
        if surgery and (method != "download_pdf" or reference.get("mrn") != mrn):
            raise ValueError("手術紀錄參照不正確。")
        if isinstance(verified_cases, _ReportCases):
            with self.condition:
                if (dedicated is not None or verified_cases.owner is not self or verified_cases.mrn != mrn
                        or verified_cases.epoch != self._epoch(mrn, "visits")):
                    raise ValueError("就診清單驗證已失效。")
            proof = verified_cases.proof
        elif isinstance(verified_cases, _CaseProof):
            if dedicated is None or verified_cases is not dedicated._proof:
                raise ValueError("就診清單驗證已失效。")
            dedicated.check("visits")
            proof = verified_cases
        else:
            proof = _case_proof(mrn, verified_cases)
        source = reference.get("mrn", "")
        if source not in proof.allowed:
            raise ValueError("報告參照病歷號未經就診清單核對。")
        validate_patient(reference, source)
        ref = model(cls, reference)  # SDK constructors retain endpoint/path validation.
        binary = method in {"download_pdf", "download_pacs_image"}
        if fast_attachment and not binary:
            raise ValueError("只有報告附件可使用指定下載節奏。")
        key = method + ":" + digest(reference)
        keys = (key, "history-asset:" + key)
        store = self.app.analysis.store
        mime = "application/pdf" if method == "download_pdf" else "image/jpeg"
        repair = False

        def complete(value, assessment):
            if not branch_complete(value, assessment):
                return False
            if (dedicated is not None or verify_asset) and method == "get_pacs_study":
                return isinstance(value, dict) and (bool(value.get("images")) or value.get("data_status") == "EMPTY")
            return True

        def check_identity(value):
            if method in {"get_order_detail", "get_order_report"}:
                from .sdk_orders import validated_report_fields

                validated_report_fields(value.get("fields", {}), ref.mrn, ref.case_no)

        def load():
            # Both views usually describe the same attachment. Validate the
            # newest first and only examine the other copy on a miss.
            with store.library.read_snapshot() as db:
                steps = store.steps_for(mrn, keys)
                for saved in sorted(steps.values(), key=lambda row: row["saved_at"], reverse=True):
                    value, assessment = saved["payload"], saved.get("assessment", {})
                    if assessment.get("complete") is False or assessment.get("issues"):
                        continue
                    if binary:
                        try:
                            sha = value["digest"]
                            _, actual_mime = store.asset(sha)
                            if value.get("mime") != actual_mime or (dedicated is not None and actual_mime != mime):
                                continue
                            if not db.execute("SELECT 1 FROM analysis_asset_refs WHERE mrn=? "
                                              "AND key IN (?,?) AND digest=?", (mrn, *keys, sha)).fetchone():
                                continue
                        except (KeyError, ValueError, TypeError):
                            continue
                    elif not complete(value, assessment) or _child_reference_error(method, ref, value):
                        continue
                    else:
                        validate_patient(value, source)
                        returned = value.get("reference") if isinstance(value, dict) else None
                        if not isinstance(returned, dict):
                            continue
                        try:
                            if to_jsonable(model(cls, returned)) != to_jsonable(ref):
                                continue
                            check_identity(value)
                        except (SDKError, TypeError, ValueError, KeyError):
                            continue
                    return value, saved["saved_at"], assessment
            return None
        def fetch():
            nonlocal repair
            with report_attachment_downloads() if fast_attachment else nullcontext(), self._sdk(dedicated) as sdk:
                if readiness:
                    readiness.ensure(sdk, "prq")
                value = (sdk.records.download_surgery_record(ref) if surgery else
                         getattr(sdk.orders, method)(ref))
            returned = getattr(value, "reference", None)
            if (returned is not None or dedicated is not None and not binary) and to_jsonable(returned) != to_jsonable(ref):
                raise ValueError("報告回傳完整參照不符。")
            if (dedicated is not None or surgery) and binary:
                from vghks_sdk.parsing.assets import parse_binary_asset

                if not isinstance(value, BinaryAsset) or value.media_type != mime:
                    raise ValueError("ORDER_ASSET_FORMAT_INVALID")
                value = parse_binary_asset(value.content, media_type=mime)
            if binary and isinstance(value, BinaryAsset):
                target = store.assets / value.sha256
                repair = target.exists() and not _intact(target, value.sha256, value.size)
            assessment = clean(assess_data(value))
            if not binary:
                value = clean(value)
                validate_patient(value, source)
                check_identity(value)
                error = _child_reference_error(method, ref, value)
                if error and dedicated is None:
                    raise ParseError("報告或影像參照與來源不符。", code=error)
                # IVI checks links individually and can retain valid siblings.
                # Keep a mixed response out of the shared cache.
                if (dedicated is not None or verify_asset) and (error or not complete(value, assessment)):
                    assessment["complete"] = False
            return Acquisition(value, "network", timestamp(), assessment)
        def save(value, saved, assessment):
            with self.app.store.library.batch():
                if binary:
                    value = store.save_asset(mrn, key, value, self.app.username, repair=repair)
                else:
                    store.save_step(mrn, key, "report", value, self.app.username, assessment=assessment)
                store.save_step(mrn, "history-asset:" + key, "asset" if binary else "report", value,
                                self.app.username, assessment=assessment)
            return value, saved
        def read(refresh):
            return self.acquire(("branch", method, digest(reference), proof.fingerprint), mrn, "orders",
                                load=load, fetch=fetch, save=save, force=refresh, dedicated=dedicated,
                                pacing="report_attachment" if fast_attachment else "normal")
        if method == "download_pdf" and not force:
            from .scanned_records import reuse_pdf

            with self.coalesce(mrn, ("pdf", digest(clean(ref))), ("orders", "scans"),
                               dedicated.cancel if dedicated else getattr(self.gateway.local, "cancel", None),
                               background=dedicated is not None):
                reuse_pdf(self, mrn, ref, dedicated=dedicated)
                result = read(False)
        else:
            result = read(force)
        if (dedicated is not None or verify_asset) and binary and result.source == "cache":
            # Hash outside the shared registry lock, then recheck cancellation.
            descriptor = result.value
            sha = descriptor["digest"]
            valid = (not surgery or descriptor.get("mime") == mime) and _intact(
                store.assets / sha, sha, descriptor.get("size"))
            if dedicated is not None:
                dedicated.check("orders")
            if not valid:
                return read(True)
        return result
