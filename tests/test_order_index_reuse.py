"""Cross-tool reuse through the actual account database and synthetic order SDK."""
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from test_cataract_order_scope import MRN, MixedOrdersSDK
from vghks_sdk import AuthorizationError, RequestError
from vghks_sdk.models import OrderHistoryFilter

from vghks_bot.analysis_fetch import clean, order_identity
from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.order_indexes import OrderIndexes, history_selector
from vghks_bot.review import case_key
from vghks_bot.settings import Settings, timestamp, today


class OrderReuseTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.app = BotApplication(Settings(), Path(temp), MixedOrdersSDK)
        self.addCleanup(self.app.close)
        self.account = self.app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = self.app.workspace(self.account)
        self.history = self.work.review.history
        self.store = self.work.analysis.store
        self.queries = self.work.gateway.connection.orders
        self.cohort = self.work.analysis.save_cohort({"source": "manual", "account_id": self.account,
                                                     "name": "Synthetic orders", "mrns": MRN})
        MixedOrdersSDK.calls = []
        MixedOrdersSDK.fail_history = MixedOrdersSDK.no_eye = MixedOrdersSDK.wrong_case = False
        MixedOrdersSDK.fail_case = ""

    def analyze(self, *, force=False, status="completed"):
        run_id = self.work.analysis.start({"cohort_id": self.cohort["id"], "modules": ["cataract"],
                                           "mrn": MRN, "force": force})["run_ids"][0]
        self.assertTrue(self.work.idle.wait(12))
        run = self.store.document("analysis_runs", run_id)
        self.assertEqual(run["status"], status, run["issues"])
        self.assertEqual(run["counts"]["patients_done"], 1)

    def review(self, *, force=False):
        return self.history.execute({"resource": "orders", "mrn": MRN, "force": force})

    @staticmethod
    def requests():
        return [(c[1], c[-1]) for c in MixedOrdersSDK.calls if c[1] in {"orders-history", "case-orders"}]

    def test_analysis_then_review_only_adds_other_category_and_non_eye_history(self):
        self.analyze()
        self.assertEqual(self.requests(), [("orders-history", "*"), ("case-orders", "LEGACY")])
        MixedOrdersSDK.calls.clear()
        self.assertEqual(self.review()["status"], "ready")
        self.assertEqual(self.requests(), [("orders-history", "OR"), ("case-orders", "OLD_DERM")])
        MixedOrdersSDK.calls.clear()
        self.assertTrue(self.review()["cached"])
        self.assertEqual(self.requests(), [])
        self.assertFalse(self.review(force=True)["cached"])
        self.assertCountEqual(self.requests(), [("orders-history", "*"), ("orders-history", "OR"),
                                               ("case-orders", "LEGACY"), ("case-orders", "OLD_DERM")])

    def test_review_repairs_only_failed_query_after_other_categories_and_cases(self):
        calls = []
        original = self.queries.get_order_history

        def query(mrn, filters, **kwargs):
            calls.append(filters.category)
            if len(calls) == 1:
                raise RequestError("synthetic", status_code=408, category="HTTP", retry_safe=True)
            return original(mrn, filters, **kwargs)

        with patch.object(self.queries, "get_order_history", side_effect=query):
            self.assertEqual(self.review(force=True)["status"], "ready")
        self.assertEqual(calls, ["*", "OR", "*"])
        self.assertEqual(self.requests()[-1], ("orders-history", "*"))
        self.assertEqual(self.requests().count(("case-orders", "LEGACY")), 1)
        self.assertTrue(self.review()["cached"])

    def test_forced_analysis_recovers_one_index_without_replaying_completed_queries(self):
        original = self.queries.get_order_history
        attempts = []

        def query(mrn, filters, **kwargs):
            attempts.append(filters.category)
            if len(attempts) == 1:
                raise RequestError("synthetic", status_code=408, category="HTTP", retry_safe=True)
            return original(mrn, filters, **kwargs)

        with patch.object(self.queries, "get_order_history", side_effect=query):
            self.analyze(force=True)
        self.assertEqual(attempts, ["*", "*"])
        self.assertEqual(self.requests(), [("orders-history", "*"), ("case-orders", "LEGACY")])
        self.assertEqual(sum(c[1] == "numeric-history" for c in MixedOrdersSDK.calls), 1)
        self.assertEqual([c[-1] for c in MixedOrdersSDK.calls if c[1] == "soap"], ["EMPTY", "ONE"])

    def test_failed_history_never_fans_out_into_each_recent_visit(self):
        for error, attempts in ((RequestError("synthetic", status_code=408, category="HTTP", retry_safe=True), 2),
                                (AuthorizationError("synthetic"), 1)):
            with self.subTest(error=type(error)), patch.object(
                    self.queries, "get_order_history", side_effect=error) as history:
                MixedOrdersSDK.calls.clear()
                self.analyze(force=True, status="partial")
                self.assertEqual(history.call_count, attempts)
                self.assertEqual(self.requests(), [("case-orders", "LEGACY")])
                self.assertFalse(self.work.analysis.cataract_status({"mrn": MRN, "cohort_id": self.cohort["id"],
                                                                     "module": "cataract"})["ready"])

    def test_identical_visit_revalidation_does_not_invalidate_review_orders_in_analysis(self):
        self.assertEqual(self.review()["status"], "ready")
        step = self.store.step(MRN, "orders-history:*")
        self.work.resources.visits(MRN, force=True)
        self.assertLess(step["saved_at"], self.store.step(MRN, "visits")["saved_at"])
        MixedOrdersSDK.calls.clear()
        self.analyze()
        self.assertEqual(self.requests(), [])
        self.assertEqual(self.store.step(MRN, "orders-history:*")["saved_at"], step["saved_at"])

    def test_selector_change_requeries_affected_encounter_and_category_but_not_others(self):
        self.review()
        cases = self.work.review.cases(MRN)[0]
        legacy = next(c for c in cases if c.case_no == "LEGACY")
        changed = replace(legacy, detail_params={"dbSource": "archive"})
        amended = [changed if c == legacy else c for c in cases]
        self.assertNotEqual(history_selector(amended), history_selector(cases))
        self.assertEqual(history_selector(amended), history_selector(
            [replace(c, detail_params={**(c.detail_params or {}), "hid": "synthetic"}) for c in reversed(amended)]))
        with patch.object(self.work.gateway.connection.records, "get_visit_cases", return_value=amended):
            self.work.resources.visits(MRN, force=True)
        MixedOrdersSDK.calls.clear()
        self.assertFalse(self.history.execute({"mrn": MRN, "resource": "case_orders",
                                               "reference": case_key(changed)})["cached"])
        self.assertFalse(self.review()["cached"])
        self.assertEqual(self.requests(), [("case-orders", "LEGACY"), ("orders-history", "*"), ("orders-history", "OR")])
        self.assertNotIn("synthetic", str(self.store.step(MRN, "orders-case:" + digest(changed.identity))["assessment"]))

    def test_concurrent_review_and_analysis_share_a_single_full_query(self):
        cases = self.work.review.cases(MRN)[0]
        indexes = OrderIndexes(self.work, MRN, cases)
        entered, release = threading.Event(), threading.Event()
        original = self.queries.get_order_history

        def blocked(mrn, filters, **kwargs):
            if filters.category == "*":
                self.assertEqual(filters, OrderHistoryFilter(lookback_days="all", category="*"))
                entered.set()
                self.assertTrue(release.wait(6))
            return original(mrn, filters, **kwargs)

        with patch.object(self.queries, "get_order_history", side_effect=blocked), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.review)
            try:
                self.assertTrue(entered.wait(3))
                second = pool.submit(indexes.acquire, category="*")
                until = time.monotonic() + 3
                while time.monotonic() < until:
                    with self.work.resources.condition:
                        if any(len(f.subscribers) == 2 for f in self.work.resources.flights.values()):
                            break
                    time.sleep(.01)
            finally:
                release.set()
            self.assertEqual(first.result()["status"], "ready")
            self.assertEqual(second.result().source, "shared")
        self.assertEqual(self.requests().count(("orders-history", "*")), 1)

    def test_large_history_uses_a_single_sql_read_for_all_order_sources(self):
        cases = self.work.review.cases(MRN)[0]
        visits = clean([replace(cases[0], case_no=str(number)) for number in range(600)])
        self.store.save_step(MRN, "orders-history:*", "order_index", [], self.work.username)
        queries = []
        with self.work.store.library.read_snapshot() as db:
            db.set_trace_callback(queries.append)
            self.assertEqual(self.history._order_sources(MRN, visits=visits), [])
        self.assertEqual(sum("FROM analysis_steps" in query for query in queries), 1)

    def test_pending_cataract_composition_is_invalidated_without_fetching_the_history_again(self):
        pending = replace(MixedOrdersSDK.order(MRN, "ONE"), execution_date="", status="未執行")
        with patch.object(self.queries, "get_order_history", return_value=[pending]):
            self.analyze()
            self.review()
        key = order_identity(clean(pending))
        report = "collected-order:" + key
        self.assertEqual(self.store.step(MRN, report)["payload"]["status"], "not_executed")
        day = today().isoformat()
        indexes = OrderIndexes(self.work, MRN, self.work.review.cases(MRN)[0])
        executed = replace(pending, execution_date=day, status="已執行")
        indexes.save_recent("*", clean([executed]), day, day, timestamp(), {})
        self.assertFalse(self.history._stored(MRN, "order_report", key)[0])
        MixedOrdersSDK.calls.clear()
        self.analyze()
        self.assertEqual(self.requests(), [])
        self.assertEqual(self.store.step(MRN, report)["payload"]["status"], "complete")
        self.assertEqual(self.history._stored(MRN, "order_report", key)[0]["order"]["execution_date"], day)
        self.assertIn("order-report", [call[1] for call in MixedOrdersSDK.calls])
        MixedOrdersSDK.calls.clear()
        self.analyze()
        self.assertFalse([c for c in MixedOrdersSDK.calls if c[1] in {"order-report", "order-detail", "pdf"}])

    def test_cataract_loads_saved_compositions_in_one_batch(self):
        self.analyze()
        with patch.object(self.store, "steps_for", wraps=self.store.steps_for) as reads:
            orders = self.work.analysis.cataract_orders(MRN)
        lists = [call.args[1] for call in reads.call_args_list
                 if any(key.startswith("collected-order:") for key in call.args[1])]
        self.assertEqual({row["case_no"] for row in orders}, {"ONE", "LEGACY", "DERM"})
        self.assertEqual(len(lists), 1)
        self.assertEqual(len(lists[0]), 2 * len(orders))

    def test_recent_history_without_visit_is_patient_scoped_and_does_not_certify_history(self):
        indexes = OrderIndexes(self.work, MRN, [])
        day = today().isoformat()
        ref = MixedOrdersSDK.order(MRN, "ER")
        row = replace(ref, case_type="E", execution_date=day, detail_ref=replace(ref.detail_ref, case_type="E"))
        indexes.save_recent("*", clean([row]), day, day, timestamp(), {})
        self.assertEqual(indexes.current()[0], {"*": clean([row])})
        self.assertFalse(any(indexes.required_steps()))
        self.assertEqual(self.work.analysis.cataract_orders(MRN)[0]["case_type"], "E")
        self.assertEqual(OrderIndexes(self.work, "OTHER", []).current()[0], {})
        self.assertEqual(MixedOrdersSDK.calls, [])

    def test_legacy_mrn_requires_its_own_case_and_mismatched_references_cannot_update_status(self):
        cases = self.work.review.cases(MRN)[0]
        indexes = OrderIndexes(self.work, MRN, cases)
        alias = next(c.mrn for c in cases if c.case_no == "LEGACY")
        order = MixedOrdersSDK.order(MRN, "ER")
        foreign_ref = replace(order.detail_ref, case_no="OTHER")
        saved = [order, replace(order, detail_ref=foreign_ref, status="未執行"),
                 MixedOrdersSDK.order(alias, "UNVERIFIED"), MixedOrdersSDK.order(alias, "LEGACY")]
        self.store.save_step(MRN, "orders-history:*", "order_index", clean(saved), self.work.username)
        self.assertEqual(indexes.current()[0], {"*": clean([order, saved[-1]])})
        for row in saved[1:3]:
            with self.assertRaises(ValueError):
                indexes.validate(clean([row]), None)
        direct = clean(replace(order, case_no="", detail_ref=None))
        invalid = [{**direct, "pacs_ref": {"request_no": "OTHER"}},
                   {**direct, "pdf_refs": [{"mrn": MRN}]}]
        self.store.save_step(MRN, "orders-history:*", "order_index", invalid + [direct], self.work.username)
        self.assertEqual(indexes.current()[0], {"*": [direct]})

    def test_new_execution_reuses_only_newer_metadata_and_does_not_download_the_same_pdf(self):
        original = MixedOrdersSDK.order(MRN, "ONE")
        task = {"mrn": MRN, "resource": "order_report", "reference": order_identity(clean(original))}
        # A Windows clock tick can span all writes. The old report must strictly
        # predate both the execution update and IVI's refreshed detail.
        before = datetime.fromisoformat(timestamp()) - timedelta(seconds=1)
        with patch("vghks_bot.analysis_store.timestamp", return_value=before.isoformat(timespec="microseconds")):
            self.review()
            self.assertEqual(self.history.execute(task)["status"], "ready")
        cases = self.work.review.cases(MRN)[0]
        day = today().isoformat()
        OrderIndexes(self.work, MRN, cases).save_recent(
            "*", clean([replace(original, status="已執行", execution_date=day)]), day, day, timestamp(), {})
        # IVI has already refreshed the detail, but not the report text.
        ref = original.detail_ref
        self.work.resources.branch(MRN, type(ref), "get_order_detail", clean(ref), verified_cases=cases, force=True)
        MixedOrdersSDK.calls.clear()
        self.assertEqual(self.history.execute(task)["status"], "ready")
        self.assertEqual([c[1] for c in MixedOrdersSDK.calls if c[1] != "login"], ["order-report"])
        self.assertTrue(self.history.execute(task)["cached"])
