"""Use a synthetic PCK service and the ordinary eye_export queue. No hospital traffic."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from async_helpers import wait_workspace_task
from vghks_sdk.core.errors import AccessReviewRequiredError, RequestError
from vghks_sdk.models.review import ReviewCase, ReviewCaseFilter, ReviewCasePart, ReviewCaseRef

from vghks_bot import eye_approvals
from vghks_bot.bot import BotApplication
from vghks_bot.eye_import import build_offline_database
from vghks_bot.eye_patient import OPTIONS
from vghks_bot.retina_approval_cache import load_approvals
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings, timestamp

MRN, OTHER = "000002", "000003"
ONLY_APPROVALS = {name: name == "approvals" for name in OPTIONS}


def install_synthetic_approvals(sdk, mrn=MRN):
    """Provide one IVI case plus an unrelated case to exercise the order-based scope check."""
    cases = {
        seq: ReviewCase(ReviewCaseRef(seq), "20250105", mrn, "合成病人", sdk.card, department, "1", "Y", "F",
                        {"PatNo": mrn, "ApplySeq": seq, "ApplyText": text, "cookie": "secret-cookie",
                         "ReportFile": "https://private.invalid/report", "NationalId": "private-id"})
        for seq, department, text in [("101", "70", "IVI-V OS"), ("102", "20", "unrelated-case")]
    }

    def index(filters):
        sdk.calls.append((sdk.card, "review-cases", filters.mrn))
        return list(cases.values()) if filters == ReviewCaseFilter(mrn=mrn) else []

    def orders(ref):
        sdk.calls.append((sdk.card, "review-orders", ref.apply_seq))
        row = {"ApplySeq": ref.apply_seq, "PatNo": mrn, "VerifyQty": 3,
               "OrderName": "Vabysmo Inj 6mg/0.05mL" if ref.apply_seq == "101" else "unrelated-order",
               "unrelated": "private-order-extra"}
        return ReviewCasePart(ref, "orders", (row,), 1)

    def detail(ref):
        sdk.calls.append((sdk.card, "review-detail", ref.apply_seq))
        return cases[ref.apply_seq]

    sdk.reviews.get_cases, sdk.reviews.get_orders, sdk.reviews.get_case = index, orders, detail


class ApprovalSDK(BotSyntheticSDK):
    def __init__(self, settings):
        super().__init__(settings)
        install_synthetic_approvals(self)


class EyeApprovalTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        ApprovalSDK.calls = []
        self.app = BotApplication(Settings(), self.directory / "online", ApprovalSDK)
        self.addCleanup(self.app.close)
        self.work = self.login("TEST")
        self.service = self.work.gateway.connection.reviews
        self.choose(MRN)

    def login(self, username):
        key = self.app.login({"username": username, "password": "synthetic", "remember": False})["account"]["id"]
        return self.app.workspace(key)

    def task(self, **values):
        return wait_workspace_task(self.work, self.work.review.start(values)["task_id"])

    def choose(self, *mrns):
        identifiers = "\n".join(mrns)
        self.assertEqual(self.task(kind="resolve", identifiers=identifiers)["status"], "completed")
        group = self.work.review.save_set({"mrns": identifiers})
        self.cohort = self.work.review.cohort({"set_id": group["id"], "module": "eyeExport"})["id"]
        ApprovalSDK.calls.clear()

    def batch(self, **scope):
        return self.task(kind="eye_export", cohort_id=self.cohort, **{**ONLY_APPROVALS, **scope})

    def exported(self, *, import_to=None):
        before = ApprovalSDK.calls.copy()
        with self.work.eye_export.download({"cohort_id": self.cohort}) as (path, _, _):
            with ZipFile(path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                patients = [json.loads(archive.read(item["path"])) for item in manifest["patients"]]
            if import_to:
                build_offline_database(path, import_to, Settings())
        self.assertEqual(ApprovalSDK.calls, before)
        return patients

    def test_synthetic_zip_restores_ivi_without_monitoring_or_live_requests(self):
        self.choose(MRN, OTHER, "TEST001")
        gateway, observations = self.work.gateway, []
        invoke = gateway.invoke

        def observe(service, method, *args, **kwargs):
            observations.append((service, method, gateway.local.task["task_kind"],
                                 getattr(gateway.local, "foreground", False)))
            return invoke(service, method, *args, **kwargs)

        with patch.object(gateway, "invoke", observe):
            self.assertEqual(self.batch()["status"], "completed")
        self.assertEqual(observations.count(("auth", "check", "eye_export", False)), 1)
        self.assertEqual(sum(row[0] == "reviews" for row in observations), 5)
        self.assertTrue(all(row[2:] == ("eye_export", False) for row in observations))
        self.assertEqual([c[1:] for c in ApprovalSDK.calls], [
            ("review-cases", MRN), ("review-orders", "101"), ("review-detail", "101"),
            ("review-orders", "102"), ("review-cases", OTHER)])
        self.assertEqual(self.work.review.db.all("approval_tracking"), [])
        self.assertFalse(self.work.approvals.tracker.monitor_started)
        destination = self.directory / "offline"
        patient, empty, skipped = self.exported(import_to=destination)
        self.assertEqual(patient["counts"]["approvals"], 1)
        self.assertEqual(empty["approvals"]["status"], "complete")
        self.assertEqual(empty["approvals"]["records"], [])
        self.assertEqual(skipped["counts"]["approvals_skipped"], 1)
        self.assertNotIn("approvals", skipped)
        for item in ("unrelated", "secret-cookie", "private.invalid", "private-id", "private-order-extra"):
            self.assertNotIn(item, json.dumps(patient))
        sdk = Mock(side_effect=AssertionError("offline attempted a request"))
        offline = BotApplication(Settings(), destination, sdk)
        self.addCleanup(offline.close)
        key = offline.public_accounts()[0]["id"]
        offline.offline(key)
        work = offline.workspace(key)
        cohort = work.review.tool_state()["modules"]["retina"]["cohort_id"]
        view = work.retina.handle("read", {"cohort": cohort, "mrn": MRN})
        row, = view["reviews"]
        self.assertEqual((row["eye"], row["drug"], row["approvals"][0]["count"]), ("OS", "V", 3))
        self.assertEqual(view["events"], [])
        self.assertEqual(work.retina.handle("read", {"cohort": cohort, "mrn": OTHER})["reviews"], [])
        self.assertEqual(work.review.db.all("approval_tracking"), [])
        sdk.assert_not_called()

    def test_tied_response_times_do_not_hide_newly_stored_decisions(self):
        # Windows may return the same wall-clock time for several fast responses.
        # The account gateway orders them by incrementing the microsecond field.
        at = timestamp()
        with patch("vghks_bot.bot_gateway.timestamp", return_value=at), \
                patch("vghks_bot.retina_approval_cache.timestamp", return_value=at):
            self.assertEqual(self.batch()["status"], "completed")
            patient, = self.exported()
            self.assertEqual(patient["counts"]["approvals"], 1)
            self.assertGreater(patient["approvals"]["observed_at"], at)
            ApprovalSDK.calls.clear()
            self.assertEqual(self.batch()["status"], "completed")
            self.assertFalse(ApprovalSDK.calls)

    def test_account_scoped_cache_round_trip_and_disabled_option(self):
        self.assertEqual(self.batch(approvals=False, profile=True)["status"], "completed")
        self.assertNotIn("approvals", self.exported()[0])
        self.assertFalse(any(c[1].startswith("review-") for c in ApprovalSDK.calls))
        self.assertEqual(self.batch()["status"], "completed")
        self.assertIsNone(load_approvals(self.login("OTHER"), MRN).preview())
        ApprovalSDK.calls.clear()
        with patch.object(self.work, "sdk_factory", side_effect=AssertionError("reopened cached PCK")):
            result = self.work.retina.handle("reviews", {"cohort": self.cohort, "mrn": MRN})
            self.assertEqual(result["state"], "done")
            self.assertEqual(result["reviews"][0]["drug"], "V")
            self.assertEqual(self.batch()["status"], "completed")
            self.assertEqual(self.exported()[0]["counts"]["approvals"], 1)
        self.assertEqual(ApprovalSDK.calls, [])

    def test_ivi_first_reuses_complete_result_without_authentication(self):
        request = {"cohort": self.cohort, "mrn": MRN}
        self.work.retina.handle("reviews", request)
        if worker := self.work.retina.lookups.worker:
            worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(self.work.retina.handle("reviews_status", request)["state"], "done")
        self.assertIn(("TEST", "review-detail", "101"), ApprovalSDK.calls)
        ApprovalSDK.calls.clear()
        with patch.object(self.work, "sdk_factory", side_effect=AssertionError("reopened cached PCK")):
            self.assertEqual(self.batch()["status"], "completed")
            self.assertEqual(self.exported()[0]["counts"]["approvals"], 1)
        self.assertEqual(ApprovalSDK.calls, [])

    def test_missing_order_only_and_identity_mismatch_not_exported(self):
        original = self.service.get_orders

        def mixed(ref):
            if ref.apply_seq != "101":
                return original(ref)
            return ReviewCasePart(ref, "orders", ({"PatNo": OTHER, "OrderName": "foreign-drug"},), 1)

        with patch.object(self.service, "get_orders", mixed):
            self.assertEqual(self.batch()["status"], "partial")
        patient, = self.exported()
        self.assertEqual(patient["approvals"]["status"], "partial")
        self.assertNotIn("foreign-drug", json.dumps(patient))
        self.assertIn({"part": "approvals", "code": "PARTIAL"}, patient["issues"])
        ApprovalSDK.calls.clear()
        self.assertEqual(self.batch()["status"], "completed")
        self.assertEqual([c[1:] for c in ApprovalSDK.calls], [("review-orders", "101")])

    def test_rejects_swapped_cases_decisions_and_order_grid(self):
        self.assertEqual(self.batch()["status"], "completed")
        current = self.exported()[0]["approvals"]
        for change in (lambda r: r["case"].update(mrn=OTHER),
                       lambda r: r["detail"].update(verify_code="2"),
                       lambda r: r["orders"].update(mrn=OTHER),
                       lambda r: r["orders"]["reference"].update(apply_seq="102"),
                       lambda r: r["orders"]["rows"][0].update(PatNo=OTHER),
                       lambda r: r["orders"].update(total=2),
                       lambda r: r.update(apply_seq="bad")):
            altered = copy.deepcopy(current)
            change(altered["records"][0])
            with self.assertRaises(ValueError):
                eye_approvals.restore(MRN, altered)

    def test_throttle_and_denial_stop_before_more_parts(self):
        self.choose(MRN, OTHER)
        with patch.object(self.service, "get_orders", side_effect=RequestError(
                "synthetic", status_code=429, category="HTTP", retry_safe=True)) as orders:
            paused = self.batch()
            self.assertEqual(paused["status"], "paused")
            orders.assert_called_once()
        self.assertFalse(any(OTHER in c for c in ApprovalSDK.calls))
        ApprovalSDK.calls.clear()
        with patch.object(self.service, "get_orders", side_effect=AccessReviewRequiredError("synthetic")) as orders:
            self.assertEqual(self.task(resume=paused["id"])["status"], "partial")
            orders.assert_called_once()
        self.assertEqual(self.exported()[0]["status"], "forbidden")
        self.assertEqual([c[1:] for c in ApprovalSDK.calls], [("review-cases", OTHER)])
