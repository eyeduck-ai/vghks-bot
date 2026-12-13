"""Isolated PRQ session with explicit access review and application scheduling."""
from __future__ import annotations

import random

from bs4 import BeautifulSoup, Comment, Tag
from vghks_sdk import RequestPolicy, SDKSettings, VghksSDK
from vghks_sdk.adapters.prq import PrqAdapter
from vghks_sdk.core.connections import TLSConnectionManager
from vghks_sdk.core.errors import AccessReviewRequiredError
from vghks_sdk.core.tls import create_requests_session
from vghks_sdk.services.records import RecordsService

from ..encoding import ClinicalTransport
from ..scanner import request_policy
from ..sdk_orders import CompatibleOrderAdapter, CompatibleOrdersService


class SkipPatient(Exception):
    """The operator declined the hospital's access review."""


def _caption(form, item):
    label = item.find_parent("label")
    if not label and item.get("id"):
        label = form.find("label", attrs={"for": item["id"]})
    if label:
        return label.get_text(" ", strip=True)
    # PRQ forms also use bare text or an inline element after the checkbox.
    parts = []
    for node in item.next_siblings:
        if isinstance(node, Comment):
            continue
        if isinstance(node, Tag):
            if node.name not in {"span", "font", "b", "strong", "em", "small"} or node.find("input"):
                break
            parts.append(node.get_text(" ", strip=True))
        else:
            parts.append(str(node).strip())
    return " ".join(filter(None, parts))


class Transport(ClinicalTransport):
    labels = None

    def text(self, response):
        text = super().text(response)
        self.labels = {}
        if 'valueA(cause)' in text:
            form = BeautifulSoup(text, 'html.parser').find("form", id="addForm")
            if form:
                for item in form.select('input[name="valueA(cause)"]'):
                    if item.get("type", "").lower() == "checkbox":
                        self.labels[item.get("value")] = _caption(form, item)[:240]
        return text


class ExplicitReview:
    """Never use the SDK's default clinical-care declaration for a research export."""

    def __init__(self, runtime, prompt, transport):
        super().__init__(runtime)
        self.prompt, self.transport = prompt, transport

    def _submit_access_review_raw(self, review, reason=None):
        mrn = next(v for k, v, _ in review.inputs if k == "value(smr_hhisnum)")
        options = [{"code": code, "label": (self.transport.labels or {}).get(code, "")}
                   for code in sorted(review.offered_reasons)]
        choice = self.prompt(mrn, options)
        if not choice:
            raise SkipPatient()
        if choice not in review.offered_reasons:
            raise AccessReviewRequiredError("Invalid review choice")
        return super()._submit_access_review_raw(review, choice)


class RecordsAdapter(ExplicitReview, PrqAdapter):
    pass


class OrdersAdapter(ExplicitReview, CompatibleOrderAdapter):
    pass


def _independent_download(session, controller, policy):
    """The separate batch downloader has no gateway and keeps its slower pace."""
    send = session.send
    depth = 0

    def counted_send(request, **kwargs):
        # SDK throttles every attempt. Requests handles chained redirects internally.
        nonlocal depth
        if depth:
            controller.sleep(random.uniform(policy.min_delay_seconds, policy.max_delay_seconds))
        controller.checkpoint()
        controller.increment("requests")
        depth += 1
        try:
            return send(request, **kwargs)
        finally:
            depth -= 1

    session.send = counted_send


def connect(login, controller):
    gateway = controller.gateway
    if gateway is None:
        policy = RequestPolicy(min_delay_seconds=2, max_delay_seconds=4, max_attempts=2,
                               backoff_base_seconds=6, read_timeout_seconds=75)
    else:
        controller.checkpoint()
        gateway.require_online()
        policy = request_policy(gateway.settings)
    settings = SDKSettings(request_policy=policy, allow_unverified_tls=False)
    session, _ = create_requests_session(ca_bundle=settings.ca_bundle)
    connections = TLSConnectionManager(settings)
    connections.apply_all(session)
    transport = Transport(policy=policy, verify=settings.requests_verify, session=session,
                          connections=connections, sleeper=controller.sleep,
                          attachment_base_url=settings.prq_base_url if gateway is not None else "",
                          webmaas_base_url=settings.webmaas_base_url)
    if gateway is None:
        _independent_download(session, controller, policy)
    else:
        def sent():
            controller.checkpoint()
            controller.increment("requests")
        kind = "clinical_repair" if getattr(controller, "repair", False) else "retina"
        gateway.gate.bind(transport, gateway, background=True, kind=kind, cancel=controller.stopping,
                          yielding=controller.yielding, on_send=sent)
    sdk = VghksSDK(settings=settings, credentials=login, transport=transport)
    sdk.records = RecordsService(RecordsAdapter(sdk._runtime, controller.access, transport))
    sdk.orders = CompatibleOrdersService(OrdersAdapter(sdk._runtime, controller.access, transport))
    return sdk
