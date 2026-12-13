"""One hospital network budget for the application, independent of patient caches."""
from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from time import monotonic, perf_counter

from . import performance_history
from .jobs import BusyError
from .performance import Performance
from .scanner import Cancelled
from .tool_policy import IDLE_JOBS, TOOLS


class AcquisitionDeferred(Exception):
    """An unsent shared background read yielded to a foreground acquisition."""


class ToolFocus:
    """Short-lived account-local UI intent. No patient information or durable state."""

    def __init__(self):
        self.lock = threading.Lock()
        self.sequence = OrderedDict()
        self.client, self.tool, self.until = "", "", 0

    def update(self, values):
        tool, client, seq = (values.get(k) for k in ("tool", "client", "sequence"))
        if (not isinstance(tool, str) or tool and tool not in TOOLS or not isinstance(client, str)
                or not re.fullmatch("[a-zA-Z0-9_-]{8,64}", client) or type(seq) is not int or seq < 1):
            raise ValueError("無效的工具狀態。")
        with self.lock:
            if seq <= self.sequence.get(client, 0):
                return
            self.sequence[client] = seq
            self.sequence.move_to_end(client)
            if len(self.sequence) > 64:
                self.sequence.popitem(last=False)
            if tool or self.client == client:
                self.client, self.tool, self.until = client, tool, monotonic() + 45

    def kinds(self):
        with self.lock:
            return frozenset(TOOLS[self.tool]) if self.tool and monotonic() < self.until else frozenset()

    def matches(self, kind):
        return kind in self.kinds()


@dataclass(eq=False)
class _Ticket:
    owner: object
    foreground: object
    background: bool
    kind: str
    focused: Callable[[], bool] | None = None
    reserve_gaps: bool = False
    bypassed: int = 0

    def priority(self):
        urgent = self.foreground() if callable(self.foreground) else self.foreground
        if urgent:
            return 0
        # A shared read follows its live subscribers, even when the producer
        # has left. Ordinary jobs continue to follow their own tool.
        if self.focused is not None:
            if self.focused():
                return 1
        elif self.kind and self.owner is not None and self.owner.is_focused(self.kind):
            return 1
        if self.kind in IDLE_JOBS:
            return 3
        return 1 if self.bypassed >= 5 or not self.background else 2


class NetworkGate:
    """Admit atomic gateway operations or one independent background HTTP send.

    The SDK retains its per-attempt jitter, timeouts, retries and backoff. The
    shared clock also separates ordinary sends from *different* sessions. A
    report image can skip that clock but never concurrency or patient checks.
    """

    def __init__(self, maximum=3):
        self.condition = threading.Condition()
        self._running = set()
        self._queue = []
        self._interactive = 0
        self._intent_lock = threading.Lock()
        self._last_send = None
        self.set_limit(maximum)

    @property
    def active(self):
        with self.condition:
            return len(self._running)

    def set_limit(self, value):
        if type(value) is not int or not 1 <= value <= 4:
            raise ValueError("同時連線帳號數需為 1–4。")
        with self.condition:
            self.maximum = value
            self.condition.notify_all()

    @contextmanager
    def foreground(self):
        # Also cover the gaps between the SDK steps of a user-initiated query.
        # Independent sessions wait across gaps. Main-account workflows may
        # need to finish a shared read while a foreground caller is in local
        # processing. They yield to actual waiting/running interactive calls.
        # A consumer must be able to join/promote a shared acquisition even
        # when the gate is still deciding which waiting request goes first.
        with self._intent_lock:
            self._interactive += 1
        try:
            yield
        finally:
            with self._intent_lock:
                self._interactive -= 1
            with self.condition:
                self.condition.notify_all()

    def _eligible(self, ticket):
        if len(self._running) >= self.maximum:
            return False
        if ticket.background and ticket.priority() != 0:
            with self._intent_lock:
                if (ticket.reserve_gaps and self._interactive) or any(t.priority() == 0 for t in self._running):
                    return False
        return ticket.owner is None or all(t.owner is not ticket.owner for t in self._running)

    def _turn(self, ticket):
        if not self._eligible(ticket):
            return False
        # Preserve FIFO for peers. A busy account must not block unrelated
        # accounts. A queued shared read may gain a foreground subscriber.
        return min((t for t in self._queue if self._eligible(t)), key=_Ticket.priority, default=None) is ticket

    def _remaining(self, interval):
        if self._last_send is None or not interval:
            return 0
        return max(0, self._last_send + interval - monotonic())

    @contextmanager
    def slot(self, *, deadline=None, cancel=None, defer=None, owner=None, foreground=False,
             background=False, yielding=None, interval=None, kind="", focused=None, reserve_gaps=False):
        meter = getattr(owner, "performance", None)
        started = monotonic() if isinstance(meter, Performance) else None
        ticket = _Ticket(owner, foreground, background, kind, focused, reserve_gaps)
        if deadline is None and not background:
            deadline = monotonic() + 30
        with self.condition:
            self._queue.append(ticket)
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    if defer and defer():
                        if started is not None:
                            meter.count("deferred", tool=performance_history.owner(kind))
                        raise AcquisitionDeferred()
                    remaining = deadline - monotonic() if deadline is not None else None
                    if remaining is not None and remaining <= 0:
                        if started is not None:
                            meter.count("queue_timeout", tool=performance_history.owner(kind))
                        raise BusyError("等待院內連線名額逾時，請稍後重試；目前查詢仍在執行。")
                    turn = self._turn(ticket)
                    delay = self._remaining(interval)
                    if turn and not delay:
                        if interval is not None:
                            self._last_send = monotonic()
                        # Give older jobs a turn after five focused operations.
                        # Interactive requests always retain their priority.
                        priority = ticket.priority()
                        if priority == 1:
                            for prior in self._queue:
                                if prior is ticket:
                                    break
                                if prior.background:
                                    prior.bypassed += 1
                        self._running.add(ticket)
                        break
                    if yielding is not None:
                        if turn:
                            yielding.clear()
                        else:
                            yielding.set()
                    wait = min(.1, delay) if turn else .1
                    self.condition.wait(min(remaining, wait) if remaining is not None else wait)
            finally:
                self._queue.remove(ticket)
                if yielding is not None:
                    yielding.clear()
                self.condition.notify_all()
        try:
            if started is not None:
                meter.observe("background_wait" if background else "interactive_wait", monotonic() - started,
                              tool=performance_history.owner(kind), detail=performance_history.PRIORITIES[priority])
            yield
        finally:
            with self.condition:
                self._running.remove(ticket)
                self.condition.notify_all()

    def _space_send(self, interval):
        # The foreground SDK already holds its account slot throughout a
        # stateful operation. Never try to acquire another slot on a redirect.
        with self.condition:
            while delay := self._remaining(interval):
                self.condition.wait(delay)
            self._last_send = monotonic()

    def bind(self, transport, owner, *, background=False, cancel=None, yielding=None, on_send=None, kind=""):
        """Schedule every prepared request, including login, redirects and retries.

        The transport serializes its session. requests follows redirects by
        recursively calling send after consuming the previous response. Release
        the old lease there so a foreground request can run between the two.
        """
        send = transport.session.send
        lease = ExitStack()

        def scheduled(request, **kwargs):
            lease.close()
            interval = None if transport.is_report_attachment(request.method, request.url) else transport.policy.min_delay_seconds
            with lease:
                if background:
                    lease.enter_context(self.slot(owner=owner, background=True, cancel=cancel, kind=kind,
                                                  yielding=yielding, interval=interval, reserve_gaps=True))
                elif interval is not None:
                    self._space_send(interval)
                if on_send:
                    on_send()
                meter = getattr(owner, "performance", None)
                if not isinstance(meter, Performance):
                    return send(request, **kwargs)
                task = getattr(getattr(owner, "local", None), "task", None) or {}
                tool = performance_history.owner(kind or task.get("task_kind", ""))
                detail = "attachment" if interval is None else "normal"
                meter.count("http", tool=tool, detail=detail)
                if interval is None:
                    meter.count("attachment_http", tool=tool, detail=detail)
                start = perf_counter()
                outcome = "http_exception"
                try:
                    response = send(request, **kwargs)
                    # A redirect calls scheduled() recursively. Classify each original hop once.
                    history = getattr(response, "history", None)
                    first = history[0] if isinstance(history, (list, tuple)) and history else response
                    code = getattr(first, "status_code", None)
                    if type(code) is int and 200 <= code < 600:
                        outcome = "http_429" if code == 429 else f"http_{code // 100}xx"
                    else:
                        outcome = "http_other"
                    return response
                finally:
                    meter.count(outcome, tool=tool, detail=detail)
                    meter.observe("request_elapsed", perf_counter() - start, tool=tool, detail=detail)

        transport.session.send = scheduled
