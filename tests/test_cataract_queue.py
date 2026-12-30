"""Deterministic scheduling against isolated synthetic hospital sessions."""
import http.client
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from async_helpers import drain_workspace, wait_until, wait_workspace_task
from vghks_sdk import RequestError
from vghks_sdk.models import (
    BinaryAsset,
    ClinicalOrder,
    OrderReport,
    OrderReportRef,
    PdfAttachmentRef,
)

from vghks_bot.bot import BotApplication
from vghks_bot.bot_server import BotServer
from vghks_bot.ophthalmic_orders import SCOPE_KEY
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import TAIPEI, Settings
from vghks_bot.tool_policy import ORDER_SCOPE


class QueueSDK(BotSyntheticSDK):
    entered = threading.Event()
    release = threading.Event()
    block = ""
    fail_numeric = ""
    fail_connection = ""

    def history(self, mrn, filters):
        value = super().history(mrn, filters)
        if mrn == type(self).block:
            type(self).block = ""
            type(self).entered.set()
            if not type(self).release.wait(8):
                raise AssertionError("synthetic blocking read timed out")
        if mrn == type(self).fail_numeric:
            raise ValueError("synthetic numerical report failure")
        if mrn == type(self).fail_connection:
            raise RequestError("synthetic offline response", code="NETWORK_TIMEOUT")
        return value


class CataractQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        QueueSDK.calls = []
        QueueSDK.block = QueueSDK.fail_numeric = QueueSDK.fail_connection = ""
        QueueSDK.on_soap = None
        QueueSDK.fail_case = ""
        QueueSDK.entered.clear()
        QueueSDK.release.clear()
        self.app = BotApplication(Settings(), Path(self.temp.name), QueueSDK)
        self.key = self.app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = self.app.workspace(self.key)
        self.cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                     "name": "queue", "mrns": "TEST001 TEST002"})
        self.queue = self.work.analysis.cataract_queue
        self.now = 100.0
        self.queue.clock = lambda: self.now
        self.queue.delay = Mock(return_value=12)

    def tearDown(self):
        QueueSDK.release.set()
        self.app.close()
        self.temp.cleanup()

    def action(self, action="start", mrn="TEST001"):
        return self.queue.handle({"cohort_id": self.cohort["id"], "action": action, "mrn": mrn})

    def stage(self, source, *mrns):
        result = self.work.review.handoff({"source_module": "surgery", "source_cohort_id": source["id"],
                                          "module": "cataract", "mrns": list(mrns)})
        return result["cohort"]["id"]

    def wait(self, predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.01)
        self.fail("synthetic queue timeout: " + str(self.queue.snapshot()))

    def advance(self):
        self.now += 20
        self.queue.notify()

    def numeric_calls(self, mrn):
        return [row for row in QueueSDK.calls if row[1:3] == ("numeric-history", mrn)]

    def setup_report_queue(self):
        self.queue.delay.return_value = 0
        clock = self.enterContext(patch("vghks_bot.settings.datetime", wraps=datetime)).now
        clock.return_value = datetime.now(TAIPEI).replace(hour=8, minute=0)
        day = clock.return_value.date().isoformat()

        def history(mrn, filters, *, verified_cases):
            QueueSDK.calls.append(("TEST", "orders-history", mrn, filters.category))
            return [ClinicalOrder(mrn, "ER", "E", "DBR, free charge", day, day,
                                  report_ref=OrderReportRef(mrn, "ER", "E", "1"))]

        def report(ref):
            QueueSDK.calls.append(("TEST", "report", ref.mrn))
            pdf = PdfAttachmentRef(ref.mrn, f"//HFS01_1A0/EMRU/{ref.mrn}/ER.pdf")
            return OrderReport(ref, {"結果": "合成資料"}, pdf_refs=(pdf,))

        def download(ref):
            QueueSDK.calls.append(("TEST", "pdf", ref.mrn))
            return BinaryAsset(b"%PDF-1.4\n" + ref.mrn.encode() + b"\n%%EOF\n", "application/pdf")

        orders = self.work.gateway.connection.orders
        orders.get_order_history, orders.get_order_report, orders.download_pdf = history, report, download
        return clock

    def run_queue(self):
        self.action()
        wait_until(lambda: self.queue.snapshot()["state"] == "completed", label="cataract intake")
        drain_workspace(self.work)
        return self.queue.status({"cohort_id": self.cohort["id"]})["members"]

    def test_same_day_reopen_and_append_reuse_complete_patients_including_reports(self):
        clock = self.setup_report_queue()
        review = self.work.review

        def add(mrns, new, source=None):
            task = review.start({"kind": "resolve", "identifiers": new})
            wait_workspace_task(self.work, task["task_id"])
            group = review.save_set({"mrns": mrns, "source_set_id": source})
            self.cohort = review.cohort({"set_id": group["id"]})
            return group["id"]

        base = add("TEST001 TEST002", "TEST001 TEST002")
        members = self.run_queue()
        self.assertEqual([m["orders_complete"] for m in members], [1, 1])
        self.assertEqual([c[2] for c in QueueSDK.calls if c[1] == "pdf"], ["TEST001", "TEST002"])
        QueueSDK.calls.clear()
        clock.return_value += timedelta(hours=5)
        self.assertTrue(all(m["ready"] for m in self.run_queue()))
        self.assertFalse(QueueSDK.calls)
        add("TEST001 TEST002 TEST003", "TEST003", base)
        members = self.run_queue()
        self.assertEqual([m["orders_complete"] for m in members], [1, 1, 1])
        self.assertEqual({c[2] for c in QueueSDK.calls if len(c) > 2}, {"TEST003"})
        self.assertEqual([c[1] for c in QueueSDK.calls if c[1] in {"orders-history", "report", "pdf"}],
                         ["orders-history", "report", "pdf"])
        self.assertEqual(len(self.work.analysis.store.run_summaries(self.cohort["id"])), 1)

    def test_manual_update_and_next_day_recheck_history_without_repeating_unchanged_pdfs(self):
        clock = self.setup_report_queue()
        # Keep visit selectors unchanged across midnight. Only the date invalidates the full index.
        self.work.gateway.connection.records.get_visit_cases = Mock(return_value=[])
        self.assertTrue(all(m["ready"] for m in self.run_queue()))
        QueueSDK.calls.clear()
        clock.return_value += timedelta(seconds=1)
        self.work.analysis.start({"cohort_id": self.cohort["id"], "modules": ["cataract"],
                                  "mrn": "TEST001", "refresh": True})
        drain_workspace(self.work)
        self.assertEqual([c[2] for c in QueueSDK.calls if c[1] == "orders-history"], ["TEST001"])
        self.assertFalse(any(c[1] == "pdf" for c in QueueSDK.calls))
        QueueSDK.calls.clear()
        clock.return_value += timedelta(days=1)
        self.assertTrue(all(m["ready"] for m in self.run_queue()))
        self.assertEqual([c[2] for c in QueueSDK.calls if c[1] == "orders-history"], ["TEST001", "TEST002"])
        self.assertFalse(any(c[1] in {"report", "pdf"} for c in QueueSDK.calls))

    def test_same_day_legacy_eye_scope_does_not_suppress_patient_history(self):
        self.setup_report_queue()
        self.run_queue()
        store = self.work.analysis.store
        scope = store.step("TEST001", SCOPE_KEY)
        store.save_step("TEST001", SCOPE_KEY, scope["kind"],
                        {**scope["payload"], "scope": "ophthalmology"}, self.work.username)
        first, second = self.queue.status({"cohort_id": self.cohort["id"]})["members"]
        self.assertFalse(first["ready"] or first["attempted"])
        self.assertTrue(second["ready"])
        QueueSDK.calls.clear()
        self.assertTrue(all(m["ready"] for m in self.run_queue()))
        self.assertEqual(store.step("TEST001", SCOPE_KEY)["payload"]["scope"], ORDER_SCOPE)
        self.assertFalse(any(c[1] in {"report", "pdf"} for c in QueueSDK.calls))

    def test_appending_to_waiting_handoff_keeps_priority_and_queues_each_patient_once(self):
        source = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                "name": "source", "mrns": "TEST001 TEST002 TEST003"})
        target = self.stage(source, "TEST001", "TEST002")
        request = {"cohort_id": target, "action": "start", "background": True}
        self.queue.handle(request)
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.assertEqual(self.stage(source, "TEST001", "TEST003"), target)
        for _ in range(2):
            state = self.queue.handle(request)
            self.assertEqual(state["state"], "waiting")
            self.assertEqual(state["pending"], ["TEST002", "TEST003"])
        self.queue.handle({"cohort_id": target, "action": "prioritize", "mrn": "TEST003"})
        self.wait(lambda: self.queue.snapshot()["pending"] == ["TEST002"])
        self.advance()
        self.wait(lambda: self.queue.snapshot()["state"] == "completed")
        self.assertEqual([row[2] for row in QueueSDK.calls if row[1] == "numeric-history"],
                         ["TEST001", "TEST003", "TEST002"])

    def test_handoff_waits_for_current_list_then_rechecks_members_and_respects_delay(self):
        source = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                "name": "source", "mrns": "TEST003 TEST004 TEST005"})
        self.action()
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        target = self.stage(source, "TEST003", "TEST004")
        request = {"cohort_id": target, "action": "start", "background": True}
        self.assertEqual(self.queue.handle(request)["state"], "queued")
        self.assertEqual(target, self.stage(source, "TEST005"))
        self.queue.handle(request)
        self.work.review.remove_handoff({"module": "cataract", "mrns": ["TEST004"]})
        self.assertEqual(self.queue.snapshot()["pending"], ["TEST002"])
        self.advance()
        self.wait(lambda: self.queue.snapshot()["pending"] == ["TEST003", "TEST005"])
        self.assertEqual(self.queue.snapshot()["state"], "waiting")
        self.assertFalse(self.numeric_calls("TEST003"))
        self.assertEqual(self.queue.snapshot(self.cohort["id"])["state"], "completed")
        self.advance()
        self.wait(lambda: self.queue.snapshot()["pending"] == ["TEST005"])
        self.advance()
        self.wait(lambda: self.queue.snapshot()["state"] == "completed")
        self.assertEqual([row[2] for row in QueueSDK.calls if row[1] == "numeric-history"],
                         ["TEST001", "TEST002", "TEST003", "TEST005"])

    def test_handoff_append_during_pause_waits_for_resume(self):
        target = self.stage(self.cohort, "TEST001")
        self.queue.handle({"cohort_id": target, "action": "pause"})
        self.assertEqual(target, self.stage(self.cohort, "TEST002"))
        self.assertEqual(self.queue.snapshot()["pending"], ["TEST001"])
        self.queue.delay.return_value = 0
        self.queue.handle({"cohort_id": target, "action": "resume"})
        self.wait(lambda: self.queue.snapshot()["state"] == "completed")
        self.assertEqual([row[2] for row in QueueSDK.calls if row[1] == "numeric-history"], ["TEST001", "TEST002"])
        with self.assertRaises(ValueError):
            self.queue.handle({"cohort_id": self.cohort["id"], "action": "start", "background": True})
        with self.assertRaises(ValueError):
            self.queue.handle({"cohort_id": target, "action": "start", "mrn": "TEST001", "background": True})

    def test_background_wait_releases_worker_then_priority_bypasses_wait(self):
        self.action()
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.assertEqual(self.queue.snapshot()["pending"], ["TEST002"])
        self.queue.delay.assert_called_with(10, 20)
        self.assertTrue(self.work.idle.wait(2))
        self.assertFalse(self.numeric_calls("TEST002"))
        self.action("prioritize", "TEST002")
        self.wait(lambda: self.queue.snapshot()["state"] == "completed")
        self.assertEqual(len(self.numeric_calls("TEST001")), 1)
        self.assertEqual(len(self.numeric_calls("TEST002")), 1)
        calls = list(QueueSDK.calls)
        self.action()
        self.action("prioritize", "TEST001")
        self.assertEqual(QueueSDK.calls, calls)

    def test_inflight_read_saved_before_preemption_and_resume_does_not_refetch(self):
        QueueSDK.block = "TEST001"
        self.action()
        self.assertTrue(QueueSDK.entered.wait(4))
        self.action("prioritize", "TEST002")
        QueueSDK.release.set()
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.assertEqual(self.queue.snapshot()["pending"], ["TEST001"])
        self.assertIsNotNone(self.work.analysis.store.step("TEST001", "numeric-history"))
        self.assertEqual([row[2] for row in QueueSDK.calls if row[1] == "numeric-history"], ["TEST001", "TEST002"])
        self.advance()
        self.wait(lambda: self.queue.snapshot()["state"] == "completed")
        self.assertEqual(len(self.numeric_calls("TEST001")), 1)
        runs = self.work.analysis.overview({})["runs"]
        self.assertTrue(all(run["status"] == "completed" and not run["issues"] for run in runs))

    def test_pause_finishes_read_resume_and_cleared_cache_never_auto_refilled(self):
        QueueSDK.block = "TEST001"
        self.action()
        self.assertTrue(QueueSDK.entered.wait(4))
        self.action("pause")
        QueueSDK.release.set()
        self.wait(lambda: self.queue.snapshot()["state"] == "paused" and not self.queue.snapshot()["active_mrn"])
        self.assertTrue(self.work.idle.wait(2))
        request = {"mrns": ["TEST001"], "categories": ["numeric"]}
        preview = self.work.library_data.preview(request)
        self.work.library_data.delete({**request, "fingerprint": preview["fingerprint"]})
        self.action("resume")
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.assertEqual(self.queue.snapshot()["pending"], ["TEST002"])
        self.assertEqual(len(self.numeric_calls("TEST001")), 1)
        self.assertIsNone(self.work.analysis.store.step("TEST001", "numeric-history"))
        self.advance()
        self.wait(lambda: self.queue.snapshot()["state"] == "completed")

    def test_failed_patient_not_retried_implicitly_other_patients_continue(self):
        QueueSDK.fail_numeric = "TEST001"
        self.action()
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.advance()
        self.wait(lambda: self.queue.snapshot()["state"] == "completed")
        self.action()
        self.action("prioritize", "TEST001")
        self.assertEqual(len(self.numeric_calls("TEST001")), 1)
        self.assertEqual(len(self.numeric_calls("TEST002")), 1)
        self.assertTrue(any(run["status"] == "partial" for run in self.work.analysis.overview({})["runs"]))

    def test_safe_temporary_gap_goes_to_tail_once_without_restarting_completed_steps(self):
        records = self.work.gateway.connection.records
        original, requests = records.get_numeric_history, []

        def fetch(mrn, filters):
            requests.append(mrn)
            if len(requests) == 1:
                raise RequestError("synthetic", status_code=408, category="HTTP", retry_safe=True)
            return original(mrn, filters)

        with patch.object(records, "get_numeric_history", side_effect=fetch):
            self.action()
            self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
            self.assertEqual(self.queue.snapshot()["pending"], ["TEST002", "TEST001"])
            self.advance()
            self.wait(lambda: self.queue.snapshot()["state"] == "waiting" and len(requests) == 2)
            self.assertEqual(self.queue.snapshot()["pending"], ["TEST001"])
            self.advance()
            self.wait(lambda: self.queue.snapshot()["state"] == "completed")
        self.assertEqual(requests, ["TEST001", "TEST002", "TEST001"])
        runs = self.work.analysis.overview({})["runs"]
        self.assertEqual(len(runs), 2)
        self.assertTrue(all(run["status"] == "completed" for run in runs))

    def test_logout_pauses_and_restart_requires_explicit_resume(self):
        QueueSDK.block = "TEST001"
        self.action()
        self.assertTrue(QueueSDK.entered.wait(4))
        self.action("pause")
        QueueSDK.release.set()
        self.wait(lambda: not self.queue.snapshot()["active_mrn"])
        self.app.close()
        self.app = BotApplication(Settings(), Path(self.temp.name), QueueSDK)
        self.key = self.app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = self.app.workspace(self.key)
        self.queue = self.work.analysis.cataract_queue
        self.queue.clock = lambda: self.now
        self.queue.delay = Mock(return_value=12)
        self.action()
        self.assertEqual(self.queue.snapshot()["state"], "paused")
        self.assertEqual(len(self.numeric_calls("TEST001")), 1)
        self.action("resume")
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.advance()
        self.wait(lambda: self.queue.snapshot()["state"] == "completed")
        self.assertEqual(len(self.numeric_calls("TEST001")), 1)
        self.work.logout()
        self.assertEqual(self.queue.snapshot()["state"], "paused")
        with self.assertRaises(ValueError):
            self.action("resume")

    def test_queue_rejects_wrong_patient_account_readonly_and_bad_action(self):
        before = list(QueueSDK.calls)
        with self.assertRaises(ValueError):
            self.action("prioritize", "FOREIGN")
        with self.assertRaises(ValueError):
            self.action("invalid")
        other = self.app.login({"username": "OTHER", "password": "synthetic"})["account"]["id"]
        before = list(QueueSDK.calls)
        with self.assertRaises(ValueError):
            self.app.workspace(other).analysis.cataract_queue.handle({"cohort_id": self.cohort["id"], "action": "start"})
        self.app.read_only = True
        with self.assertRaises(ValueError):
            self.action()
        self.assertEqual(QueueSDK.calls, before)

    def test_logout_during_read_retains_current_patient_until_explicit_continue(self):
        QueueSDK.block = "TEST001"
        self.action()
        self.assertTrue(QueueSDK.entered.wait(4))
        logout = threading.Thread(target=self.work.logout)
        logout.start()
        self.wait(lambda: self.queue.snapshot()["state"] == "paused")
        QueueSDK.release.set()
        logout.join(4)
        self.assertFalse(logout.is_alive())
        self.wait(lambda: not self.queue.snapshot()["active_mrn"])
        self.assertIn("TEST001", self.queue.snapshot()["pending"])
        self.assertEqual(len(self.numeric_calls("TEST001")), 1)
        self.assertIsNotNone(self.work.analysis.store.step("TEST001", "numeric-history"))
        self.app.login({"id": self.key, "password": "synthetic"})
        self.action("prioritize", "TEST001")
        self.assertEqual(self.queue.snapshot()["state"], "paused")
        self.action("resume")
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.assertEqual(len(self.numeric_calls("TEST001")), 1)

    def test_session_reset_before_paused_read_returns_keeps_patient_for_resume(self):
        QueueSDK.block = "TEST001"
        self.action()
        self.assertTrue(QueueSDK.entered.wait(4))
        # Force the other logout ordering: the session fence wins the race.
        self.queue.pause("synthetic logout")
        self.work.resources.reset()
        QueueSDK.release.set()
        self.wait(lambda: not self.queue.snapshot()["active_mrn"])
        self.assertEqual(self.queue.snapshot()["pending"], ["TEST001", "TEST002"])
        self.assertIsNone(self.work.analysis.store.step("TEST001", "numeric-history"))
        self.work.logout()
        self.app.login({"id": self.key, "password": "synthetic"})
        self.assertEqual(self.queue.snapshot()["state"], "paused")
        self.assertEqual(len(self.numeric_calls("TEST001")), 1)
        self.action("resume")
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.assertEqual(self.queue.snapshot()["pending"], ["TEST002"])
        self.assertEqual(len(self.numeric_calls("TEST001")), 2)
        self.assertIsNotNone(self.work.analysis.store.step("TEST001", "numeric-history"))

    def test_unrecoverable_connection_pauses_without_automatic_retry(self):
        QueueSDK.fail_connection = "TEST001"
        self.action()
        self.wait(lambda: self.queue.snapshot()["state"] == "paused" and not self.queue.snapshot()["active_mrn"])
        self.assertFalse(self.work.gateway.online)
        self.assertIn("TEST001", self.queue.snapshot()["pending"])
        before = list(QueueSDK.calls)
        self.advance()
        self.assertEqual(QueueSDK.calls, before)
        QueueSDK.fail_connection = ""
        self.app.login({"id": self.key, "password": "synthetic"})
        self.action("resume")
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.assertEqual(self.queue.snapshot()["pending"], ["TEST002"])
        self.assertIsNotNone(self.work.analysis.store.step("TEST001", "numeric-history"))

    def test_most_recent_priority_and_collection_change_retire_old_work(self):
        self.cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                     "name": "three", "mrns": "TEST001 TEST002 TEST003"})
        QueueSDK.block = "TEST001"
        self.action()
        self.assertTrue(QueueSDK.entered.wait(4))
        self.action("prioritize", "TEST002")
        self.action("prioritize", "TEST003")
        QueueSDK.release.set()
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.assertEqual([row[2] for row in QueueSDK.calls if row[1] == "numeric-history"], ["TEST001", "TEST003"])
        former = self.cohort
        self.cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.key,
                                                     "name": "new", "mrns": "TEST004"})
        self.action(mrn="TEST004")
        self.wait(lambda: self.queue.snapshot()["state"] == "completed")
        self.assertFalse(self.numeric_calls("TEST002"))
        saved = self.work.analysis.store.document("analysis_cohorts", former["id"])["cataract_queue"]
        self.assertEqual(saved["state"], "paused")
        self.assertFalse(any(key[0] == former["id"] for key in self.queue.jobs))

    def test_removing_paused_collection_releases_background_schedule(self):
        self.action()
        self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
        self.action("pause")
        self.work.analysis.delete_cohort({"id": self.cohort["id"]})
        self.advance()
        self.assertFalse(self.queue.snapshot()["pending"])
        self.assertFalse(self.numeric_calls("TEST002"))

    def test_scoped_http_queue_authorization_and_duplicate_submission(self):
        other = self.app.login({"username": "OTHER", "password": "synthetic"})["account"]["id"]
        with BotServer(0, self.app) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
            thread.start()
            def request(account, csrf=True):
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=4)
                headers = {"Content-Type": "application/json", "X-VGHKS-Session": self.app.session_token}
                if csrf:
                    headers["X-CSRF-Token"] = self.app.csrf_token
                connection.request("POST", f"/api/accounts/{account}/analysis/cataract/queue",
                                   json.dumps({"cohort_id": self.cohort["id"], "mrn": "TEST001", "action": "start"}), headers)
                response = connection.getresponse()
                status = response.status
                response.read()
                connection.close()
                return status
            try:
                self.assertEqual(request(self.key, csrf=False), 403)
                self.assertEqual(request(other), 400)
                QueueSDK.block = "TEST001"
                self.assertEqual(request(self.key), 200)
                self.assertTrue(QueueSDK.entered.wait(4))
                self.assertEqual(request(self.key), 200)
                self.assertEqual(len(self.work.analysis.overview({})["runs"]), 1)
                QueueSDK.release.set()
                self.wait(lambda: self.queue.snapshot()["state"] == "waiting")
            finally:
                QueueSDK.release.set()
                server.shutdown()
                thread.join(2)
