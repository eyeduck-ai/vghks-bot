"""Synthetic account, real IVI store and collection pipeline. No network."""
import tempfile
import unittest
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Event
from time import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import retina_demo as demo
from async_helpers import join_threads, wait_event, wait_until
from vghks_sdk import RequestError
from vghks_sdk.models.review import ReviewCaseFilter

from vghks_bot.bot import BotApplication
from vghks_bot.retina_download.portal import SkipPatient
from vghks_bot.retina_queue import Batch, Item
from vghks_bot.retina_workbench import RetinaWorkbench
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import TAIPEI, Settings, timestamp, today

A, B, C = ("900001", "900002", "900003")
COHORT, OTHER = "a" * 32, "b" * 32


class IntakeTests(unittest.TestCase):
    def test_large_queue_delta_and_single_row_resume(self):
        batch = Batch(COHORT, today().isoformat(), {str(i): Item(None) for i in range(500)})
        self.tool.queue._save(batch)
        full = batch.snapshot(None, "")
        self.assertFalse(full["delta"])
        batch.items["111"].state = "done"
        batch.items["222"].state = "done"
        self.tool.queue._save(batch, "111")
        saved = self.tool.library.intake(COHORT, batch.day)
        self.assertEqual(saved["items"]["111"]["state"], "done")
        self.assertEqual(saved["items"]["222"]["state"], "pending")
        diff = batch.snapshot(None, full["cursor"])
        self.assertEqual(set(diff["items"]), {"111", "222"})
        self.assertTrue(diff["delta"])
        self.assertEqual(batch.snapshot(None, diff["cursor"])["items"], {})
        self.assertEqual(len(batch.snapshot(None, full["cursor"])["items"]), 500)

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        app = BotApplication(Settings(), Path(tmp), BotSyntheticSDK)
        self.addCleanup(app.close)
        account = app.login({"username": "IVIATEST", "password": "synthetic"})["account"]
        self.work = app.workspace(account["id"])
        self.tool = self.work.retina
        self.group(COHORT, [A, B, C])
        self.sdk = self.enterContext(demo.connect(None, SimpleNamespace(mrns=[A, B, C])))
        self.connector = self.enterContext(patch("vghks_bot.retina_workbench.connect",
                                                  return_value=nullcontext(self.sdk)))
        self.enterContext(patch("vghks_bot.retina_queue.default_period",
                                return_value={"start": "2024-01-01", "end": "2025-07-01"}))
        self.visits = self.sdk.records.get_visit_cases = Mock(wraps=demo._visits)
        self.image = self.sdk.orders.download_pacs_image = Mock(wraps=demo._image)
        self.saved = self.enterContext(patch.object(self.tool.library, "save_live",
                                                   wraps=self.tool.library.save_live))
        self.ready, self.proceed = Event(), Event()
        self.addCleanup(self.proceed.set)

    def group(self, key, mrns, *, handoff=False):
        members = [{"mrn": m, "account_id": self.work.account_id} for m in mrns]
        members += [{"mrn": "000077", "account_id": "other"}]
        source = {"id": key, "members": members}
        if handoff:
            source["worklist_module"] = "retina"
            members.append({"mrn": "000078"})
        self.work.analysis.store.save_document("analysis_cohorts", source)

    def cmd(self, command, mrn=None, cohort=COHORT):
        return self.tool.handle("queue", dict(command=command, cohort=cohort, mrn=mrn))

    def background(self, cohort=OTHER, **options):
        return self.tool.handle("queue", {"command": "start", "cohort": cohort, "background": True, **options})

    def refresh(self, mrn, start, end):
        return self.tool.handle("refresh", {"cohort": COHORT, "mrn": mrn, "start": start, "end": end})

    def wait(self, cohort=COHORT):
        self.tool.worker.join(8)
        self.assertFalse(self.tool.status()["active"])
        return self.tool.status(cohort)["queue"]

    def completed_publications(self):
        return [c.args[0]["mrn"] for c in self.saved.call_args_list if not c.kwargs.get("partial")]

    def expire(self, *mrns):
        batch = self.tool.queue.batches[COHORT]
        for mrn in mrns:
            batch.items[mrn].checked_at -= 86400
            self.tool.queue._save(batch, mrn)

    def hold_first(self):
        def delay(ref):
            if not self.ready.is_set():
                self.ready.set()
                self.proceed.wait(5)
            return demo._image(ref)
        self.image.side_effect = delay
        self.cmd("start")
        self.assertTrue(self.ready.wait(5), self.tool.status())

    def hold_manual(self):
        def manual():
            self.ready.set()
            wait_event(self.proceed, label="allow manual IVI work to finish")
            return "完成"

        self.tool.start(A, manual, kind="analyze")
        wait_event(self.ready, label="manual IVI work started")
        return self.tool.worker

    def test_first_and_later_images_follow_selected_patients_without_frame_polling(self):
        arrived, release = Event(), Event()
        self.addCleanup(release.set)
        def recognize(*args, **kwargs):
            arrived.set()
            wait_event(release, label="finish recognition after final download")
            return {"status": "ok", "eye": "OD"}

        with patch("vghks_bot.retina_vision.analyze", side_effect=recognize) as reader:
            self.hold_first()
            self.assertEqual(self.tool.handle("capture", {"cohort": COHORT, "mrn": A}), {})
            self.assertEqual(self.tool.capture.background(), [])
            self.proceed.set()
            try:
                wait_event(arrived, label="first image recognized from backend publication")
                self.tool.handle("capture", {"cohort": COHORT, "mrn": B})
                self.assertEqual(self.wait()["done"], 3)
                self.assertEqual(reader.call_count, 1)
            finally:
                release.set()
            wait_until(lambda: self.tool.capture.worker is None, label="finish both selected charts")
            self.assertEqual(reader.call_count, 24)
            for mrn in (A, B):
                self.assertNotIn("capture_key", self.tool.library.read(mrn))
            self.assertIn("capture_key", self.tool.library.read(C))
            self.assertEqual(len(self.tool.capture.background()), 2)

    def test_capture_stop_affects_one_patient_and_batch_pause_resumes_only_selected(self):
        ready, proceed = Event(), Event()
        self.addCleanup(proceed.set)

        def recognize(*args, **kwargs):
            ready.set()
            wait_event(proceed, label="release paused capture")
            return {"status": "ok", "eye": "OD"}

        self.cmd("start")
        self.assertEqual(self.wait()["done"], 3)
        with patch("vghks_bot.retina_vision.analyze", side_effect=recognize) as reader:
            try:
                for mrn in (A, B):
                    self.tool.handle("capture", {"cohort": COHORT, "mrn": mrn})
                wait_event(ready, label="start first selected chart")
                self.tool.handle("capture_stop", {"cohort": COHORT, "mrn": B})
                self.assertTrue(self.tool.capture.status(COHORT, A)["active"])
                self.assertIsNone(self.tool.capture.status(COHORT, B))
                self.cmd("pause")
                self.assertEqual([row["state"] for row in self.tool.capture.background()], ["paused", "paused"])
                self.assertEqual(self.tool.handle("capture", {"cohort": COHORT, "mrn": B}), {})
            finally:
                proceed.set()
            wait_until(lambda: self.tool.capture.worker is None, label="pause at safe write boundary")
            self.assertIn("capture_key", self.tool.library.read(A))
            self.cmd("resume")
            wait_until(lambda: self.tool.capture.worker is None, label="resume selected patient")
            self.assertEqual(reader.call_count, 13)
            self.assertNotIn("capture_key", self.tool.library.read(A))
            self.assertIn("capture_key", self.tool.library.read(B))
            self.assertIn("capture_key", self.tool.library.read(C))

    def test_idle_reviews_follow_clinical_batch_and_prioritize_an_opened_case(self):
        # Keep this fixture's two visits in range, with the intake ending today.
        self.enterContext(patch("vghks_bot.retina_queue.default_period",
                                return_value={"start": "2024-01-01", "end": today().isoformat()}))
        self.work.gateway.connection.reviews = self.sdk.reviews
        self.work.gateway.connection.auth = self.sdk.auth
        self.sdk.auth.check = Mock(wraps=self.sdk.auth.check)
        query = self.sdk.reviews.get_cases
        requests = []
        def hold(query_filter):
            requests.append(query_filter.mrn)
            if query_filter.mrn == A:
                self.ready.set()
                self.proceed.wait(5)
            return query(query_filter)
        self.sdk.reviews.get_cases = hold
        self.sdk.reviews.get_orders = Mock(wraps=self.sdk.reviews.get_orders)
        self.cmd("start")
        self.assertTrue(self.ready.wait(8))
        self.assertEqual(self.completed_publications(), [A, B, C])
        self.assertFalse(self.tool.status()["active"])
        worker = self.tool.lookups.worker
        for _ in range(2):
            state = self.tool.handle("reviews", {"cohort": COHORT, "mrn": C})
            self.assertEqual(state["state"], "loading")
        self.proceed.set()
        worker.join(6)
        self.assertFalse(worker.is_alive())
        self.assertEqual(requests, [A, C, B])
        self.assertEqual(sum(call.kwargs.get("only") == ("review",)
                             for call in self.sdk.auth.check.call_args_list), 1)
        self.assertEqual([call.args[0].apply_seq for call in self.sdk.reviews.get_orders.call_args_list],
                         ["3", "2", "1"])
        for mrn in (A, B, C):
            self.assertEqual(self.tool.lookups.results[mrn]["state"], "done")
            self.assertEqual(len(self.tool.library.reviews(mrn)), 1)
        self.cmd("start")
        self.assertIsNone(self.tool.lookups.worker)
        self.assertEqual(requests, [A, C, B])

    def test_approval_outage_stops_network_but_keeps_reusing_the_next_patients(self):
        self.enterContext(patch("vghks_bot.retina_queue.default_period",
                                return_value={"start": "2024-01-01", "end": today().isoformat()}))
        # C is already in the shared account store.
        case = self.sdk.reviews.get_cases(ReviewCaseFilter(mrn=C))[0]
        self.work.approvals.remember_patient_result(C, [case], timestamp())
        for part, read in (("orders", self.sdk.reviews.get_orders), ("detail", self.sdk.reviews.get_case)):
            self.work.approvals.remember_patient_result(C, read(case.reference), timestamp(),
                                                        ref=case.reference, part=part, decision=case.verify_code)
        gateway = self.work.gateway.connection
        gateway.auth.check = Mock(side_effect=RequestError("synthetic", status_code=503, category="HTTP"))
        self.cmd("start")
        self.wait()
        if worker := self.tool.lookups.worker:
            worker.join(6)
            self.assertFalse(worker.is_alive())
        gateway.auth.check.assert_called_once_with(only=("review",))
        self.assertEqual([self.tool.lookups.results[m]["state"] for m in (A, B, C)], ["failed", "failed", "done"])
        self.assertEqual(len(self.tool.library.reviews(C)), 1)

    def test_switch_at_resource_boundary_resume_and_idempotent_reopen(self):
        self.hold_first()
        state = self.cmd("select", C)
        self.assertEqual(state["queue"]["priority"], C)
        self.assertEqual(state["queue"]["items"][A]["state"], "running")
        self.assertEqual(state["queue"]["total"], 3)
        self.proceed.set()
        batch = self.wait()
        self.assertEqual([c.args[0] for c in self.visits.call_args_list], [A, C, A, B])
        self.assertEqual(self.completed_publications(), [C, A, B])
        self.assertEqual(self.image.call_count, 36)
        self.assertEqual(batch["done"], 3)
        for m, row in batch["items"].items():
            self.assertEqual((row["state"], row["images"]), ("done", 12))
            self.assertGreater(row["revision"], 1)
            self.assertEqual(self.tool.library.read(m)["mrn"], m)
        self.assertFalse(self.cmd("select", A)["active"])
        self.assertFalse(self.cmd("start")["active"])
        self.tool = RetinaWorkbench(self.tool.library.folder, self.work)
        self.assertEqual(self.cmd("start")["queue"], batch)
        self.connector.assert_called_once()

    def test_pause_reopen_resume_priority_and_manual_update(self):
        self.hold_first()
        self.cmd("pause")
        self.proceed.set()
        self.assertTrue(self.wait()["paused"])
        self.tool = RetinaWorkbench(self.tool.library.folder, self.work)
        self.assertFalse(self.cmd("start")["active"])
        self.cmd("select", B)
        self.cmd("resume")
        completed = self.wait()
        self.assertEqual(completed["done"], 3)
        self.assertEqual(self.visits.call_args_list[1].args[0], B)
        self.tool.handle("refresh", {"cohort": COHORT, "mrn": C, "start": "", "end": ""})
        self.assertGreater(self.wait()["items"][C]["revision"], completed["items"][C]["revision"])
        self.assertEqual(self.visits.call_args.args[0], C)
        self.assertEqual(self.image.call_count, 36)

    def test_running_history_and_disjoint_manual_range_resume_together_without_downloading_gap(self):
        self.group(COHORT, [A])
        self.enterContext(patch("vghks_bot.retina_download.clinic.today", return_value=date(2025, 7, 1)))
        first = demo._visits(A)[0]
        old = replace(first, visit_date=date(2021, 1, 15), case_no="4")
        gap = replace(first, visit_date=date(2023, 1, 15), case_no="5")
        self.visits.return_value = [*demo._visits(A), old, gap]
        numeric = self.sdk.records.get_numeric_report = Mock(wraps=self.sdk.records.get_numeric_report)
        cases = self.sdk.orders.get_case_orders = Mock(wraps=self.sdk.orders.get_case_orders)
        self.hold_first()
        self.refresh(A, "2021-01-01", "2021-01-31")
        self.cmd("pause")
        self.proceed.set()
        self.assertTrue(self.wait()["paused"])
        self.tool = RetinaWorkbench(self.tool.library.folder, self.work)
        restored = self.cmd("start")["queue"]["items"][A]
        self.assertEqual(restored["period"], ("2024-01-01", "2025-07-01"))
        self.assertEqual(restored["extra_periods"], (("2021-01-01", "2021-01-31"),))
        self.cmd("resume")
        self.assertEqual(self.wait()["items"][A]["state"], "done")
        chart = self.tool.library.read(A)
        self.assertEqual([d["date"] for d in chart["dates"] if d["reports"]],
                         ["2021-01-15", demo._FIRST.isoformat(), demo._FOLLOWUP.isoformat()])
        self.assertNotIn(gap, [call.args[0] for call in numeric.call_args_list + cases.call_args_list])
        self.assertEqual(self.visits.call_count, 2, "one verification before pause and one combined pass on resume")
        self.assertEqual(self.image.call_count, 18)
        self.assertEqual(self.tool.library.coverage(A)["start"], "2024-01-01")

    def test_earlier_overlapping_range_keeps_pending_dates_and_prioritizes_that_patient(self):
        self.hold_first()
        state = self.refresh(C, "2023-06-01", "2024-06-01")["queue"]
        self.assertEqual(state["priority"], C)
        self.assertEqual(state["items"][C]["period"], ("2023-06-01", "2025-07-01"))
        self.assertFalse(state["items"][C]["extra_periods"])
        self.proceed.set()
        self.assertEqual(self.wait()["done"], 3)
        self.assertEqual(self.completed_publications(), [C, A, B])
        self.assertEqual([call.args[0] for call in self.visits.call_args_list], [A, C, A, B])
        self.assertEqual(self.image.call_count, 36)

    def test_covering_range_replaces_pending_subsets_and_keeps_today_shortcut(self):
        item = Item(("2024-01-01", "2025-07-01"), today_first=True)
        item.add_period(("2021-01-01", "2021-01-31"))
        item.add_period(("2020-01-01", "2025-07-01"))
        self.assertEqual(item.request, (("2020-01-01", "2025-07-01"), "full", True, ()))
        item.add_period(None)
        item.add_period(("2024-01-01", "2024-01-02"))
        self.assertEqual(item.request, (None, "full", True, ()))
        today = Item(("2024-01-01", "2025-07-01"), mode="today")
        today.add_period(("2021-01-01", "2021-01-31"))
        self.assertEqual(today.request, (("2021-01-01", "2021-01-31"), "full", True, ()))

    def test_membership_and_session_checks(self):
        with self.assertRaises(ValueError):
            self.cmd("start", "000077")
        self.hold_first()
        before = self.tool.library.read(A)
        self.assertTrue(before["partial"])
        self.group(COHORT, [B])
        self.proceed.set()
        items = self.wait()["items"]
        self.assertEqual(items[A]["state"], "skipped")
        self.assertEqual(items[C]["state"], "skipped")
        self.assertEqual(self.completed_publications(), [B])
        self.assertEqual(self.tool.library.read(A), before, "no publication after removal from cohort")
        self.assertNotIn(C, self.tool.library.members())
        self.work.logout()
        with self.assertRaises(ValueError):
            self.cmd("start")
        with self.assertRaises(ValueError):
            RetinaWorkbench(self.tool.library.folder).handle("queue", {"command": "start", "cohort": COHORT})

    def test_skip_declined_or_bad_patient_continue(self):
        def load(mrn):
            if mrn == A:
                job = self.tool.live
                if not job.access(mrn, [{"code": "test", "label": "synthetic"}]):
                    raise SkipPatient()
            if mrn == B:
                raise ValueError("invalid")
            return demo._visits(mrn)
        self.visits.side_effect = load
        self.cmd("start")
        for _ in range(200):
            status = self.tool.status()
            if status.get("prompt"):
                break
            self.proceed.wait(.01)
        self.tool.handle("access", {"id": status["prompt"]["id"], "code": ""})
        result = self.wait()
        self.assertEqual(result["done"], 3)
        self.assertEqual([item["state"] for item in result["items"].values()], ["skipped", "failed", "done"])
        self.assertEqual(self.tool.library.members(), [C])

    def test_new_cohort_does_not_discard_an_existing_queue(self):
        self.group(COHORT, [A, B])
        self.group(OTHER, [C, B])
        self.hold_first()
        self.cmd("start", cohort=OTHER)
        self.proceed.set()
        self.assertEqual(self.wait()["done"], 2)
        self.assertEqual(self.wait(OTHER)["done"], 2)
        self.assertEqual(self.completed_publications(), [C, B, A])
        self.assertEqual(self.image.call_count, 36)
        self.assertFalse(self.cmd("start", cohort=OTHER)["active"])

    def test_background_handoff_joins_after_active_cohort_without_stealing_priority(self):
        self.group(COHORT, [A, B])
        self.group(OTHER, [C, B], handoff=True)
        self.hold_first()
        try:
            self.cmd("select", B)
            for _ in range(2):
                batch = self.background()["queue"]
                self.assertEqual(list(batch["items"]), [C, B])
                self.assertEqual(batch["priority"], "")
                self.assertEqual(self.tool.queue.current, COHORT)
                self.assertEqual(self.tool.status(COHORT)["queue"]["priority"], B)
        finally:
            self.proceed.set()
        self.assertEqual(self.wait()["done"], 2)
        self.assertEqual(self.wait(OTHER)["done"], 2)
        self.assertEqual(self.completed_publications(), [B, A, C])
        self.connector.assert_called_once()

    def test_background_handoff_waits_for_manual_work_and_rechecks_membership(self):
        self.group(OTHER, [B, C], handoff=True)
        worker = self.hold_manual()
        try:
            with self.assertRaises(ValueError):
                self.cmd("start", cohort=OTHER)
            state = self.background()
            self.assertEqual((state["kind"], state["mrn"]), ("analyze", A))
            self.assertEqual(state["queue"]["total"], 2)
            self.connector.assert_not_called()
            self.group(OTHER, [B], handoff=True)
        finally:
            self.proceed.set()
            join_threads([worker], label="manual IVI work ended", preserve_error=True)
        batch = self.wait(OTHER)
        self.assertEqual(batch["items"][C]["state"], "skipped")
        self.assertEqual(self.completed_publications(), [B])
        self.visits.assert_called_once_with(B)

    def test_background_handoff_reconciles_removal_during_a_read(self):
        self.group(COHORT, [A, B])
        self.hold_first()
        try:
            self.group(COHORT, [B, C], handoff=True)
            self.assertEqual(list(self.background(COHORT)["queue"]["items"]), [B, C])
        finally:
            self.proceed.set()
        self.assertEqual(self.wait()["done"], 2)
        self.assertEqual(self.completed_publications(), [B, C])

    def test_logout_cancels_handoff_waiting_for_manual_work(self):
        self.group(OTHER, [B], handoff=True)
        worker = self.hold_manual()
        try:
            self.background()
            self.work.logout()
        finally:
            self.proceed.set()
            join_threads([worker], label="cancel manual IVI work after logout", preserve_error=True)
        self.assertTrue(self.tool.status(OTHER)["queue"]["paused"])
        self.connector.assert_not_called()
        with self.assertRaises(ValueError):
            self.background()

    def test_background_handoff_only_starts_batches_and_keeps_pause_on_append(self):
        with self.assertRaises(ValueError):
            self.background(COHORT)
        self.group(OTHER, [B], handoff=True)
        for invalid in ({"command": "pause"}, {"mrn": B}, {"background": "yes"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.background(**invalid)
        self.background()
        self.assertEqual(self.wait(OTHER)["done"], 1)
        self.cmd("pause", cohort=OTHER)
        self.group(OTHER, [B, C], handoff=True)
        state = self.background()
        self.assertFalse(state["active"])
        self.assertTrue(state["queue"]["paused"])
        self.assertEqual(state["queue"]["items"][C]["state"], "paused")
        self.cmd("resume", cohort=OTHER)
        self.assertEqual(self.wait(OTHER)["done"], 2)
        self.assertEqual(self.completed_publications(), [B, C])

    def test_resubmission_rechecks_every_expired_patient_and_finds_delayed_exams(self):
        self.enterContext(patch("vghks_bot.retina_queue.default_period",
                                return_value={"start": "2024-01-01", "end": today().isoformat()}))
        self.cmd("start")
        self.wait()
        self.visits.reset_mock()
        self.image.reset_mock()
        self.expire(B, C)
        later = (today() - timedelta(days=1)).isoformat()
        def updated(case):
            rows = demo._orders(case)
            if case.mrn == B:
                rows[0] = replace(rows[0], execution_date=later)
            return rows
        orders = self.sdk.orders
        orders.get_case_orders = Mock(side_effect=updated)
        orders.get_order_history = Mock(wraps=orders.get_order_history)
        self.cmd("start", C)
        result = self.wait()
        self.assertEqual(result["done"], 3)
        for mrn in (C, B):
            self.assertEqual(result["items"][mrn]["message"], f"最近就診 {demo._FOLLOWUP.isoformat()} · 已更新")
        self.assertEqual([call.args[0] for call in self.visits.call_args_list], [C, B])
        self.assertEqual([call.args[0] for call in orders.get_case_orders.call_args_list],
                         [demo._visits(C)[1], demo._visits(B)[1]])
        self.assertEqual(orders.get_order_history.call_count, 2)
        self.assertTrue(all(c.args[1].lookback_days == (today() - demo._FOLLOWUP).days + 1
                            for c in orders.get_order_history.call_args_list))
        chart = self.tool.library.read(B)
        by_day = {row["date"]: row["reports"] for row in chart["dates"]}
        self.assertEqual(by_day[later][0]["name"], "Microsonography")
        self.image.assert_not_called()
        self.assertFalse(self.cmd("start")["active"])

    def test_restoring_a_paused_queue_defers_expired_rows_until_resume(self):
        self.cmd("start")
        self.wait()
        self.cmd("pause")
        self.visits.reset_mock()
        self.tool = RetinaWorkbench(self.tool.library.folder, self.work)
        with patch("vghks_bot.retina_queue.time", return_value=time() + 86400):
            state = self.cmd("start")
            self.assertTrue(state["queue"]["paused"])
            self.assertFalse(state["active"])
            self.visits.assert_not_called()
            self.cmd("resume")
            self.assertEqual(self.wait()["done"], 3)
            self.assertEqual([call.args[0] for call in self.visits.call_args_list], [A, B, C])
            self.assertFalse(self.cmd("start")["active"])

    def test_other_cohort_reuses_fresh_results_and_joins_the_same_running_patient(self):
        self.group(COHORT, [A, B])
        self.group(OTHER, [A, B])
        self.cmd("start")
        self.wait()
        self.expire(B)
        self.visits.reset_mock()
        self.saved.reset_mock()
        def block(mrn):
            self.ready.set()
            self.proceed.wait(5)
            return demo._visits(mrn)
        self.visits.side_effect = block
        self.cmd("start", cohort=OTHER)
        self.assertTrue(self.ready.wait(4))
        self.cmd("start", B, cohort=COHORT)
        self.proceed.set()
        self.assertEqual(self.wait(COHORT)["done"], 2)
        self.assertEqual(self.wait(OTHER)["done"], 2)
        self.visits.assert_called_once_with(B)
        self.assertEqual(self.completed_publications(), [B])
        self.assertFalse(self.cmd("start", cohort=OTHER)["active"])

    def test_same_day_addition_reuses_completed_members_across_restart_and_manual_updates(self):
        self.group(COHORT, [A, B])
        self.group(OTHER, [A, B, C])
        morning = datetime(2025, 7, 1, 8, tzinfo=TAIPEI).timestamp()
        with patch("vghks_bot.retina_queue.time", return_value=morning):
            self.cmd("start")
            self.wait()
        self.visits.reset_mock()
        self.image.reset_mock()
        self.tool = RetinaWorkbench(self.tool.library.folder, self.work)
        with patch("vghks_bot.retina_queue.time", return_value=morning + 3600):
            self.cmd("start", cohort=OTHER)
            self.assertEqual(self.wait(OTHER)["done"], 3)
            self.visits.assert_called_once_with(C)
            self.assertEqual(self.image.call_count, 12)
            self.visits.reset_mock()
            self.assertFalse(self.cmd("select", A, cohort=OTHER)["active"])
            self.cmd("pause", cohort=OTHER)
            self.assertFalse(self.cmd("resume", cohort=OTHER)["active"])
            self.visits.assert_not_called()
            self.cmd("today", A, cohort=OTHER)
            self.wait(OTHER)
            self.visits.assert_called_once_with(A)
            self.visits.reset_mock()
            self.assertFalse(self.cmd("start")["active"])
            self.assertEqual(self.tool.queue.batches[COHORT].items[A].checked_at, morning + 3600)
            self.refresh(B, "", "")
            self.wait()
            self.visits.assert_called_once_with(B)
            self.assertFalse(self.cmd("start", cohort=OTHER)["active"])
            self.visits.assert_called_once_with(B)

    def test_old_order_scope_or_missing_chart_cannot_suppress_intake(self):
        self.group(COHORT, [A, B])
        self.group(OTHER, [A, B])
        self.cmd("start")
        self.wait()
        batch = self.tool.queue.batches[COHORT]
        batch.items[A].order_scope = ""
        self.tool.queue._save(batch, A)
        with self.tool.library.db(write=True) as db:
            db.execute("DELETE FROM subjects WHERE mrn=?", (B,))
        self.visits.reset_mock()
        self.cmd("start", cohort=OTHER)
        self.wait(OTHER)
        self.assertEqual([c.args[0] for c in self.visits.call_args_list], [A, B])

    def test_selection_over_midnight_checks_only_that_patient_once_then_resume_checks_rest(self):
        self.group(COHORT, [A, B])
        midnight = datetime(2025, 7, 2, tzinfo=TAIPEI).timestamp()
        with patch("vghks_bot.retina_queue.time", return_value=midnight - 10):
            self.cmd("start")
            self.wait()
        self.visits.reset_mock()
        with (patch("vghks_bot.retina_queue.time", return_value=midnight + 10),
              patch("vghks_bot.retina_queue.default_period",
                    return_value={"start": "2024-01-02", "end": "2025-07-02"})):
            self.cmd("select", B)
            self.wait()
            self.assertFalse(self.cmd("select", B)["active"])
            self.visits.assert_called_once_with(B)
            self.cmd("pause")
            self.cmd("resume")
            self.wait()
            self.assertEqual([c.args[0] for c in self.visits.call_args_list], [B, A])
            self.assertFalse(self.cmd("start")["active"])

    def test_manual_shortcut_or_disjoint_ranges_do_not_establish_full_coverage(self):
        default = ("2024-01-01", "2025-07-01")
        for item in (Item(default, mode="today", state="done"),
                     Item(("2025-07-01", "2025-07-01"), mode="full", state="done",
                          extra_periods=(("2024-01-01", "2025-05-31"),))):
            item.record_check(default[1], item.state)
            self.assertFalse(item.fresh(time(), default))

    def test_expired_partial_all_history_rechecks_only_latest_and_keeps_incomplete_status(self):
        self.group(COHORT, [A])
        def missing_old_image(ref):
            if ref.request_no == "1":
                raise ValueError("MISSING_IMAGE")
            return demo._image(ref)
        self.image.side_effect = missing_old_image
        self.cmd("start")
        self.assertEqual(self.wait()["items"][A]["state"], "partial")
        self.refresh(A, "", "")
        partial = self.wait()["items"][A]
        self.assertIsNone(partial["period"])
        self.assertEqual(partial["state"], "partial")
        self.visits.reset_mock()
        self.image.reset_mock()
        cases = self.sdk.orders.get_case_orders = Mock(wraps=self.sdk.orders.get_case_orders)
        self.assertFalse(self.cmd("start")["active"])
        with patch("vghks_bot.retina_queue.time", return_value=time() + 65):
            self.cmd("start")
            result = self.wait()["items"][A]
            self.assertEqual(result["state"], "partial")
            self.assertTrue(self.tool.library.read(A)["partial"])
            cases.assert_called_once_with(demo._visits(A)[1])
            self.visits.assert_called_once_with(A)
            self.image.assert_not_called()
            self.assertFalse(self.cmd("start")["active"])

    def test_connection_failure_pauses_until_manual_resume(self):
        self.connector.side_effect = OSError("offline")
        self.cmd("start")
        self.assertTrue(self.wait()["paused"])
        self.tool = RetinaWorkbench(self.tool.library.folder, self.work)
        self.assertFalse(self.cmd("start")["active"])
        self.connector.side_effect = None
        self.cmd("resume")
        self.assertEqual(self.wait()["done"], 3)
