"""Synthetic preauthorization rows pass through the actual per-account SQLite store."""
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from vghks_sdk import NotAuthenticatedError
from vghks_sdk.models.review import ReviewCase, ReviewCaseFilter, ReviewCasePart, ReviewCaseRef

from vghks_bot.analysis_fetch import clean
from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.bot_store import WorkbenchStore
from vghks_bot.retina_approval_cache import _ROWS, load_approvals
from vghks_bot.retina_download.special import project_reviews, validate_review_index
from vghks_bot.retina_ivi import review_summaries
from vghks_bot.selftest_bot import BotSyntheticSDK, wait_task
from vghks_bot.settings import Settings, timestamp

MRN = "900020"


def case(seq="101", code="1", mrn=MRN):
    return ReviewCase(ReviewCaseRef(seq), "20250105", mrn, "合成測試", "DEMO", "70", code, "Y", "F",
                      {"PatNo": mrn, "ApplySeq": seq, "ApplyText": "IVI-V OS"})


def orders(seq="101", **values):
    row = {"ApplySeq": seq, "OrderName": "Vabysmo Inj 6mg/0.05mL", "VerifyQty": 3, **values}
    return ReviewCasePart(ReviewCaseRef(seq), "orders", (row,), 1)


class ApprovalCacheTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.app = BotApplication(Settings(), Path(temp), BotSyntheticSDK)
        self.addCleanup(self.app.close)
        self.work = self.workspace("SYNTH")
        self.store = self.work.review.db
        self.old = (datetime.fromisoformat(timestamp()) - timedelta(days=10)).isoformat()
        self.request = {"mrn": MRN, "cohort": "b" * 32}
        self.work.analysis.store.save_document("analysis_cohorts",
            {"id": self.request["cohort"], "members": [{"mrn": MRN}]})

    def workspace(self, username):
        account = self.app.login({"username": username, "password": "synthetic"})["account"]
        return self.app.workspace(account["id"])

    def query(self, cases, *, stamp=None, **filters):
        scope = clean(ReviewCaseFilter(mrn=MRN, **filters))
        self.store.save("approval_query", {"id": digest(scope), "filters": scope,
                                         "cases": clean(cases), "fetched_at": stamp or timestamp()})

    def part(self, value, *, kind="orders", stamp=None, seq="101", **extra):
        self.store.save("approval_part", {"id": seq + ":" + kind, "part": kind, "payload": clean(value),
                                         "fetched_at": stamp or timestamp(), **extra})

    def observe(self, value, kind="list", stamp=None):
        self.work.approvals.tracker.observe(clean(value), checked_at=stamp or timestamp(), source_kind=kind)

    def main_task(self, *parts):
        request = ({"kind": "approval_case", "apply_seq": "101", "parts": list(parts)} if parts else
                   {"kind": "approval_search", "filters": {"mrn": MRN, "doctor_card": ""}})
        task_id = self.work.review.start(request)["task_id"]
        task = wait_task(self.work, task_id)
        self.assertEqual(task["status"], "completed", task.get("issues"))

    def connect_reviews(self, code="1"):
        service = self.work.gateway.connection.reviews
        index = self.enterContext(patch.object(service, "get_cases", return_value=[case(code=code)]))
        grid = self.enterContext(patch.object(service, "get_orders", return_value=orders()))
        detail = self.enterContext(patch.object(service, "get_case", return_value=case(code=code)))
        return index, grid, detail

    def wait_for_reviews(self):
        worker = self.work.retina.lookups.worker
        if worker:
            worker.join(5)
            self.assertFalse(worker.is_alive())
        result = self.work.retina.handle("reviews_status", self.request)
        self.assertEqual(result["state"], "done", result)
        return result["reviews"]

    def test_opening_an_existing_workspace_indexes_old_cases_by_mrn(self):
        self.observe(case())
        with self.store.library.connect() as db:
            db.execute("DROP INDEX bot_approval_patient")  # Simulate a pre-index synthetic account.
        WorkbenchStore(self.store.library)
        with self.store.library.read_snapshot() as db:
            plan = db.execute("EXPLAIN QUERY PLAN " + _ROWS, (MRN, "[]")).fetchall()
        self.assertTrue(any("bot_approval_patient" in row["detail"] for row in plan))
        self.assertEqual(load_approvals(self.work, MRN).preview()["source_count"], 1)

    def test_opening_ivi_after_main_approval_query_needs_no_session_or_request(self):
        index, grid, detail = self.connect_reviews()
        self.main_task()
        self.main_task("orders", "detail")
        with patch.object(self.work, "sdk_factory", side_effect=AssertionError("opened a session")) as sdk:
            result = self.work.retina.handle("reviews", self.request)
            self.assertEqual(result["state"], "done")
            self.assertEqual(result["reviews"][0]["approvals"][0]["count"], 3)
            sdk.assert_not_called()
        index.assert_called_once_with(ReviewCaseFilter(mrn=MRN))
        grid.assert_called_once_with(ReviewCaseRef("101"))
        detail.assert_called_once_with(ReviewCaseRef("101"))

    def test_offline_cohort_reads_shared_cases_without_copying_or_listing_all_patients(self):
        self.query([case()])
        self.part(orders())
        library = self.work.retina.library
        with patch.object(self.work, "offline_mode", True), \
                patch.object(library, "members", side_effect=AssertionError("patient scan")), \
                patch.object(self.work, "sdk_factory", side_effect=AssertionError("opened a session")):
            view = self.work.retina.handle("read", self.request)
        self.assertEqual(view["reviews"][0]["approvals"][0]["count"], 3)
        self.assertFalse(library.path.exists())

    def test_session_failure_leaves_partial_approval_available_offline(self):
        self.observe(case())
        auth = self.work.gateway.connection.auth
        with patch.object(auth, "check", side_effect=NotAuthenticatedError("synthetic")) as check:
            self.work.retina.handle("reviews", self.request)
            if worker := self.work.retina.lookups.worker:
                worker.join(5)
                self.assertFalse(worker.is_alive())
            self.assertFalse(self.work.retina.online())
            view = self.work.retina.handle("read", self.request)
            self.assertEqual(len(view["reviews"]), 1)
            check.assert_called_once_with(only=("review",))

    def test_ivi_only_fills_the_missing_detail_of_a_saved_pending_case(self):
        index, grid, detail = self.connect_reviews(code="0")
        self.main_task()
        self.main_task("orders")
        tracked = self.store.all("approval_tracking")
        result = self.work.retina.handle("reviews", self.request)
        self.assertEqual(result["state"], "loading")
        self.assertEqual(result["reviews"][0]["status"], "審查中")
        self.assertEqual(self.wait_for_reviews()[0]["approvals"], [])
        self.assertEqual(self.store.all("approval_tracking"), tracked)
        self.assertEqual(self.store.get("approval_part", "101:detail")["source"], "retina")
        index.assert_called_once()
        grid.assert_called_once()
        detail.assert_called_once_with(ReviewCaseRef("101"))

    def test_ivi_does_not_enroll_cases_and_main_app_reuses_its_index_and_orders(self):
        index, grid, detail = self.connect_reviews()
        self.work.retina.handle("reviews", self.request)
        self.assertEqual(self.wait_for_reviews()[0]["drug"], "V")
        self.assertEqual(self.store.all("approval_tracking"), [])
        self.assertEqual(self.store.all("approval_case"), [])
        self.assertFalse(self.work.approvals.tracker.monitor_started)
        self.assertEqual(self.store.all("approval_query")[0]["source"], "retina")
        self.assertEqual(self.store.get("approval_part", "101:orders")["source"], "retina")
        self.assertEqual(self.work.approvals.saved_orders(), {})
        self.main_task()
        self.assertEqual(self.store.get("approval_case", "101")["case"]["mrn"], MRN)
        self.assertIn("101", self.work.approvals.saved_orders())
        self.main_task("orders", "detail")
        index.assert_called_once_with(ReviewCaseFilter(mrn=MRN))
        grid.assert_called_once_with(ReviewCaseRef("101"))
        detail.assert_called_once_with(ReviewCaseRef("101"))
        self.observe(case(code="2"))
        self.assertNotIn("101", self.work.approvals.saved_orders())
        self.assertIsNone(self.work.approvals.detail({"apply_seq": "101"})["parts"]["orders"])

    def test_patient_only_query_with_orders_needs_neither_detail_nor_tracker(self):
        self.query([case()])
        self.part(orders(cookie="hidden", url="https://example.invalid"), stamp=self.old, mrn=MRN)
        with patch.object(self.work, "sdk_factory", side_effect=AssertionError("network read")):
            cache = load_approvals(self.work, MRN)
            result = cache.preview()
        self.assertEqual(result["status"], "complete")
        self.assertNotIn("hidden", json.dumps(result))
        self.assertNotIn("example.invalid", json.dumps(result))
        self.assertEqual(cache.index, cache.lookup("review_index", "all"))
        self.assertTrue(cache.index_at)
        self.assertEqual(self.store.all("approval_tracking"), [])
        self.assertFalse(self.work.approvals.tracker.monitor_started)
        self.work.retina.library.save_reviews(MRN, result)
        row, = self.work.retina.library.reviews(MRN)
        self.assertEqual((row["eye"], row["status"], row["date"]), ("OS", "同意備查", "2025-01-05"))
        approved, = row["approvals"]
        self.assertEqual((approved["drug"], approved["count"]), ("V", 3))
        self.assertIsNone(load_approvals(self.workspace("OTHER"), MRN).preview())
        self.assertIsNone(load_approvals(self.work, "900021").preview())

    def test_doctor_scope_reuses_closed_parts_after_patient_query_but_cannot_replace_it(self):
        self.query([case()], doctor_card="DEMO")
        self.observe(case(), stamp=self.old)
        self.part(orders(), stamp=self.old)
        self.observe(case("102", mrn="900022"))
        cache = load_approvals(self.work, MRN)
        self.assertIsNone(cache.index)
        self.assertEqual(cache.preview()["status"], "partial")
        self.assertEqual(cache.preview()["source_count"], 1)
        index = validate_review_index([case(), case("202")], MRN)
        cache.bind(index)
        missing = []

        def read(kind, key):
            value = cache.lookup(kind, key)
            if value is None:
                missing.append((kind, key))
            return value
        result = project_reviews(index, lambda ref, eye: read("review_orders", [ref.apply_seq, eye]),
                                 lambda ref: read("review_detail", ref.apply_seq))
        self.assertEqual(missing, [("review_orders", ["202", True]), ("review_detail", "202")])
        self.assertEqual(result["status"], "partial")

    def test_only_full_current_day_queries_can_establish_absence(self):
        self.query([], stamp=self.old)
        self.assertIsNone(load_approvals(self.work, MRN).preview())
        self.query([], department="70")
        self.assertIsNone(load_approvals(self.work, MRN).index)
        self.query([])
        self.assertEqual(load_approvals(self.work, MRN).preview(),
                         {"status": "complete", "source_count": 0, "records": []})
        self.observe(case())
        self.assertIsNone(load_approvals(self.work, MRN).index)

    def test_unfinished_application_needs_fresh_parts_and_can_use_tracker_detail(self):
        pending = case(code="0")
        self.observe(pending, stamp=self.old)
        self.query([pending])
        self.part(orders(), stamp=self.old)
        self.part(pending, kind="detail", stamp=self.old)
        cache = load_approvals(self.work, MRN)
        self.assertIsNone(cache.lookup("review_orders", ["101", True]))
        self.assertIsNone(cache.lookup("review_detail", "101"))
        self.assertEqual(cache.preview()["status"], "partial")
        self.part(orders())
        self.observe(replace(pending, fields={"ApplyText": "IVI-V OD"}), "detail")
        result = load_approvals(self.work, MRN).preview()
        self.assertEqual(result["status"], "complete")
        row, = review_summaries({"reviews": result})
        self.assertEqual((row["eye"], row["status"], row["approvals"]), ("OD", "審查中", []))

    def test_changed_decision_invalidates_old_detail_and_quantity(self):
        self.observe(case(), stamp=self.old)
        self.query([case()])
        self.part(case(), kind="detail", stamp=self.old)
        self.part(orders(), stamp=self.old)
        cache = load_approvals(self.work, MRN)
        self.assertEqual(cache.preview()["status"], "complete")
        denied = case(code="2")
        cache.bind(validate_review_index([denied], MRN))
        self.assertIsNone(cache.lookup("review_orders", ["101", True]))
        self.assertIsNone(cache.lookup("review_detail", "101"))
        self.observe(denied)
        cache = load_approvals(self.work, MRN)
        self.assertIsNone(cache.lookup("review_orders", ["101", True]))
        self.assertIsNone(cache.lookup("review_detail", "101"))
        row, = review_summaries({"reviews": cache.preview()})
        self.assertEqual((row["status"], row["approvals"]), ("不予同意", []))

    def test_mixed_duplicate_and_damaged_results_cannot_count_as_complete(self):
        for invalid in ([case(), case("102", mrn="900021")], [case(), case()],
                        [replace(case(), fields={"PatNo": "900021"})], [replace(case(), department=None)]):
            self.query(invalid)
            self.assertIsNone(load_approvals(self.work, MRN).preview())
        self.query([case()])
        self.part(case("999"), kind="detail")
        for incorrect in (replace(orders(), total=2), orders("999"), orders(PatNo="900021"), orders(ApplySeq="777")):
            self.part(incorrect)
            cache = load_approvals(self.work, MRN)
            self.assertEqual(cache.preview()["status"], "partial")
            self.assertIsNone(cache.lookup("review_orders", ["101", True]))
            self.assertIsNone(cache.lookup("review_detail", "101"))
        self.part(orders(), verify_code="0")
        self.assertIsNone(load_approvals(self.work, MRN).lookup("review_orders", ["101", True]))
        self.part(orders(VerifyQty="", ApplyQty=5))
        self.assertIsNone(load_approvals(self.work, MRN).lookup("review_detail", "101"))
