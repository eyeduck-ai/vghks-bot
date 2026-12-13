"""Synthetic hospital sessions. Exercise the real SDK down to an offline HTTP adapter."""
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import requests
from vghks_sdk import PortalCredentials

from vghks_bot.bot_gateway import AccountGateway, NetworkGate
from vghks_bot.encoding import report_attachment_downloads
from vghks_bot.request_scheduler import ToolFocus
from vghks_bot.retina_download.job import Job
from vghks_bot.retina_download.portal import connect
from vghks_bot.scanner import Cancelled, create_sdk, request_policy
from vghks_bot.settings import Settings


def reply(request, code=200, **headers):
    response = requests.Response()
    response.request, response.status_code, response.url = request, code, request.url
    response._content, response._content_consumed = b"synthetic", True
    response.headers.update(headers)
    return response


class ToolFocusTests(unittest.TestCase):
    def test_older_sequences_cannot_renew_or_restore_a_released_tool(self):
        focus = ToolFocus()
        client = "window_A"
        with patch("vghks_bot.request_scheduler.monotonic", return_value=100) as clock:
            focus.update({"client": client, "sequence": 1, "tool": "retina"})
            clock.return_value = 115
            focus.update({"client": client, "sequence": 2, "tool": "review"})
            clock.return_value = 159.99
            focus.update({"client": client, "sequence": 1, "tool": ""})
            focus.update({"client": client, "sequence": 2, "tool": "retina"})
            self.assertTrue(focus.matches("history"))
            self.assertFalse(focus.matches("retina"))
            clock.return_value = 160
            self.assertFalse(focus.kinds(), "duplicate heartbeat extended the 45-second lease")
            focus.update({"client": client, "sequence": 3, "tool": "retina"})
            self.assertTrue(focus.matches("retina"))
            focus.update({"client": client, "sequence": 5, "tool": ""})
            focus.update({"client": client, "sequence": 4, "tool": "retina"})
            self.assertFalse(focus.kinds())

    def test_updates_are_scoped_by_account_and_only_the_current_window_can_release(self):
        gate = NetworkGate()
        first, second = AccountGateway(None, gate), AccountGateway(None, gate)
        body = {"client": "window_A", "sequence": 7, "tool": "surgery"}
        self.assertEqual(first.set_focus(body), {"ok": True})
        second.set_focus({**body, "sequence": 1, "tool": "sheetSync"})
        self.assertTrue(first.is_focused("surgery_schedule"))
        self.assertFalse(first.is_focused("sheet_sync"))
        self.assertTrue(second.is_focused("sheet_sync"))
        first.set_focus({**body, "client": "window_B", "sequence": 1, "tool": "cataract"})
        first.set_focus({**body, "sequence": 8, "tool": ""})
        self.assertTrue(first.is_focused("analysis"))
        first.set_focus({**body, "client": "window_B", "sequence": 2, "tool": ""})
        self.assertFalse(first.focus.kinds())
        self.assertTrue(second.is_focused("sheet_sync"))

    def test_invalid_client_sequence_or_tool_does_not_consume_an_update(self):
        focus = ToolFocus()
        body = {"client": "window_A", "sequence": 1, "tool": "retina"}
        for invalid in ({"client": "short"}, {"client": "x" * 65}, {"client": "window/A"},
                        {"sequence": True}, {"sequence": 0}, {"sequence": "1"},
                        {"tool": "foreground"}, {"tool": ["review"]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                focus.update({**body, **invalid})
        focus.update(body)
        self.assertTrue(focus.matches("retina"))


class RequestSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.gate = NetworkGate(1)
        self.gateway = AccountGateway(None, self.gate)
        self.settings = Settings(username="SYN", password="synthetic", min_delay_seconds=0,
                                 max_delay_seconds=0, read_timeout_seconds=27)
        self.gateway.online, self.gateway.settings = True, self.settings
        self.job = Job(Path("."), ["SYN1"], gateway=self.gateway)
        self.pool = ThreadPoolExecutor(4)
        self.addCleanup(self.pool.shutdown)
        self.addCleanup(self.job.stopping.set)
        self.send = self.enterContext(patch.object(requests.adapters.HTTPAdapter, "send", side_effect=reply))

    def background(self):
        sdk = self.enterContext(connect(PortalCredentials("SYN", "synthetic"), self.job))
        self.base = sdk._runtime.settings.prq_base_url.rstrip("/")
        return sdk._runtime.transport

    def enqueue(self, pool, order, owner, kind, *, foreground=False):
        # The caller holds the only slot. Wait for each ticket to queue before
        # adding the next one so the assertions do not depend on thread timing.
        waiting = threading.Event()
        def run():
            with self.gate.slot(owner=owner, kind=kind, background=not foreground,
                                foreground=foreground, yielding=waiting):
                order.append((owner, kind))
        future = pool.submit(run)
        self.assertTrue(waiting.wait(2))
        return future

    def test_waiting_requests_follow_the_new_active_tool_after_live_queries(self):
        other, here, order = AccountGateway(None, self.gate), self.gateway, []
        here.set_focus({"client": "window_A", "sequence": 1, "tool": "review"})
        with self.gate.slot():
            pending = [
                self.enqueue(self.pool, order, other, "analysis"),
                self.enqueue(self.pool, order, here, "history"),
                self.enqueue(self.pool, order, here, "analysis"),
                self.enqueue(self.pool, order, other, "resolve", foreground=True),
            ]
            here.set_focus({"client": "window_A", "sequence": 2, "tool": "cataract"})
        for future in pending:
            future.result(3)
        self.assertEqual(order, [(other, "resolve"), (here, "analysis"),
                                 (other, "analysis"), (here, "history")])

    def test_idle_approval_supplement_waits_for_every_clinical_queue(self):
        order = []
        with self.gate.slot():
            jobs = [self.enqueue(self.pool, order, self.gateway, kind)
                    for kind in ("retina_review_idle", "analysis", "retina")]
            jobs.append(self.enqueue(self.pool, order, self.gateway, "history", foreground=True))
        for job in jobs:
            job.result(2)
        self.assertEqual([kind for _, kind in order], ["history", "analysis", "retina", "retina_review_idle"])

    def test_old_background_work_runs_after_five_focused_requests(self):
        here, order = self.gateway, []
        here.set_focus({"client": "window_A", "sequence": 1, "tool": "review"})
        with ThreadPoolExecutor(7) as pool:
            with self.gate.slot():
                pending = [self.enqueue(pool, order, here, "retina")]
                pending.extend(self.enqueue(pool, order, here, "history") for _ in range(6))
            for future in pending:
                future.result(3)
        self.assertEqual([kind for _, kind in order], ["history"] * 5 + ["retina", "history"])

    def test_background_deferral_does_not_consume_live_query_timeout(self):
        self.gateway.wait_timeout = .02
        ready = threading.Event()

        def read():
            with self.gateway.task_context("synthetic", "review", threading.Event()):
                ready.set()
                with self.gateway.serial():
                    return "resumed"

        with self.gate.slot(foreground=True):
            pending = self.pool.submit(read)
            self.assertTrue(ready.wait(2))
            with self.assertRaises(TimeoutError):
                pending.result(.08)
        self.assertEqual(pending.result(2), "resumed")

    def test_user_can_overtake_unsent_work_even_on_the_same_account(self):
        order = []
        def run(name):
            with self.gateway.task_context(name, name), self.gateway.serial():
                order.append(name)
        def foreground():
            with self.gateway.foreground():
                run("interactive")
        with self.gate.slot():
            normal = self.pool.submit(run, "batch")
            with self.gate.condition:
                self.assertTrue(self.gate.condition.wait_for(lambda: len(self.gate._queue) == 1, 2))
            user = self.pool.submit(foreground)
            with self.gateway.condition:
                self.assertTrue(self.gateway.condition.wait_for(lambda: self.gateway.foreground_waiters, 2))
        user.result(3)
        normal.result(3)
        self.assertEqual(order, ["interactive", "batch"])
        self.assertEqual(self.gate.active, 0)

    def test_ivi_stops_between_requests_then_resumes_even_across_accounts(self):
        self.gate.set_limit(3)
        transport = self.background()
        other = AccountGateway(None, self.gate)
        transport.request("GET", self.base + "/one")
        with other.foreground():
            pending = self.pool.submit(transport.request, "GET", self.base + "/two")
            self.assertTrue(self.job.yielding.wait(2))
            with other.serial():
                self.assertEqual(self.gate.active, 1)
                self.assertEqual(self.job.state["requests"], 1)
            self.assertFalse(pending.done())
        self.assertEqual(pending.result(2).status_code, 200)
        self.assertFalse(self.job.yielding.is_set())
        self.assertEqual(self.job.state["requests"], 2)
        self.assertEqual(self.gate.active, 0)

    def test_background_cancellation_frees_the_queue_without_sending(self):
        transport = self.background()
        self.gate.set_limit(3)
        with self.gateway.task_context("other", "batch"), self.gateway.serial():
            future = self.pool.submit(transport.request, "GET", self.base + "/cancel")
            self.assertTrue(self.job.yielding.wait(2))
            self.job.action("exit", {})
            with self.assertRaises(Cancelled):
                future.result(2)
            self.assertFalse(self.job.yielding.is_set())
            self.assertFalse(self.gate._queue)
        self.send.assert_not_called()
        self.assertEqual(self.gate.active, 0)

    def test_priority_can_change_during_a_redirect_with_only_one_slot(self):
        transport = self.background()
        sent, resume = threading.Event(), threading.Event()
        def redirect(request, **kwargs):
            self.assertEqual(self.gate.active, 1)
            if request.url.endswith("/first"):
                sent.set()
                self.assertTrue(resume.wait(3))
                return reply(request, 302, Location=self.base + "/next")
            return reply(request)
        self.send.side_effect = redirect
        task = self.pool.submit(transport.request, "GET", self.base + "/first")
        self.assertTrue(sent.wait(2))
        with self.gateway.foreground():
            resume.set()
            self.assertTrue(self.job.yielding.wait(2))
            with self.gateway.serial():
                self.assertEqual(self.send.call_count, 1)
        self.assertEqual(task.result(2).status_code, 200)
        self.assertEqual(self.job.state["requests"], 2)
        self.assertEqual(self.gate.active, 0)

    def test_two_connections_share_the_clock_and_ivi_uses_the_main_policy(self):
        self.gateway.settings = settings = self.settings.update({"min_delay_seconds": .1, "max_delay_seconds": .2})
        transport = self.background()
        self.assertEqual(transport.policy, request_policy(settings))
        self.assertEqual(transport.policy.read_timeout_seconds, 27)
        # Skip individual SDK jitter here to isolate the cross-session minimum.
        transport.sleeper = lambda seconds: None
        primary = self.enterContext(create_sdk(settings))._runtime.transport
        primary.sleeper = lambda seconds: None
        self.gate.bind(primary, self.gateway)
        clock, delays = [100.0], []
        def advance(seconds):
            clock[0] += seconds
            delays.append(seconds)
        with patch("vghks_bot.request_scheduler.monotonic", side_effect=lambda: clock[0]), \
                patch.object(self.gate.condition, "wait", side_effect=advance):
            with self.gateway.serial():
                primary.request("GET", self.base + "/primary")
            transport.request("GET", self.base + "/independent")
            with report_attachment_downloads():
                transport.request("GET", self.base + "/Page/JSP/showPACSPic.jsp")
                transport.request("GET", self.base + "/Page/JSP/showPACSPic.jsp")
            self.assertAlmostEqual(sum(delays), .1)
            with self.gateway.serial():
                primary.request("GET", self.base + "/again")
            self.assertAlmostEqual(sum(delays), .2)
        self.assertEqual(self.send.call_count, 5)

    def test_no_slot_held_while_retry_after_is_observed_even_for_images(self):
        transport = self.background()
        waits = []
        def sleep(seconds):
            self.assertEqual(self.gate.active, 0)
            waits.append(seconds)
        transport.attachment_transport.sleeper = sleep
        def busy(request, **kwargs):
            self.assertEqual(self.gate.active, 1)
            return reply(request, 429, **{"Retry-After": "2"}) if self.send.call_count == 1 else reply(request)
        self.send.side_effect = busy
        with report_attachment_downloads():
            transport.request("GET", self.base + "/Page/JSP/showPACSPic.jsp")
        self.assertEqual(waits, [2])
        self.assertEqual(self.job.state["requests"], 2)
        self.assertEqual(self.gate.active, 0)
