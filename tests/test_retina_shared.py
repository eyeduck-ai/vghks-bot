"""Integrated IVI refresh, with isolated in-memory SDKs and real account databases."""
import tempfile
import unittest
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import retina_demo as demo
from vghks_sdk.models import NumericHistoryFilter, SoapRecord

from vghks_bot.analysis_fetch import clean
from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.retina_download.portal import SkipPatient
from vghks_bot.review import case_key
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings, timestamp, today


class LiveReuseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = BotApplication(Settings(), Path(tmp.name), BotSyntheticSDK)
        self.addCleanup(self.app.close)
        self.work = self.sign_in("IVITEST")
        self.store, self.resources = self.work.analysis.store, self.work.resources
        self.mrn = "900001"
        self.visits = demo._visits(self.mrn)
        self.first, self.follow, _ = self.visits
        self.sdk = self.enterContext(demo.connect(None, SimpleNamespace(mrns=[self.mrn])))
        self.main = self.work.gateway.connection
        for name in ("get_visit_cases", "get_numeric_report", "get_soap"):
            setattr(self.main.records, name, Mock(wraps=getattr(self.sdk.records, name)))
        for service in (self.sdk.orders, self.sdk.records):
            for name, operation in vars(service).items():
                setattr(service, name, Mock(wraps=operation))
        self.enterContext(patch("vghks_bot.retina_workbench.connect", return_value=nullcontext(self.sdk)))

    def sign_in(self, username):
        account = self.app.login({"username": username, "password": "synthetic"})["account"]
        return self.app.workspace(account["id"])

    def refresh(self, period=None):
        self.work.retina.refresh(self.mrn, period, {"mrn": self.mrn, "name": "COHORT_ONLY"})
        chart = self.work.retina.library.read(self.mrn)
        self.assertFalse(chart["issues"])
        self.assertNotIn("COHORT_ONLY", str(chart))
        return chart

    def test_first_cohort_intake_reuses_main_app_history_saved_over_a_minute_ago(self):
        self.enterContext(patch.object(demo, "_FIRST", today() - timedelta(days=35)))
        self.enterContext(patch.object(demo, "_FOLLOWUP", today() - timedelta(days=7)))
        self.resources.visits(self.mrn)
        for case in demo._visits(self.mrn)[:2]:
            self.resources.soap(self.mrn, case)
            self.resources.case_numeric(self.mrn, case)
        group = "f" * 32
        self.store.save_document("analysis_cohorts", {"id": group, "members": [{"mrn": self.mrn}]})
        later = (datetime.fromisoformat(timestamp()) + timedelta(seconds=65)).isoformat()
        ivi = self.work.retina
        with patch("vghks_bot.library.timestamp", return_value=later):
            ivi.handle("queue", {"cohort": group, "command": "start"})
            ivi.worker.join(8)
        self.assertFalse(ivi.status()["active"])
        self.assertEqual(ivi.status()["queue"]["items"][self.mrn]["state"], "done")
        self.sdk.records.get_visit_cases.assert_called_once_with(self.mrn)
        self.sdk.records.get_soap.assert_not_called()
        self.sdk.records.get_numeric_report.assert_not_called()
        self.sdk.records.get_numeric_history.assert_called_once_with(self.mrn, NumericHistoryFilter(department="70"))
        self.assertEqual(self.main.records.get_soap.call_count, 2)
        self.assertEqual(self.main.records.get_numeric_report.call_count, 2)
        self.assertIn("IVI-V", ivi.library.read(self.mrn)["soap"]["text"])

    def test_ivi_verified_visits_supply_main_session_without_skipping_next_access_check(self):
        self.refresh()
        self.main.records.get_visit_cases.assert_not_called()
        self.assertEqual(self.resources.visits(self.mrn).source, "cache")
        self.assertEqual(self.work.review.cases(self.mrn)[0], self.visits)
        self.main.records.get_visit_cases.assert_not_called()
        self.refresh()
        self.assertEqual(self.sdk.records.get_visit_cases.call_count, 2)

    def test_main_and_ivi_reuse_both_ways_but_only_after_authorization(self):
        self.resources.visits(self.mrn)
        self.resources.soap(self.mrn, self.first)
        self.resources.case_numeric(self.mrn, self.first)
        case_key_main = "orders-case:" + digest(self.first.identity)
        self.store.save_step(self.mrn, case_key_main, "order_index", clean(demo._orders(self.first)), "IVITEST")
        self.store.save_step(self.mrn, "numeric-history", "numeric", {"mrn": self.mrn, "tables": []}, "IVITEST")
        self.refresh()
        self.sdk.records.get_soap.assert_called_once_with(self.follow)
        self.sdk.records.get_numeric_report.assert_called_once_with(self.follow)
        self.sdk.orders.get_case_orders.assert_called_once_with(self.follow)
        # Department 70 and all-department indexes are different queries.
        self.assertEqual(self.sdk.records.get_numeric_history.call_args.args[1].department, "70")
        self.assertEqual(self.store.step(self.mrn, "numeric-history")["payload"]["tables"], [])
        self.assertEqual(self.resources.soap(self.mrn, self.follow).source, "cache")
        self.assertEqual(self.resources.case_numeric(self.mrn, self.follow).source, "cache")
        self.assertEqual(self.main.records.get_soap.call_count, 1)
        self.assertEqual(self.main.records.get_numeric_report.call_count, 1)
        self.assertEqual(self.work.store.library.get_record(case_key(self.follow))["name"], "COHORT_ONLY")
        self.assertEqual(self.store.step(self.mrn, "orders-case:" + digest(self.follow.identity))["payload"],
                         clean(demo._orders(self.follow)))
        self.sdk.records.get_visit_cases.side_effect = SkipPatient
        with self.assertRaises(SkipPatient):
            self.work.retina.refresh(self.mrn, None)
        other = self.sign_in("OTHERTEST")
        self.assertIsNone(other.store.library.get_record(case_key(self.follow)))
        self.assertIsNone(other.resources.cached_numeric(other, self.mrn, self.follow))
        self.assertIsNone(other.analysis.store.step(self.mrn, case_key_main))

    def test_manual_range_rechecks_order_history_but_only_downloads_new_resources(self):
        day = self.follow.visit_date.isoformat()
        self.refresh((day, day))
        self.assertEqual(self.sdk.orders.download_pacs_image.call_count, 6)
        self.refresh()
        self.assertEqual(self.sdk.orders.download_pacs_image.call_count, 12)
        self.assertEqual(self.sdk.records.get_soap.call_count, 2)
        self.assertEqual(self.sdk.records.get_numeric_report.call_count, 2)
        self.assertEqual(self.sdk.orders.get_order_history.call_count, 4)
        self.assertEqual(self.sdk.orders.get_case_orders.call_count, 2)
        for service in (self.sdk.orders, self.sdk.records):
            for operation in vars(service).values():
                operation.reset_mock()
        self.refresh()
        self.sdk.records.get_visit_cases.assert_called_once_with(self.mrn)
        self.assertEqual([c.args[1].category for c in self.sdk.orders.get_order_history.call_args_list], ["*", "OR"])
        for service in (self.sdk.orders, self.sdk.records):
            for name, operation in vars(service).items():
                if name not in {"get_visit_cases", "get_order_history"}:
                    operation.assert_not_called()

    def test_newer_shared_note_wins_and_partial_or_changed_indexes_are_not_reused(self):
        self.refresh()
        self.main.records.get_soap.return_value = SoapRecord(self.follow, ("CORRECTED NOTE",))
        self.resources.soap(self.mrn, self.follow, force=True)
        key = "orders-case:" + digest(self.follow.identity)
        self.store.save_step(self.mrn, key, "order_index", [], "IVITEST", assessment={"complete": False})
        self.sdk.orders.get_case_orders.reset_mock()
        chart = self.refresh()
        self.assertIn("CORRECTED NOTE", chart["soap"]["text"])
        self.sdk.orders.get_case_orders.assert_called_once_with(self.follow)
        self.sdk.records.get_visit_cases.return_value = [
            self.first, replace(self.follow, detail_params={"dbSource": "changed"}), self.visits[-1]]
        self.refresh()
        self.assertEqual(self.sdk.orders.get_case_orders.call_count, 2)
        self.assertEqual(self.sdk.records.get_soap.call_count, 3)
        self.assertEqual(self.sdk.records.get_numeric_report.call_count, 3)
        self.assertEqual(self.sdk.orders.get_order_history.call_count, 6)
