"""Observe real publications and HTTP workbench actions with synthetic SDK resources."""
import tempfile
import unittest
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from time import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import retina_demo as demo
from vghks_sdk import RequestError
from vghks_sdk.models import (
    BinaryAsset,
    ClinicalOrder,
    NumericHistoryFilter,
    NumericHistoryReport,
    NumericReport,
    NumericTable,
    OrderHistoryFilter,
    OrderReportRef,
    PacsStudyRef,
    SoapRecord,
)

from vghks_bot.bot import BotApplication
from vghks_bot.retina_case import all_images
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings, timestamp, today
from vghks_bot.tool_policy import ORDER_SCOPE

MRN, GROUP = "900057", "f" * 32


class ClinicTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        app = BotApplication(Settings(), Path(tmp), BotSyntheticSDK)
        self.addCleanup(app.close)
        account = app.login({"username": "CLINIC", "password": "synthetic"})["account"]
        self.work = app.workspace(account["id"])
        self.work.analysis.store.save_document("analysis_cohorts", {"id": GROUP, "members": [{"mrn": MRN}]})
        self.ivi = self.work.retina
        self.enterContext(patch.object(demo, "_FIRST", today() - timedelta(days=28)))
        self.enterContext(patch.object(demo, "_FOLLOWUP", today()))
        self.sdk = self.enterContext(demo.connect(None, SimpleNamespace(mrns=[MRN])))
        self.connect = self.enterContext(patch("vghks_bot.retina_workbench.connect",
                                                return_value=nullcontext(self.sdk)))
        self.services = [self.sdk.records, self.sdk.orders, self.sdk.reviews]
        for service in self.services:
            for name, method in vars(service).items():
                setattr(service, name, Mock(wraps=method))
        self.work.gateway.connection.reviews = self.sdk.reviews
        self.work.gateway.connection.auth = self.sdk.auth
        self.values = {"cohort": GROUP, "mrn": MRN}

    def clear_calls(self):
        for service in self.services:
            for mock in vars(service).values():
                mock.reset_mock()

    def earlier_visits(self, age):
        last = today() - timedelta(days=age)
        self.enterContext(patch.object(demo, "_FIRST", last - timedelta(days=28)))
        self.enterContext(patch.object(demo, "_FOLLOWUP", last))
        first, latest, non_eye = demo._visits(MRN)
        non_eye = replace(non_eye, visit_date=today())
        self.sdk.records.get_visit_cases.return_value = [first, non_eye, latest]
        return first, latest, non_eye

    def do(self, command):
        return self.ivi.handle("queue", {**self.values, "command": command})

    def wait(self, expected="done", *, wait_reviews=True):
        self.ivi.worker.join(8)
        worker = self.ivi.lookups.worker
        if wait_reviews and worker:
            worker.join(5)
            self.assertFalse(worker.is_alive())
        status = self.ivi.status()
        self.assertFalse(status["active"])
        item = status["queue"]["items"][MRN]
        self.assertEqual(item["state"], expected, item)
        return self.ivi.library.read(MRN)

    def expire_intake(self):
        # Expire only the automatic check, keeping the clinic's dates and
        # historical coverage fixed for the small-index assertions.
        batch = self.ivi.queue.batches[GROUP]
        batch.items[MRN].checked_at -= 86400
        self.ivi.queue._save(batch, MRN)

    def reopen_expired(self, expected="done"):
        self.expire_intake()
        later = (datetime.fromisoformat(timestamp()) + timedelta(seconds=65)).isoformat()
        with patch("vghks_bot.library.timestamp", return_value=later):
            self.assertTrue(self.do("start")["active"])
            return self.wait(expected)

    def block(self, method, at=1):
        ready, proceed = Event(), Event()
        self.addCleanup(proceed.set)
        original = method._mock_wraps
        def read(*args, **kwargs):
            if method.call_count == at:
                ready.set()
                proceed.wait(6)
            return original(*args, **kwargs)
        method.side_effect = read
        return ready, proceed

    def test_latest_multi_day_va_supplies_prior_visits_even_if_department_history_is_empty(self):
        records = self.sdk.records
        first, latest, _ = demo._visits(MRN)
        tables = demo._tables(first.visit_date, latest.visit_date)
        records.get_numeric_report.side_effect = lambda case: NumericReport(case, tables)
        records.get_numeric_history.return_value = NumericHistoryReport(MRN, ())
        self.do("start")
        chart = self.wait()
        records.get_numeric_report.assert_called_once_with(latest)
        records.get_numeric_history.assert_called_once_with(MRN, NumericHistoryFilter(department="70"))
        self.assertEqual([c.args[0] for c in records.get_soap.call_args_list], [latest, first])
        self.assertEqual(len(list(all_images(chart))), 12)
        days = {d["date"]: d["acuity"] for d in chart["dates"]}
        old = next(row for row in days[first.visit_date.isoformat()] if row["eye"] == "OD")
        self.assertEqual((old["va"], old["vacc"]), ("0.3", "0.5"))
        self.assertIsNone(self.work.resources.cached_numeric(self.work, MRN, first))
        self.assertEqual(self.work.resources.case_numeric(MRN, latest).source, "cache")

    def test_history_without_eye_visits_keeps_eligible_exams_across_departments_and_visit_types(self):
        records, orders = self.sdk.records, self.sdk.orders
        day = today().isoformat()
        other = demo._visits(MRN)[-1]
        emergency = replace(other, case_type="E", case_no="1", section_name="急診")
        hospital = replace(other, case_type="A", case_no="2", section_name="住院")
        records.get_visit_cases.return_value = [other, emergency, hospital]
        rows = [ClinicalOrder(MRN, case.case_no, case.case_type, name, day, day,
                              report_ref=OrderReportRef(MRN, case.case_no, case.case_type, "1"))
                for case, name in zip((other, emergency, hospital), demo._EXAMS[:3], strict=True)]
        orders.get_order_history.return_value = [
            *rows, replace(rows[0], name="Unrelated", report_ref=replace(rows[0].report_ref, sequence_no="9")),
            replace(rows[1], execution_date="2000-01-01", report_ref=replace(rows[1].report_ref, sequence_no="2"))]
        self.do("start")
        chart = self.wait()
        self.assertEqual(len(list(all_images(chart))), 6)
        self.assertEqual({call.args[0] for call in orders.get_order_report.call_args_list}, {o.report_ref for o in rows})
        self.assertEqual(orders.get_order_report.call_count, 3)
        self.assertEqual([c.args[1].category for c in orders.get_order_history.call_args_list], ["*", "OR"])
        records.get_soap.assert_not_called()
        records.get_numeric_report.assert_not_called()
        orders.get_case_orders.assert_not_called()
        self.assertEqual(self.ivi.library.coverage(MRN)["order_scope"], ORDER_SCOPE)

    def test_empty_visit_list_still_reads_history_and_manual_checks_find_new_reports(self):
        records, orders = self.sdk.records, self.sdk.orders
        day = (today() - timedelta(days=3)).isoformat()
        records.get_visit_cases.return_value = []
        original = ClinicalOrder(MRN, "", "O", "Microsonography", day, day, pacs_ref=PacsStudyRef(MRN, "1"))
        orders.get_order_history.return_value = [original]
        self.do("start")
        self.assertEqual(len(list(all_images(self.wait()))), 2)
        self.assertEqual(orders.get_order_history.call_count, 2)
        self.clear_calls()
        recent = ClinicalOrder(MRN, "2", "E", "FAG", day, day, report_ref=OrderReportRef(MRN, "2", "E", "2"))
        orders.get_order_history.return_value = [original, recent]
        self.do("today")
        self.assertEqual(len(list(all_images(self.wait()))), 4)
        orders.get_order_history.assert_called_once()
        self.assertEqual(orders.get_order_history.call_args.kwargs["verified_cases"], [])
        orders.get_order_report.assert_called_once_with(recent.report_ref)
        self.assertEqual(orders.download_pacs_image.call_count, 2)
        self.clear_calls()
        additional = replace(original, pacs_ref=PacsStudyRef(MRN, "3"))
        orders.get_order_history.return_value = [original, recent, additional]
        self.ivi.handle("refresh", {**self.values, "start": day, "end": day})
        self.assertEqual(len(list(all_images(self.wait()))), 6)
        self.assertEqual(orders.get_order_history.call_count, 2)
        self.assertEqual(orders.download_pacs_image.call_count, 2)
        records.get_soap.assert_not_called()
        records.get_numeric_report.assert_not_called()
        orders.get_case_orders.assert_not_called()

    def test_old_coverage_rechecks_full_history_but_new_coverage_only_checks_recent_exams(self):
        day = (today() - timedelta(days=10)).isoformat()
        self.sdk.records.get_visit_cases.return_value = []
        orders = self.sdk.orders
        orders.get_order_history.return_value = [ClinicalOrder(
            MRN, "1", "E", "Microsonography", day, day, report_ref=OrderReportRef(MRN, "1", "E", "1"))]
        self.ivi.library.save_coverage(MRN, {"schema": 1, "start": "", "end": today().isoformat(), "cases": []})
        self.do("start")
        self.assertEqual(len(list(all_images(self.wait()))), 2)
        self.assertEqual([c.args[1].category for c in orders.get_order_history.call_args_list], ["*", "OR"])
        self.clear_calls()
        self.assertEqual(len(list(all_images(self.reopen_expired()))), 2)
        orders.get_order_history.assert_called_once_with(MRN, OrderHistoryFilter(lookback_days=1), verified_cases=[])
        orders.get_order_report.assert_not_called()
        orders.download_pacs_image.assert_not_called()

    def test_untied_history_image_repair_revalidates_patient_and_reuses_the_full_index(self):
        day = today().isoformat()
        self.sdk.records.get_visit_cases.return_value = []
        orders = self.sdk.orders
        orders.get_order_history.return_value = [ClinicalOrder(
            MRN, "", "O", "Microsonography", day, day, pacs_ref=PacsStudyRef(MRN, "1"))]

        def temporary_error(ref):
            if ref.uid == "1":
                raise RequestError("synthetic timeout", category="HTTP", status_code=408, retry_safe=True)
            return demo._image(ref)

        orders.download_pacs_image.side_effect = temporary_error
        self.do("start")
        self.assertEqual(len(list(all_images(self.wait("partial")))), 1)
        self.clear_calls()
        orders.download_pacs_image.side_effect = None
        with self.ivi.library.db(write=True) as db:
            db.execute("UPDATE resource_gaps SET due=1")
        with self.ivi.lock:
            self.ivi.queue.idle()
            timer = self.ivi.queue.timer
        timer.join(5)
        self.assertEqual(len(list(all_images(self.wait()))), 2)
        self.sdk.records.get_visit_cases.assert_called_once_with(MRN)
        orders.get_order_history.assert_not_called()
        orders.get_case_orders.assert_not_called()
        orders.download_pacs_image.assert_called_once()
        self.assertEqual(orders.download_pacs_image.call_args.args[0].uid, "1")
        self.assertIsNone(self.ivi.queue.gaps.earliest([MRN]))

    def test_numeric_timeout_does_not_fan_out_to_prior_visits(self):
        records = self.sdk.records
        first, latest, _ = demo._visits(MRN)
        records.get_numeric_report.side_effect = RequestError(
            "synthetic timeout", category="HTTP", status_code=408, retry_safe=True)
        self.do("start")
        chart = self.wait("partial")
        records.get_numeric_report.assert_called_once_with(latest)
        self.assertEqual([c.args[0] for c in records.get_soap.call_args_list], [latest, first])
        self.assertTrue(any(d["acuity"] for d in chart["dates"] if d["date"] == first.visit_date.isoformat()))
        self.assertIsNotNone(self.ivi.queue.gaps.earliest([MRN]))

    def test_latest_evidence_va_then_first_oct_are_available_before_the_old_visit(self):
        records, orders = self.sdk.records, self.sdk.orders
        numeric, finish_numeric = self.block(records.get_numeric_report)
        second, finish_second = self.block(orders.download_pacs_image, 2)
        self.do("start")
        self.assertTrue(numeric.wait(4), self.ivi.status())
        first = self.ivi.library.read(MRN)
        self.assertTrue(first["partial"])
        self.assertTrue(first["events"])
        self.assertFalse(any(d["acuity"] for d in first["dates"]))
        self.assertEqual(records.get_soap.call_args.args[0].visit_date, today())
        self.assertEqual(records.get_soap.call_count, 1)
        finish_numeric.set()
        self.assertTrue(second.wait(4), self.ivi.status())
        preview = self.ivi.library.read(MRN)
        self.assertTrue(preview["partial"])
        self.assertTrue(any(d["acuity"] for d in preview["dates"] if d["date"] == today().isoformat()))
        images = list(all_images(preview))
        self.assertEqual([i["exam"] for i in images], ["Microsonography"])
        self.assertTrue(self.ivi.library.blob(MRN, images[0]["asset"])[0])
        self.assertEqual(records.get_soap.call_count, 1)
        self.assertEqual(self.ivi.status()["queue"]["items"][MRN]["revision"], 3)
        self.assertTrue(all(c.args[1].lookback_days == 1 for c in orders.get_order_history.call_args_list))
        self.sdk.reviews.get_cases.assert_not_called()
        finish_second.set()
        final = self.wait()
        self.assertFalse(final["partial"])
        self.assertEqual(len(list(all_images(final))), 12)
        self.assertEqual([c.args[0].visit_date for c in records.get_soap.call_args_list],
                         [today(), demo._FIRST])
        self.sdk.reviews.get_cases.assert_called_once()
        self.assertEqual(len(final["reviews"]), 1)

    def test_new_day_on_completed_history_and_same_day_click_use_small_indexes(self):
        yesterday = today() - timedelta(days=1)
        visits = demo._visits(MRN)
        self.sdk.records.get_visit_cases.return_value = [visits[0], visits[2]]
        with (patch("vghks_bot.retina_queue.default_period", return_value={
                "start": "2020-01-01", "end": yesterday.isoformat()}),
              patch("vghks_bot.retina_download.clinic.today", return_value=yesterday)):
            self.do("start")
            self.assertEqual(len(list(all_images(self.wait()))), 6)
        self.clear_calls()
        # A new visit may shift the row index of every older visit.
        self.sdk.records.get_visit_cases.return_value = [replace(visits[0], index=5), *visits[1:]]
        self.do("start")
        self.assertEqual(len(list(all_images(self.wait()))), 12)
        records, orders = self.sdk.records, self.sdk.orders
        records.get_soap.assert_called_once_with(visits[1])
        records.get_numeric_report.assert_called_once_with(visits[1])
        records.get_numeric_history.assert_not_called()
        records.get_surgery_history.assert_not_called()
        orders.get_case_orders.assert_called_once_with(visits[1])
        self.assertEqual(orders.get_order_history.call_count, 1)
        self.assertEqual(orders.get_order_history.call_args.args[1].lookback_days, 1)
        self.assertEqual(orders.download_pacs_image.call_count, 6)
        self.clear_calls()
        self.assertFalse(self.do("select")["active"])
        self.assertTrue(self.do("today")["active"])
        self.wait()
        orders.download_pacs_image.assert_not_called()
        orders.get_case_orders.assert_called_once_with(visits[1])

    def test_new_visit_also_finds_exams_executed_between_visits(self):
        first, latest, other = demo._visits(MRN)
        last_check = today() - timedelta(days=6)
        exam = (today() - timedelta(days=3)).isoformat()
        self.sdk.records.get_visit_cases.return_value = [first, other]
        with (patch("vghks_bot.retina_queue.default_period", return_value={
                "start": "2020-01-01", "end": last_check.isoformat()}),
              patch("vghks_bot.retina_download.clinic.today", return_value=last_check)):
            self.do("start")
            self.wait()
        self.clear_calls()
        self.sdk.records.get_visit_cases.return_value = [first, latest, other]
        self.sdk.records.get_numeric_history.return_value = NumericHistoryReport(
            MRN, (NumericTable("Va", ("日期", "OD", "OS"), ((exam, "0.65", "0.7"),)),))
        self.sdk.orders.get_order_history.return_value = [
            replace(demo._orders(first)[0], execution_date=exam), *demo._orders(latest)]
        self.do("start")
        chart = self.wait()
        day = next(d for d in chart["dates"] if d["date"] == exam)
        self.assertEqual(day["acuity"][0]["va"], "0.65")
        self.assertEqual(len(day["reports"][0]["images"]), 2)
        self.sdk.records.get_numeric_history.assert_called_once_with(
            MRN, NumericHistoryFilter(department="70", lookback_days=6))
        self.sdk.orders.get_order_history.assert_called_once_with(
            MRN, OrderHistoryFilter(lookback_days=6), verified_cases=[first, latest, other])
        self.sdk.orders.get_case_orders.assert_called_once_with(latest)
        self.sdk.records.get_soap.assert_called_once_with(latest)
        self.sdk.records.get_numeric_report.assert_called_once_with(latest)
        self.assertEqual(self.sdk.orders.download_pacs_image.call_count, 6)

    def test_latest_shortcut_during_an_initial_load_preserves_backfill_and_fetches_images_once(self):
        ready, release = self.block(self.sdk.records.get_numeric_report)
        self.do("start")
        self.assertTrue(ready.wait(3))
        state = self.do("today")
        self.assertTrue(state["queue"]["items"][MRN]["today_first"])
        release.set()
        chart = self.wait()
        self.assertEqual(len(list(all_images(chart))), 12)
        self.assertFalse(chart["partial"])
        self.assertEqual(self.sdk.orders.download_pacs_image.call_count, 12)
        self.assertEqual(sum(c.args[1].lookback_days == 1
                             for c in self.sdk.orders.get_order_history.call_args_list), 1)
        self.assertEqual(self.sdk.orders.get_case_orders.call_count, 2)
        self.assertEqual(self.sdk.records.get_numeric_report.call_count, 2)
        self.assertEqual(self.sdk.records.get_soap.call_count, 2)
        self.assertFalse(self.ivi.status()["queue"]["items"][MRN]["today_first"])

    def test_short_manual_retry_keeps_complete_history_for_next_clinic_visit(self):
        self.do("start")
        self.wait()
        original = self.ivi.library.coverage(MRN)
        day = today().isoformat()
        self.ivi.handle("refresh", {**self.values, "start": day, "end": day})
        chart = self.wait()
        self.assertEqual(len(list(all_images(chart))), 12)
        self.assertEqual(self.ivi.library.coverage(MRN), original)
        self.clear_calls()
        self.assertFalse(self.do("select")["active"])
        self.sdk.records.get_visit_cases.assert_not_called()
        self.expire_intake()
        self.do("select")
        self.wait()
        self.sdk.records.get_numeric_history.assert_not_called()
        self.sdk.records.get_surgery_history.assert_not_called()
        self.assertEqual(self.sdk.orders.get_order_history.call_args.args[1].lookback_days, 1)

    def test_changed_past_visit_schedules_historical_backfill(self):
        self.do("start")
        self.wait()
        self.clear_calls()
        old, current, other = demo._visits(MRN)
        corrected = replace(old, detail_params={"dbSource": "updated"})
        self.sdk.records.get_visit_cases.return_value = [corrected, current, other]
        self.expire_intake()
        self.do("select")
        self.wait()
        self.sdk.records.get_soap.assert_any_call(corrected)
        self.sdk.records.get_numeric_report.assert_any_call(corrected)
        self.sdk.orders.get_case_orders.assert_any_call(corrected)

    def test_same_day_latest_refresh_reuses_fresh_note_and_va_but_finds_extra_photo(self):
        self.do("start")
        chart = self.wait()
        self.clear_calls()
        def expanded(ref):
            study = demo._study(ref)
            if ref.request_no == "5":
                return replace(study, images=(*study.images, replace(study.images[0], uid="3")))
            return study
        orders = self.sdk.orders
        orders.get_pacs_study.side_effect = expanded
        orders.download_pacs_image.return_value = BinaryAsset(demo._JPEG + b"\xfa\xff\xd9", "image/jpeg")
        self.do("today")
        new = self.wait()
        self.assertEqual(len(list(all_images(new))), 13)
        self.assertEqual(new["events"], chart["events"])
        self.assertEqual([d["acuity"] for d in new["dates"]], [d["acuity"] for d in chart["dates"]])
        self.assertFalse(new["partial"])
        self.assertEqual(orders.download_pacs_image.call_count, 1)
        self.assertEqual(orders.download_pacs_image.call_args.args[0].uid, "3")
        self.assertEqual(orders.get_order_history.call_args.args[1].lookback_days, 1)
        self.sdk.records.get_numeric_report.assert_not_called()
        self.sdk.records.get_numeric_history.assert_not_called()
        self.sdk.records.get_soap.assert_not_called()
        self.sdk.records.get_surgery_history.assert_not_called()
        self.sdk.reviews.get_cases.assert_not_called()

    def test_manual_refresh_reuses_corrected_historical_note_and_discovers_delayed_results(self):
        first, latest, other = self.earlier_visits(75)
        self.do("start")
        base = self.wait()
        self.assertEqual(len(list(all_images(base))), 12)
        self.clear_calls()
        records, orders = self.sdk.records, self.sdk.orders
        day = latest.visit_date.isoformat()
        later = latest.visit_date + timedelta(days=4)
        earlier_order_result = (later + timedelta(days=1)).isoformat()
        # An explicit correction in chart review updates the shared patient record.
        with patch.object(self.work.gateway.connection.records, "get_soap",
                          return_value=SoapRecord(latest, ("updated visit note",))) as read_note:
            self.work.resources.soap(MRN, latest, force=True)
            read_note.assert_called_once_with(latest)
        records.get_numeric_history.return_value = NumericHistoryReport(MRN, (
            NumericTable("Va", ("日期", "OD", "OS"), (
                (first.visit_date.isoformat(), "0.01", "0.01"),  # outside the supplemental period
                (day, "0.8", "0.9"), (later.isoformat(), "0.65", "0.7"))),))
        updated = demo._orders(latest)
        updated[0] = replace(updated[0], execution_date=f"{later.year - 1911}/{later:%m/%d} 09:00")
        orders.get_case_orders.return_value = updated
        cross_visit = replace(demo._orders(first)[0], execution_date=earlier_order_result)
        orders.get_order_history.return_value = [cross_visit, *updated, *demo._orders(other)]
        def expanded(ref):
            study = demo._study(ref)
            if ref.request_no == "5":
                return replace(study, images=(*study.images, replace(study.images[0], uid="3")))
            return study
        orders.get_pacs_study.side_effect = expanded
        orders.download_pacs_image.return_value = BinaryAsset(demo._JPEG + b"\xfa\xff\xd9", "image/jpeg")
        self.do("today")
        chart = self.wait()
        self.assertFalse(chart["partial"])
        self.assertIn("updated visit note", chart["soap"]["text"])
        dates = {row["date"]: row for row in chart["dates"]}
        def va(date):
            return next(a["va"] for a in dates[date]["acuity"] if a["eye"] == "OD")
        self.assertEqual(va(day), "0.5")  # Ignore older rows returned outside the requested dates.
        self.assertEqual(va(later.isoformat()), "0.65")
        self.assertEqual(va(first.visit_date.isoformat()), "0.3")
        self.assertEqual(len(dates[later.isoformat()]["reports"][0]["images"]), 3)
        self.assertEqual(len(dates[earlier_order_result]["reports"][0]["images"]), 2)
        # The other department's three matching exams also belong to this patient.
        self.assertEqual(len(dates[today().isoformat()]["reports"]), 3)
        self.assertEqual(len(list(all_images(chart))), 19)
        self.assertEqual(orders.download_pacs_image.call_count, 7)
        self.assertTrue(any(call.args[0].uid == "3" for call in orders.download_pacs_image.call_args_list))
        records.get_soap.assert_not_called()
        records.get_numeric_report.assert_not_called()
        orders.get_case_orders.assert_called_once_with(latest)
        records.get_numeric_history.assert_called_once_with(MRN, NumericHistoryFilter(lookback_days=75, department="70"))
        orders.get_order_history.assert_called_once_with(
            MRN, OrderHistoryFilter(lookback_days=76), verified_cases=[first, other, latest])
        records.get_surgery_history.assert_not_called()
        self.sdk.reviews.get_cases.assert_not_called()

    def test_auto_recheck_after_previous_visit_reuses_case_and_reads_later_executions(self):
        _, latest, _ = self.earlier_visits(8)
        self.do("start")
        self.wait()
        self.clear_calls()
        records, orders = self.sdk.records, self.sdk.orders
        when = latest.visit_date + timedelta(days=2)
        updated = demo._orders(latest)
        updated[0] = replace(updated[0], execution_date=when.isoformat())
        orders.get_case_orders.return_value = updated
        orders.get_order_history.return_value = updated
        self.assertFalse(self.do("start")["active"])
        records.get_visit_cases.assert_not_called()
        chart = self.reopen_expired()
        day = next(d for d in chart["dates"] if d["date"] == when.isoformat())
        self.assertEqual(len(day["reports"][0]["images"]), 2)
        records.get_soap.assert_not_called()
        records.get_numeric_report.assert_not_called()
        records.get_numeric_history.assert_called_once_with(MRN, NumericHistoryFilter(lookback_days=8, department="70"))
        orders.get_order_history.assert_called_once()
        self.assertEqual(orders.get_order_history.call_args.args[1].lookback_days, 9)
        orders.get_case_orders.assert_called_once_with(latest)
        orders.get_order_report.assert_called_once_with(updated[0].report_ref)
        orders.get_pacs_study.assert_called_once()
        orders.download_pacs_image.assert_not_called()
        records.get_surgery_history.assert_not_called()

    def test_automatic_check_reuses_unchanged_historical_reports_manual_check_finds_new_image(self):
        self.earlier_visits(10)
        self.do("start")
        baseline = self.wait()
        self.clear_calls()
        orders = self.sdk.orders
        self.reopen_expired()
        orders.get_case_orders.assert_called_once()
        orders.get_order_history.assert_called_once()
        orders.get_order_report.assert_not_called()
        orders.get_pacs_study.assert_not_called()
        orders.download_pacs_image.assert_not_called()

        def appended(ref):
            study = demo._study(ref)
            if ref.request_no == "5":
                return replace(study, images=(*study.images, replace(study.images[0], uid="3")))
            return study

        orders.get_pacs_study.side_effect = appended
        orders.download_pacs_image.return_value = BinaryAsset(demo._JPEG + b"\xfa\xff\xd9", "image/jpeg")
        self.do("today")
        updated = self.wait()
        self.assertEqual(len(list(all_images(updated))), len(list(all_images(baseline))) + 1)
        orders.download_pacs_image.assert_called_once()
        self.sdk.records.get_soap.assert_not_called()
        self.sdk.records.get_numeric_report.assert_not_called()

    def test_latest_visit_outside_default_period_still_reads_case_with_bounded_supplements(self):
        _, latest, _ = self.earlier_visits(4300)
        self.do("start")
        self.wait()
        # Historical IVI evidence already includes the most recent SOAP, even
        # outside the image window. Its single-visit VA has not yet been read.
        self.sdk.records.get_soap.assert_any_call(latest)
        self.sdk.records.get_numeric_report.assert_not_called()
        self.clear_calls()
        self.do("today")
        chart = self.wait()
        self.assertEqual(len(list(all_images(chart))), 6)
        self.sdk.records.get_soap.assert_not_called()
        self.sdk.records.get_numeric_report.assert_called_once_with(latest)
        self.sdk.orders.get_case_orders.assert_called_once_with(latest)
        self.sdk.records.get_numeric_history.assert_called_once_with(MRN, NumericHistoryFilter(department="70"))
        self.sdk.orders.get_order_history.assert_called_once()
        self.assertEqual(self.sdk.orders.get_order_history.call_args.args[1], OrderHistoryFilter())

    def test_expired_same_day_note_and_va_are_rechecked_while_history_is_reused(self):
        _, latest, _ = demo._visits(MRN)
        self.do("start")
        self.wait()
        self.clear_calls()
        later = (datetime.fromisoformat(timestamp()) + timedelta(seconds=65)).isoformat()
        with patch("vghks_bot.library.timestamp", return_value=later):
            self.assertFalse(self.do("start")["active"])
            self.sdk.records.get_visit_cases.assert_not_called()
            self.do("today")
            self.wait()
        self.sdk.records.get_soap.assert_called_once_with(latest)
        self.sdk.records.get_numeric_report.assert_called_once_with(latest)
        self.sdk.records.get_numeric_history.assert_not_called()
        self.sdk.orders.get_case_orders.assert_called_once_with(latest)
        self.sdk.orders.download_pacs_image.assert_not_called()
        self.sdk.records.get_surgery_history.assert_not_called()

    def test_next_calendar_day_keeps_note_and_va_saved_during_the_visit(self):
        _, latest, _ = demo._visits(MRN)
        self.do("start")
        self.wait()
        self.clear_calls()
        tomorrow = today() + timedelta(days=1)
        for module in ("library", "retina_case", "retina_download.clinic", "retina_download.orders"):
            self.enterContext(patch(f"vghks_bot.{module}.today", return_value=tomorrow))
        self.do("start")
        self.wait()
        self.sdk.records.get_soap.assert_not_called()
        self.sdk.records.get_numeric_report.assert_not_called()
        self.sdk.records.get_numeric_history.assert_called_once_with(
            MRN, NumericHistoryFilter(lookback_days=1, department="70"))
        self.sdk.orders.get_case_orders.assert_called_once_with(latest)
        self.sdk.orders.download_pacs_image.assert_not_called()

    def test_partial_history_recheck_reuses_old_encounter_but_checks_later_results(self):
        _, latest, _ = self.earlier_visits(1)
        records = self.sdk.records
        records.get_numeric_history.side_effect = ValueError("HISTORY_UNAVAILABLE")
        self.do("start")
        self.wait("partial")
        self.clear_calls()
        records.get_numeric_history.side_effect = None
        with patch("vghks_bot.retina_queue.time", return_value=time() + 65):
            self.do("start")
            self.wait("partial")
        self.assertTrue(self.ivi.status()["queue"]["items"][MRN]["history_partial"])
        records.get_soap.assert_not_called()
        records.get_numeric_report.assert_not_called()
        records.get_numeric_history.assert_called_once_with(MRN, NumericHistoryFilter(lookback_days=1, department="70"))
        self.sdk.orders.get_case_orders.assert_called_once_with(latest)
        self.sdk.orders.download_pacs_image.assert_not_called()

    def test_idle_repair_only_retries_the_missing_history_and_rechecks_patient(self):
        from vghks_bot.performance import overview

        self.earlier_visits(1)
        records = self.sdk.records
        records.get_numeric_history.side_effect = ValueError("HISTORY_UNAVAILABLE")
        self.do("start")
        self.wait("partial")
        self.clear_calls()
        records.get_numeric_history.side_effect = None
        queue = self.ivi.queue
        self.assertIsNotNone(queue.timer)
        self.do("pause")
        self.assertIsNone(queue.timer)
        with self.ivi.library.db(write=True) as db:
            db.execute("UPDATE resource_gaps SET due=1")
        self.do("resume")
        timer = queue.timer
        self.assertIsNotNone(timer)
        timer.join(5)
        view = self.wait()
        self.assertFalse(view["partial"])
        records.get_visit_cases.assert_called_once()
        records.get_soap.assert_not_called()
        records.get_numeric_report.assert_not_called()
        records.get_numeric_history.assert_called_once_with(MRN, NumericHistoryFilter(lookback_days="all", department="70"))
        self.sdk.orders.get_case_orders.assert_not_called()
        self.sdk.orders.download_pacs_image.assert_not_called()
        self.assertIsNone(queue.gaps.earliest([MRN]))
        metrics = overview(self.work)
        self.assertEqual(metrics["counts"]["repairs"], 1)
        self.assertTrue({"first_va", "first_oct", "first_ivi", "retina_write"} <= metrics["timings"].keys())
        self.assertNotIn(MRN, str(metrics))

    def test_retry_one_pacs_attachment_keeps_siblings_and_requires_no_new_history(self):
        self.earlier_visits(2)
        failed = None

        def fail_temporarily(ref):
            nonlocal failed
            if failed is None:
                failed = ref
            if failed == ref:
                raise RequestError("synthetic timeout", category="HTTP", status_code=408, retry_safe=True)
            return demo._image(ref)

        self.sdk.orders.download_pacs_image.side_effect = fail_temporarily
        self.do("start")
        before = self.wait("partial")
        self.clear_calls()
        self.sdk.orders.download_pacs_image.side_effect = None
        with self.ivi.library.db(write=True) as db:
            db.execute("UPDATE resource_gaps SET due=1")
        with self.ivi.lock:
            self.ivi.queue.idle()
            timer = self.ivi.queue.timer
        timer.join(5)
        after = self.wait()
        self.assertEqual(len(list(all_images(before))) + 1, len(list(all_images(after))))
        self.sdk.orders.download_pacs_image.assert_called_once_with(failed)
        self.sdk.records.get_soap.assert_not_called()
        self.sdk.records.get_numeric_history.assert_not_called()
        self.assertIsNone(self.ivi.queue.gaps.earliest([MRN]))

    def test_older_latest_priority_during_backfill_needs_only_one_numeric_history(self):
        first, latest, _ = self.earlier_visits(14)
        ready, release = self.block(self.sdk.records.get_surgery_history)
        self.do("start")
        self.assertTrue(ready.wait(3))
        state = self.do("today")
        self.assertTrue(state["queue"]["items"][MRN]["today_first"])
        release.set()
        chart = self.wait()
        self.assertEqual(len(list(all_images(chart))), 12)
        self.sdk.records.get_numeric_history.assert_called_once_with(MRN, NumericHistoryFilter(department="70"))
        self.assertEqual([call.args[0] for call in self.sdk.orders.get_case_orders.call_args_list], [latest, first])
        self.assertEqual(self.sdk.orders.download_pacs_image.call_count, 12)
        self.assertFalse(chart["partial"])

    def test_manual_open_joins_idle_approval_lookup_and_preserves_version(self):
        ready, release = self.block(self.sdk.reviews.get_cases)
        self.do("start")
        chart = self.wait(wait_reviews=False)
        self.assertTrue(ready.wait(3), self.ivi.lookups.results)
        for _ in range(2):
            reply = self.ivi.handle("reviews", self.values)
            self.assertEqual(reply["state"], "loading")
        self.assertEqual(self.ivi.handle("reviews_status", self.values)["state"], "loading")
        worker = self.ivi.lookups.worker
        release.set()
        worker.join(5)
        result = self.ivi.handle("reviews_status", self.values)
        self.assertEqual(result["state"], "done")
        self.assertEqual(len(result["reviews"]), 1)
        self.assertTrue(result["reviews"][0]["id"])
        self.assertEqual(self.ivi.handle("reviews", self.values), result)
        self.sdk.reviews.get_cases.assert_called_once()
        self.connect.assert_called_once()
        new = self.ivi.library.read(MRN)
        self.assertEqual(new["version"], chart["version"])
        self.assertEqual(new["reviews"], result["reviews"])
        self.do("today")
        self.assertEqual(self.wait()["reviews"], result["reviews"])
        self.sdk.reviews.get_cases.assert_called_once()

    def test_no_lookup_on_removed_patient_or_offline_and_discard_late_response(self):
        with self.assertRaises(ValueError):
            self.ivi.handle("reviews", {**self.values, "mrn": "000777"})
        with patch.object(self.work, "offline_mode", True), self.assertRaises(ValueError):
            self.ivi.handle("reviews", self.values)
        self.sdk.reviews.get_cases.assert_not_called()
        ready, release = self.block(self.sdk.reviews.get_cases)
        self.ivi.handle("reviews", self.values)
        self.assertTrue(ready.wait(3))
        self.work.analysis.store.save_document("analysis_cohorts", {"id": GROUP, "members": []})
        worker = self.ivi.lookups.worker
        release.set()
        worker.join(4)
        self.assertFalse(self.ivi.library.reviews(MRN))
