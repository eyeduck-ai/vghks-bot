"""Shared acquisitions retain identity, pacing, cancellation and cache fences."""
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from vghks_sdk import ParseError, RequestError, SoapRecord, VisitCase
from vghks_sdk.adapters.prq import PrqAdapter
from vghks_sdk.core.config import RequestPolicy
from vghks_sdk.models import (
    BinaryAsset,
    NumericHistoryReport,
    OrderReport,
    OrderReportRef,
    PacsImageRef,
    PatientSurgeryRecord,
    PdfAttachmentRef,
)
from vghks_sdk.services.records import RecordsService

from vghks_bot.analysis_fetch import PatientCollector, clean, model, validate_visits
from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.encoding import ClinicalTransport
from vghks_bot.jobs import BusyError
from vghks_bot.review import case_key
from vghks_bot.scanner import Cancelled, ScanState
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings, timestamp, today


class ClinicalResourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        BotSyntheticSDK.calls, BotSyntheticSDK.on_soap, BotSyntheticSDK.fail_case = [], None, ""
        self.app = BotApplication(Settings(), Path(self.temp.name), BotSyntheticSDK)
        key = self.app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = self.app.workspace(key)
        self.results, self.errors, self.threads = {}, {}, []

    def tearDown(self):
        for thread in self.threads:
            thread.join(3)
            self.assertFalse(thread.is_alive(), "shared consumer did not finish")
        self.app.close()
        self.temp.cleanup()

    def launch(self, name, operation, *, cancel=None, foreground=False, kind="synthetic"):
        cancel = cancel or threading.Event()
        def run():
            try:
                with self.work.gateway.task_context(name, kind, cancel):
                    if foreground:
                        with self.work.gateway.foreground():
                            self.results[name] = operation()
                    else:
                        self.results[name] = operation()
            except BaseException as exc:
                self.errors[name] = exc
        thread = threading.Thread(target=run)
        self.threads.append(thread)
        thread.start()
        return thread

    def wait_subscribers(self, count):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with self.work.resources.condition:
                if any(len(flight.subscribers) >= count for flight in self.work.resources.flights.values()):
                    return
            time.sleep(.01)
        self.fail("consumers did not join the same flight")

    def unit(self, *, key="unit", fetch, cache=None, force=False, pacing="normal"):
        cache = cache if cache is not None else {}
        def save(value, saved, _assessment):
            cache["value"] = value
            return value, saved
        return self.work.resources.acquire((key,), "TEST001", "visits",
            load=lambda: (cache["value"], "saved") if "value" in cache else None,
            fetch=fetch, save=save, force=force, pacing=pacing)

    def test_visits_share_across_tasks_and_copies_cannot_mutate_each_other(self):
        entered, release = threading.Event(), threading.Event()
        original = self.work.gateway.connection.records.get_visit_cases
        def delayed(mrn):
            entered.set()
            self.assertTrue(release.wait(3))
            return original(mrn)
        with patch.object(self.work.gateway.connection.records, "get_visit_cases", side_effect=delayed) as query:
            self.launch("review", lambda: self.work.review.cases("TEST001"))
            self.assertTrue(entered.wait(2))
            self.launch("analysis", lambda: self.work.resources.visits("TEST001"), foreground=True)
            self.wait_subscribers(2)
            release.set()
            for thread in self.threads:
                thread.join(3)
            self.assertEqual(query.call_count, 1)
        self.assertEqual(self.errors, {})
        self.assertEqual(self.results["analysis"].source, "shared")
        receipts = self.work.review.db.sdk_events(task_id="analysis")
        logical = next(value for value in receipts if value["service"] == "clinical_resources")
        self.assertEqual(logical["assessment"]["source"], "shared")
        self.assertEqual(logical["assessment"]["producer_task_id"], "review")
        self.assertNotIn("TEST001", str(logical["assessment"]))
        producer = self.work.review.db.sdk_events(task_id="review")
        self.assertTrue(any(value["assessment"].get("acquisition_id") == logical["assessment"]["acquisition_id"]
                            for value in producer if value["service"] == "records"))
        self.results["analysis"].value[0]["mrn"] = "WRONG"
        self.assertEqual(self.results["review"][0][0].patient_mrn, "TEST001")
        self.assertIsNotNone(self.work.review.db.get("visits", "TEST001"))
        self.assertIsNotNone(self.work.analysis.store.step("TEST001", "visits"))

    def test_review_and_analysis_share_one_in_flight_numeric_history(self):
        mrn = "TEST001"
        history = self.work.review.history
        task = {"mrn": mrn, "resource": "numeric"}
        entered, release = threading.Event(), threading.Event()
        records = self.work.gateway.connection.records
        original = records.get_numeric_history

        def delayed(*args):
            entered.set()
            self.assertTrue(release.wait(3))
            return original(*args)

        with patch.object(records, "get_numeric_history", side_effect=delayed) as query:
            self.launch("review", lambda: history.execute(task))
            self.assertTrue(entered.wait(2))
            self.launch("analysis", lambda: self.work.resources.numeric_history(mrn), foreground=True)
            self.wait_subscribers(2)
            release.set()
            for thread in self.threads:
                thread.join(3)
            self.assertEqual(self.errors, {})
            self.assertEqual(query.call_count, 1)
            self.assertEqual(self.results["analysis"].source, "shared")
            self.assertEqual(self.results["review"]["status"], "ready")
            self.assertTrue(history.execute(task)["cached"])
            self.assertEqual(self.work.resources.numeric_history(mrn).source, "cache")
            self.assertEqual(query.call_count, 1)
            self.assertFalse(history.execute({**task, "force": True})["cached"])
            self.assertEqual(query.call_count, 2)

    def test_cataract_index_refresh_reuses_review_encounter_and_numeric_fallback(self):
        mrn, records = "TEST001", self.work.gateway.connection.records
        case = self.work.review.cases(mrn)[0][1]
        self.work.resources.soap(mrn, case)
        self.work.resources.case_numeric(mrn, case)
        state = ScanState(today(), today(), kind="analysis", account_id=self.work.account_id)
        state.data["counts"].update(analysis_cached=0, analysis_fetched=0)
        collector = PatientCollector(self.work.analysis.store, state, {"mrn": mrn},
            replace(self.work.settings, username="TEST", password="synthetic"), self.work.sdk_factory,
            {"modules": ["cataract"], "mrn": mrn, "refresh": True, "force": False}, review=self.work.review)
        self.addCleanup(collector.stack.close)
        with (patch.object(records, "get_visit_cases", return_value=[case]),
              patch.object(records, "get_numeric_history", return_value=NumericHistoryReport(mrn, ())) as bulk,
              patch.object(records, "get_numeric_report", side_effect=AssertionError("duplicate numeric")) as single,
              patch.object(records, "get_soap", side_effect=AssertionError("duplicate SOAP")) as soap):
            collector.examinations([], prioritize_soap=True)
        self.assertEqual(collector.issues, [])
        bulk.assert_called_once()
        single.assert_not_called()
        soap.assert_not_called()

    def test_history_dialog_shows_saved_data_but_only_expires_todays_encounter(self):
        mrn, history = "TEST001", self.work.review.history
        cases = self.work.review.cases(mrn)[0]
        for case in (cases[1], cases[-1]):
            self.work.resources.soap(mrn, case)
            self.work.resources.case_numeric(mrn, case)
            later = (datetime.fromisoformat(timestamp()) + timedelta(seconds=65)).isoformat()
            with patch("vghks_bot.library.timestamp", return_value=later):
                for resource in ("case_numeric", "visit_soap"):
                    scope = (None, mrn, resource, case_key(case))
                    with patch.object(history, "scope", return_value=scope):
                        value = history.read({})
                    self.assertIsNotNone(value["data"])
                    self.assertEqual(value["complete"], case.visit_date < today())
                result = history.execute({"mrn": mrn, "resource": "case_numeric", "reference": case_key(case)})
                self.assertEqual(result["cached"], case.visit_date < today())

    def test_dedicated_reads_and_publishes_without_leasing_the_main_sdk(self):
        r = self.work.resources
        sdk = BotSyntheticSDK(Settings(username="DEDICATED"))
        cases = sdk.visits("TEST001")
        scope = r.dedicated("TEST001", sdk, threading.Event())
        original = threading.current_thread()
        threads = []
        def get_soap(case):
            threads.append(threading.current_thread())
            return sdk.soap(case)
        with (patch.object(self.work, "sdk_factory", side_effect=AssertionError("main SDK opened")),
              patch.object(sdk.records, "get_soap", side_effect=get_soap)):
            soap = r.soap("TEST001", cases[1], dedicated=scope)
            numeric = r.case_numeric("TEST001", cases[1], dedicated=scope)
            self.assertEqual((soap.source, numeric.source), ("network", "network"))
            self.assertEqual(threads, [original])
            self.assertIsNone(r.worker)
            self.assertEqual(r.soap("TEST001", cases[1]).source, "cache")
            self.assertEqual(r.case_numeric("TEST001", cases[1]).source, "cache")
        r.soap("TEST001", cases[2])
        r.case_numeric("TEST001", cases[2])
        with (patch.object(sdk.records, "get_soap", side_effect=AssertionError("SOAP redownload")),
              patch.object(sdk.records, "get_numeric_report", side_effect=AssertionError("numeric redownload"))):
            self.assertEqual(r.soap("TEST001", cases[2], dedicated=scope).source, "cache")
            self.assertEqual(r.case_numeric("TEST001", cases[2], dedicated=scope).source, "cache")

    def test_gateway_keeps_procedure_tooltips_for_ivi_and_glaucoma_in_one_history_fetch(self):
        class Configured(PrqAdapter):
            def _history_context_raw(self, mrn):
                verified.append(mrn)

        verified = []
        html = ("<table><tr>" + "<th>合成</th>" * 8 + "</tr>"
                '<tr><td>2025-12-12</td><td title="Trabeculectomy OD">Procedure</td><td></td></tr>'
                '<tr><td>2025-12-11</td><td title="IVI OS">Procedure</td><td></td></tr></table>')
        runtime = SimpleNamespace(
            settings=SimpleNamespace(prq_base_url="https://synthetic.test"),
            auth=SimpleNamespace(hid_for=lambda _: "FAKE"),
            execute=lambda spec, operation, **kwargs: operation(),
            request_text=Mock(side_effect=["", "", html]),
        )
        records = RecordsService(Configured(runtime))
        with patch.object(self.work.gateway.connection, "records", records):
            value = self.work.resources.surgery_index("TEST001").value
            self.assertEqual([r["titles"] for r in value["records"]], [["Trabeculectomy OD"], ["IVI OS"]])
            self.assertEqual(verified, ["TEST001"])
            self.assertIs(records._adapter.runtime, runtime)

    def test_surgery_index_is_shared_both_ways_and_bound_to_patient_and_session(self):
        resources = self.work.resources
        sdk = BotSyntheticSDK(Settings(username="DEDICATED"))
        first, second = "TEST001", "TEST002"
        one, two = [resources.dedicated(mrn, sdk, threading.Event()) for mrn in (first, second)]
        with patch.object(sdk.records, "get_surgery_history", return_value=[
                PatientSurgeryRecord(first, "2025-04-01", "Trabeculectomy OS")]) as dedicated, \
                patch.object(self.work.gateway.connection.records, "get_surgery_history", return_value=[
                    PatientSurgeryRecord(second, "2025-02-04", "IVI OD")]) as main:
            self.assertEqual(resources.surgery_index(first, dedicated=one).source, "network")
            self.assertEqual(resources.surgery_index(first).source, "cache")
            self.assertEqual(resources.surgery_index(second).source, "network")
            self.assertEqual(resources.surgery_index(second, dedicated=two).source, "cache")
            dedicated.assert_called_once()
            main.assert_called_once()
            with self.assertRaises(ValueError):
                resources.surgery_index(second, dedicated=one)
            with self.assertRaises(ValueError):
                resources.surgery_index(first, force=True)
            self.assertEqual(resources.surgery_index(first).value["mrn"], first)
            one.cancel.set()
            with self.assertRaises(Cancelled):
                resources.surgery_index(first, dedicated=one)

    def test_dedicated_partial_and_attachment_only_notes_do_not_replace_usable_records(self):
        r, library = self.work.resources, self.work.store.library
        sdk = BotSyntheticSDK(Settings(username="DEDICATED"))
        empty, case = sdk.visits("TEST001")[:2]
        scope = r.dedicated("TEST001", sdk, threading.Event())
        original = r.soap("TEST001", case).value["record"]
        pdf = PdfAttachmentRef("TEST001", "//HFS01_1A0/OPG/TEST001/REQ/scan.pdf")
        with patch.object(sdk.records, "get_soap", return_value=SoapRecord(case, (), scanned_pdf_refs=(pdf,))):
            note = r.soap("TEST001", case, dedicated=scope, force=True).value
            self.assertTrue(note["empty"])
            self.assertEqual(note["record"]["soap_structure"]["scanned_pdf_refs"], [clean(pdf)])
        with patch.object(sdk.records, "get_soap", return_value=SoapRecord(case, ("partial",), parsing_issues=("BAD",))):
            partial = r.soap("TEST001", case, dedicated=scope, force=True)
            self.assertFalse(partial.assessment["complete"])
            self.assertEqual(partial.value["record"]["soap"], "partial")
        self.assertEqual(r.soap("TEST001", case).value["record"], original)
        record = r.soap("TEST001", empty, dedicated=scope).value["record"]
        self.assertEqual(record["soap"], "")
        self.assertIsNone(library.get_record(case_key(empty)))
        for legacy in (None, {**original["soap_structure"], "parsing_issues": ["PARTIAL"]}):
            library.save_record({**original, "soap_structure": legacy, "updated_at": ""}, self.work.username, "test")
            self.assertEqual(r.soap("TEST001", case, dedicated=scope).source, "network")
            self.assertEqual(r.soap("TEST001", case, dedicated=scope).source, "cache")
        numeric = sdk.numeric(case)
        partial = replace(numeric, tables=(replace(numeric.tables[0], parsing_issues=("PARTIAL",)),))
        with patch.object(sdk.records, "get_numeric_report", return_value=partial):
            result = r.case_numeric("TEST001", case, dedicated=scope)
            self.assertFalse(result.assessment["complete"])
        self.assertIsNone(self.work.analysis.store.step("TEST001", "numeric-case:" + digest(case.identity)))
        self.assertIsNone(self.work.review.db.get("numeric", case_key(case), required=False))

    def test_dedicated_cancellation_clear_and_relogin_fence_cache_reads_and_promotions(self):
        r = self.work.resources
        for reason in ("cancel", "clear", "login"):
            with self.subTest(reason=reason):
                cancel = threading.Event()
                scope = r.dedicated("TEST001", object(), cancel)
                def fetch(reason=reason, cancel=cancel):
                    if reason == "cancel":
                        cancel.set()
                    elif reason == "clear":
                        with r.invalidation(["TEST001"], ["orders"]):
                            pass
                    else:
                        r.reset()
                    return "invalid"
                def reject(*args):
                    self.fail("stale acquisition touched the account cache")
                with self.assertRaises(Cancelled):
                    scope.acquire(("index",), "orders", load=lambda: None, fetch=fetch, save=reject)
                with self.assertRaises(Cancelled):
                    scope.acquire(("index",), "orders", load=reject, fetch=reject, save=reject)

    def test_dedicated_prompt_does_not_block_newer_foreground_refresh_or_replace_it(self):
        r = self.work.resources
        scope = r.dedicated("TEST001", object(), threading.Event())
        entered, release, cache = threading.Event(), threading.Event(), {}
        def wait_for_user():
            entered.set()
            self.assertTrue(release.wait(3))
            return "older"
        self.launch("ivi", lambda: scope.acquire(("unit",), "visits",
            load=lambda: (cache["value"], "saved") if cache else None,
            fetch=wait_for_user, save=lambda *_: self.fail("replaced newer result")))
        self.assertTrue(entered.wait(2))
        try:
            self.assertEqual(self.unit(fetch=lambda: "new", cache=cache, force=True).value, "new")
        finally:
            release.set()
        self.threads[0].join(3)
        self.assertEqual(self.errors, {})
        self.assertEqual(self.results["ivi"].value, "new")

    def test_dedicated_visit_proof_is_bound_to_patient_session_and_current_index(self):
        r = self.work.resources
        sdk = BotSyntheticSDK(Settings(username="DEDICATED"))
        scope = r.dedicated("TEST001", sdk, threading.Event())
        case = sdk.visits("TEST001")[1]
        ref = OrderReportRef("ALIAS", "ONE", "O", "1")
        sdk.orders.get_order_report = lambda arg: OrderReport(arg, {}, report_text="text",
                                                               report_data_status="TEXT_AVAILABLE")
        def branch(proof, context=scope):
            return r.branch("TEST001", OrderReportRef, "get_order_report", clean(ref),
                            verified_cases=proof, dedicated=context)
        with patch("vghks_bot.analysis_fetch.validate_visits", wraps=validate_visits) as validate:
            proof = scope.prepare_cases([replace(case, mrn="ALIAS", lookup_mrn="TEST001")])
            self.assertEqual(branch(proof).source, "network")
            self.assertEqual(branch(proof).source, "cache")
            self.assertEqual(validate.call_count, 1)
        with self.assertRaises(ValueError):
            branch(proof, r.dedicated("TEST001", sdk, threading.Event()))
        with self.assertRaises(ValueError):
            r.soap("OTHER", replace(case, mrn="OTHER"), dedicated=scope)
        latest = scope.prepare_cases([case])
        for invalid in (proof, latest):
            with self.assertRaises(ValueError):
                branch(invalid)

    def test_dedicated_rejects_an_asset_descriptor_that_points_to_another_patient(self):
        r, store = self.work.resources, self.work.analysis.store
        sdk = BotSyntheticSDK(Settings(username="DEDICATED"))
        scope = r.dedicated("TEST001", sdk, threading.Event())
        ref = clean(PacsImageRef("TEST001", "REQ", uid="IMG"))
        key = "download_pacs_image:" + digest(ref)
        wrong = BinaryAsset(b"\xff\xd8\xffwrong\xff\xd9", "image/jpeg")
        right = BinaryAsset(b"\xff\xd8\xffright\xff\xd9", "image/jpeg")
        invalid = store.save_asset("OTHER", key, wrong, self.work.username)
        store.save_step("TEST001", key, "asset", invalid, self.work.username)
        sdk.orders.download_pacs_image = lambda _: right
        def read():
            return r.branch("TEST001", PacsImageRef, "download_pacs_image", ref, dedicated=scope)
        self.assertEqual(read().value["digest"], right.sha256)
        self.assertEqual(read().source, "cache")
        path, _ = store.asset(right.sha256)
        path.write_bytes(b"truncated")
        restored = read()
        self.assertEqual(restored.source, "network")
        self.assertEqual(path.read_bytes(), right.content)

    def test_slow_main_download_cannot_displace_a_newer_dedicated_asset(self):
        r = self.work.resources
        sdk = BotSyntheticSDK(Settings(username="DEDICATED"))
        scope = r.dedicated("TEST001", sdk, threading.Event())
        ref = clean(PacsImageRef("TEST001", "REQ", uid="IMG"))
        entered, release = threading.Event(), threading.Event()
        def slow(_ref):
            entered.set()
            self.assertTrue(release.wait(3))
            return BinaryAsset(b"\xff\xd8\xffold\xff\xd9", "image/jpeg")
        self.work.gateway.connection.orders.download_pacs_image = slow
        sdk.orders.download_pacs_image = lambda _: BinaryAsset(b"\xff\xd8\xffnew\xff\xd9", "image/jpeg")
        def branch(dedicated=None):
            return r.branch("TEST001", PacsImageRef, "download_pacs_image", ref, dedicated=dedicated)
        self.launch("main", branch)
        self.assertTrue(entered.wait(2))
        try:
            expected = branch(scope)
        finally:
            release.set()
        self.threads[0].join(3)
        self.assertEqual(self.errors, {})
        self.assertIsInstance(expected.value, dict)
        self.assertEqual(self.results["main"].value, expected.value)
        self.assertEqual(branch().value, expected.value)

    def test_soap_owner_cancel_keeps_other_consumer_and_both_sources_without_new_version(self):
        case = self.work.review.cases("TEST001")[0][1]
        entered, release, cancel = threading.Event(), threading.Event(), threading.Event()
        original = self.work.gateway.connection.records.get_soap
        def delayed(value):
            entered.set()
            self.assertTrue(release.wait(3))
            return original(value)
        with patch.object(self.work.gateway.connection.records, "get_soap", side_effect=delayed) as query:
            self.launch("review", lambda: self.work.resources.soap("TEST001", case), cancel=cancel)
            self.assertTrue(entered.wait(2))
            self.launch("analysis", lambda: self.work.resources.soap("TEST001", case), foreground=True)
            self.wait_subscribers(2)
            cancel.set()
            release.set()
            for thread in self.threads:
                thread.join(3)
            self.assertEqual(query.call_count, 1)
        self.assertEqual(self.errors, {})
        self.assertFalse(self.results["analysis"].value["empty"])
        with self.work.store.library.connect() as db:
            sources = {row[0] for row in db.execute("SELECT run_id FROM sources WHERE record_id=?", (case_key(case),))}
            versions = db.execute("SELECT count(*) FROM versions WHERE record_id=?", (case_key(case),)).fetchone()[0]
        self.assertEqual(sources, {"review", "analysis"})
        self.assertEqual(versions, 1)

    def test_all_subscribers_cancel_before_sdk_lock_sends_no_request(self):
        first, second = threading.Event(), threading.Event()
        self.work.gateway.lock.acquire()
        try:
            before = len(BotSyntheticSDK.calls)
            self.launch("one", lambda: self.work.resources.visits("TEST001"), cancel=first)
            self.launch("two", lambda: self.work.resources.visits("TEST001"), cancel=second)
            self.wait_subscribers(2)
            first.set()
            second.set()
            for thread in self.threads:
                thread.join(2)
            self.assertEqual(len(BotSyntheticSDK.calls), before)
            self.assertTrue(all(isinstance(value, Cancelled) for value in self.errors.values()))
            self.assertEqual(len(self.errors), 2)
        finally:
            self.work.gateway.lock.release()

    def test_force_is_separate_and_latest_success_wins(self):
        entered, release, cache = threading.Event(), threading.Event(), {}
        def ordinary():
            entered.set()
            self.assertTrue(release.wait(3))
            return {"version": "old"}
        self.launch("ordinary", lambda: self.unit(fetch=ordinary, cache=cache))
        self.assertTrue(entered.wait(2))
        self.launch("force", lambda: self.unit(fetch=lambda: {"version": "new"}, cache=cache, force=True))
        release.set()
        for thread in self.threads:
            thread.join(3)
        self.assertEqual(self.errors, {})
        self.assertEqual(self.results["ordinary"].value["version"], "old")
        self.assertEqual(self.results["force"].value["version"], "new")
        self.assertEqual(cache["value"]["version"], "new")
        self.assertEqual(self.work.resources.stats["network"], 2)

    def test_login_reset_during_io_cannot_promote_or_serve_old_result(self):
        entered, release, cache = threading.Event(), threading.Event(), {}
        def fetch():
            entered.set()
            self.assertTrue(release.wait(3))
            return "old-session"
        self.launch("old", lambda: self.unit(fetch=fetch, cache=cache))
        self.assertTrue(entered.wait(2))
        self.work.resources.reset()
        release.set()
        self.threads[0].join(3)
        self.assertIsInstance(self.errors["old"], Cancelled)
        self.assertEqual(cache, {})
        self.assertEqual(self.unit(fetch=lambda: "new-session", cache=cache).value, "new-session")

    def test_clear_cache_during_io_prevents_resurrection(self):
        self.work.review.cases("TEST001")
        entered, release = threading.Event(), threading.Event()
        original = self.work.gateway.connection.records.get_visit_cases
        def delayed(mrn):
            entered.set()
            self.assertTrue(release.wait(3))
            return original(mrn)
        with patch.object(self.work.gateway.connection.records, "get_visit_cases", side_effect=delayed):
            self.launch("refresh", lambda: self.work.resources.visits("TEST001", force=True))
            self.assertTrue(entered.wait(2))
            preview = self.work.library_data.preview({"mrns": ["TEST001"], "categories": ["visits"]})
            self.work.library_data.delete({"mrns": ["TEST001"], "categories": ["visits"], "fingerprint": preview["fingerprint"]})
            release.set()
            self.threads[0].join(3)
        self.assertIsInstance(self.errors["refresh"], Cancelled)
        self.assertIsNone(self.work.review.db.get("visits", "TEST001", required=False))
        self.assertIsNone(self.work.analysis.store.step("TEST001", "visits"))

    def test_numeric_full_selectors_and_partial_assessment_do_not_hit_cache(self):
        case = self.work.review.cases("TEST001")[0][1]
        first = replace(case, index=1)
        second = replace(case, index=2)
        self.work.resources.case_numeric("TEST001", first)
        before = sum(call[1] == "numeric" for call in BotSyntheticSDK.calls)
        self.work.resources.case_numeric("TEST001", second)
        self.assertEqual(sum(call[1] == "numeric" for call in BotSyntheticSDK.calls), before + 1)
        step = self.work.analysis.store.step("TEST001", "numeric-case:" + digest(case.identity))
        self.work.analysis.store.save_step("TEST001", step["key"], "numeric", step["payload"], self.work.username,
                                           assessment={"complete": False})
        self.work.resources.case_numeric("TEST001", second)
        self.assertEqual(sum(call[1] == "numeric" for call in BotSyntheticSDK.calls), before + 2)

    def test_safe_prq_detail_parameters_survive_index_and_record_replay(self):
        mrn = "TEST001"
        records = self.work.gateway.connection.records
        safe = {"dbSource": "SYNTHETIC_ARCHIVE", "hdisDt": "2024-01-01"}
        source = replace(records.get_visit_cases(mrn)[1], detail_params={**safe,
            "hid": "SYNTHETIC_SESSION", "ssid": "SYNTHETIC_SESSION", "unknown": "SYNTHETIC_SESSION"})
        with patch.object(records, "get_visit_cases", return_value=[source]):
            case = self.work.review.cases(mrn, force=True)[0][0]
        self.assertEqual(case.detail_params, safe)
        self.assertEqual(self.work.review.cases(mrn)[0][0], case)
        saved_index = self.work.review.db.get("visits", mrn)
        self.assertEqual(saved_index["cases"][0]["detail_params"], safe)
        with patch.object(records, "get_soap", wraps=records.get_soap) as soap:
            result = self.work.resources.soap(mrn, case)
            self.assertEqual(soap.call_args.args[0].detail_params, safe)
        record = result.value["record"]
        self.assertEqual(record["detail_params"], safe)
        with patch.object(records, "get_numeric_report", wraps=records.get_numeric_report) as numeric:
            self.work.review.extension({"kind": "numeric", "mrn": mrn, "record_id": record["id"],
                                        "force": True, "created_at": ""})
            self.assertEqual(numeric.call_args.args[0].detail_params, safe)
            self.assertIsNotNone(self.work.review.read_numeric({"mrn": mrn, "record_id": record["id"]}))
            self.work.resources.case_numeric(mrn, replace(case, detail_params={**safe, "dbSource": "OTHER_ARCHIVE"}))
            self.assertEqual(numeric.call_count, 2, "different source reused the first numerical result")

    def test_local_numeric_read_checks_full_case_patient_and_partial_without_network(self):
        case = replace(self.work.review.cases("TEST001")[0][1], index=1)
        self.work.resources.soap("TEST001", case)
        self.work.resources.case_numeric("TEST001", case)
        request = {"mrn": "TEST001", "record_id": case_key(case)}
        before = len(BotSyntheticSDK.calls)
        self.assertIsNotNone(self.work.review.read_numeric(request))
        self.assertEqual(len(BotSyntheticSDK.calls), before)
        self.work.resources.case_numeric("TEST001", replace(case, index=2, doctor_card="DIFFERENT"))
        before = len(BotSyntheticSDK.calls)
        self.assertIsNone(self.work.review.read_numeric(request))
        self.assertEqual(len(BotSyntheticSDK.calls), before)
        self.work.resources.case_numeric("TEST001", case)
        cached = self.work.review.db.get("numeric", case_key(case))
        self.work.review.db.save("numeric", {**cached, "mrn": "TEST002"})
        self.assertIsNone(self.work.review.read_numeric(request))
        self.work.review.db.save("numeric", {**cached, "assessment": {"complete": False}})
        before = len(BotSyntheticSDK.calls)
        self.assertIsNone(self.work.review.read_numeric(request))
        self.assertEqual(len(BotSyntheticSDK.calls), before)

    def test_sdk_same_identity_wrong_full_case_is_rejected_before_fingerprinting(self):
        case = replace(self.work.review.cases("TEST001")[0][1], index=1)
        wrong = replace(case, index=2, doctor_card="WRONG")
        numeric = self.work.gateway.connection.numeric(wrong)
        with patch.object(self.work.gateway.connection.records, "get_numeric_report", return_value=numeric):
            with self.assertRaises(ValueError):
                self.work.resources.case_numeric("TEST001", case)
        soap = self.work.gateway.connection.soap(wrong)
        with patch.object(self.work.gateway.connection.records, "get_soap", return_value=soap):
            with self.assertRaises(ParseError):
                self.work.resources.soap("TEST001", case)
        self.assertIsNone(self.work.analysis.store.step("TEST001", "numeric-case:" + digest(case.identity)))
        self.assertIsNone(self.work.store.library.get_record(case_key(case), include_versions=False))

    def test_history_partial_numeric_is_readable_but_not_complete_and_execute_repairs(self):
        case = self.work.review.cases("TEST001")[0][1]
        self.work.resources.case_numeric("TEST001", case)
        key = "numeric-case:" + digest(case.identity)
        step = self.work.analysis.store.step("TEST001", key)
        self.work.analysis.store.save_step("TEST001", key, "numeric", step["payload"], self.work.username,
                                           assessment={"complete": False, "issues": [{"code": "SYNTHETIC_PARTIAL"}]})
        history = self.work.review.history
        scope = (None, "TEST001", "case_numeric", case_key(case))
        with patch.object(history, "scope", return_value=scope):
            value = history.read({})
        self.assertIsNotNone(value["data"])
        self.assertFalse(value["complete"])
        before = sum(call[1] == "numeric" for call in BotSyntheticSDK.calls)
        history.execute({"mrn": "TEST001", "resource": "case_numeric", "reference": case_key(case)})
        self.assertEqual(sum(call[1] == "numeric" for call in BotSyntheticSDK.calls), before + 1)

    def test_analysis_consumer_uses_shared_repository_for_stale_or_partial_visits(self):
        self.work.review.cases("TEST001")
        with self.work.store.library.connect() as db:
            db.execute("UPDATE bot_documents SET updated_at='2000-01-01',payload=json_set(payload,'$.updated_at','2000-01-01') WHERE kind='visits'")
            db.execute("UPDATE analysis_steps SET saved_at='2000-01-01' WHERE key='visits'")
        before = sum(call[1] == "index" for call in BotSyntheticSDK.calls)
        state = ScanState(today(), today(), kind="analysis", account_id=self.work.account_id)
        state.data["counts"].update(analysis_cached=0, analysis_fetched=0)
        collector = PatientCollector(self.work.analysis.store, state, {"mrn": "TEST001", "name": "Synthetic"},
            replace(self.work.settings, username="TEST", password="synthetic"), self.work.sdk_factory,
            {"modules": ["retina"], "refresh": False, "force": False}, review=self.work.review)
        collector.examinations([])
        self.assertFalse(collector.issues)
        self.assertGreater(sum(call[1] == "index" for call in BotSyntheticSDK.calls), before)
        self.assertGreater(self.work.resources.stats["network"], 1)

    def test_warm_analysis_adds_no_auth_or_clinical_request_and_soap_uses_selector_guard(self):
        settings = replace(self.work.settings, username="TEST", password="synthetic")
        options = {"modules": ["cataract"], "mrn": "TEST001", "refresh": False, "force": False}
        def collector():
            state = ScanState(today(), today(), kind="analysis", account_id=self.work.account_id)
            state.data["counts"].update(analysis_cached=0, analysis_fetched=0)
            return PatientCollector(self.work.analysis.store,
                state,
                {"mrn": "TEST001", "name": "Synthetic"}, settings, self.work.sdk_factory,
                options, review=self.work.review)
        first = collector()
        first.examinations([], prioritize_soap=True)
        self.assertFalse(first.issues)
        first.stack.close()
        before = len(BotSyntheticSDK.calls)
        with patch.object(self.work.gateway.connection.auth, "check", wraps=self.work.gateway.connection.auth.check) as check:
            warm = collector()
            warm.examinations([], prioritize_soap=True)
            self.assertFalse(warm.issues)
            warm.stack.close()
            self.assertEqual(check.call_count, 0)
        self.assertEqual(len(BotSyntheticSDK.calls), before)
        case = model(VisitCase, self.work.analysis.store.step("TEST001", "visits")["payload"][1])
        changed = replace(case, index=99)
        before = sum(call[1] == "soap" for call in BotSyntheticSDK.calls)
        fresh = collector()
        fresh.latest_eye_soap([clean(changed)])
        fresh.stack.close()
        self.assertEqual(sum(call[1] == "soap" for call in BotSyntheticSDK.calls), before + 1)
        self.assertEqual(self.work.store.library.get_record(case_key(case), include_versions=False)["case_index"], 99)

    def test_wrong_patient_and_error_fanout_do_not_save_or_retry(self):
        entered, release = threading.Event(), threading.Event()
        def fail(_mrn):
            entered.set()
            self.assertTrue(release.wait(3))
            raise RequestError("synthetic final retry failure", code="NETWORK_TIMEOUT")
        with patch.object(self.work.gateway.connection.records, "get_visit_cases", side_effect=fail) as query:
            self.launch("one", lambda: self.work.resources.visits("TEST001"))
            self.assertTrue(entered.wait(2))
            self.launch("two", lambda: self.work.resources.visits("TEST001"))
            self.wait_subscribers(2)
            release.set()
            for thread in self.threads:
                thread.join(3)
            self.assertEqual(query.call_count, 1)
        self.assertEqual(len(self.errors), 2)
        self.assertIsNone(self.work.analysis.store.step("TEST001", "visits"))

    def test_transport_429_backoff_occurs_once_for_shared_acquisition(self):
        entered, release, sleeps = threading.Event(), threading.Event(), []
        class Session(requests.Session):
            calls = 0
            def request(self, method, url, **kwargs):
                self.calls += 1
                response = requests.Response()
                response.status_code = 429 if self.calls == 1 else 200
                response.url, response._content, response._content_consumed = url, b"synthetic", True
                response.headers["Retry-After"] = "2"
                return response
        session = Session()
        transport = ClinicalTransport(policy=RequestPolicy(min_delay_seconds=.1, max_delay_seconds=.1, max_attempts=2),
                                      session=session, sleeper=sleeps.append)
        def fetch():
            entered.set()
            self.assertTrue(release.wait(3))
            return transport.request("GET", "https://synthetic.invalid/read").content
        self.launch("one", lambda: self.unit(fetch=fetch))
        self.assertTrue(entered.wait(2))
        self.launch("two", lambda: self.unit(fetch=fetch))
        self.wait_subscribers(2)
        release.set()
        for thread in self.threads:
            thread.join(3)
        transport.close()
        self.assertEqual(self.errors, {})
        self.assertEqual(session.calls, 2)
        self.assertIn(2, sleeps)
        self.assertEqual(sleeps.count(.1), 2)

    def test_legacy_case_payload_lookup_alias_and_account_do_not_cross(self):
        cases = self.work.review.cases("TEST001")[0]
        foreign = replace(cases[1], lookup_mrn="TEST002")
        with self.assertRaises(ValueError):
            self.work.resources.case_numeric("TEST001", foreign)
        key = self.app.login({"username": "SECOND", "password": "synthetic"})["account"]["id"]
        other = self.app.workspace(key)
        other.resources.visits("TEST001")
        self.assertIsNot(self.work.resources, other.resources)
        self.assertEqual(other.resources.stats["network"], 1)
        self.assertTrue(all(model(VisitCase, value).patient_mrn == "TEST001" for value in clean(cases)))

    def test_wrong_patient_never_enters_either_cache(self):
        with patch.object(self.work.gateway.connection.records, "get_visit_cases", return_value=[
                VisitCase("TEST002", today(), "O", "ONE", "70", "眼科")]):
            with self.assertRaises(ParseError):
                self.work.resources.visits("TEST001")
        self.assertIsNone(self.work.analysis.store.step("TEST001", "visits"))
        self.assertIsNone(self.work.review.db.get("visits", "TEST001", required=False))

    def test_successful_auth_generation_change_is_delivered_without_outer_retry(self):
        cache, calls = {}, []
        def fetch():
            calls.append("read")
            self.work.gateway.auth_generation += 1
            return "recovered"
        self.assertEqual(self.unit(fetch=fetch, cache=cache).value, "recovered")
        self.assertEqual(self.unit(fetch=fetch, cache=cache).source, "cache")
        self.assertEqual(calls, ["read"])

    def test_queued_foreground_and_pacing_scope_are_kept_distinct(self):
        entered, release, order = threading.Event(), threading.Event(), []
        def block():
            entered.set()
            self.assertTrue(release.wait(3))
            return "block"
        self.launch("active", lambda: self.unit(key="active", fetch=block))
        self.assertTrue(entered.wait(2))
        self.launch("background", lambda: self.unit(key="pending", fetch=lambda: order.append("promoted") or "value"))
        self.launch("other", lambda: self.unit(key="other", fetch=lambda: order.append("other") or "other"))
        self.launch("foreground", lambda: self.unit(key="pending", fetch=lambda: self.fail("shared callback executed")), foreground=True)
        self.wait_subscribers(2)
        release.set()
        for thread in self.threads:
            thread.join(3)
        self.assertEqual(self.errors, {})
        self.assertEqual(order[0], "promoted")
        self.assertEqual(self.results["foreground"].source, "shared")
        self.unit(key="pace", fetch=lambda: order.append("normal") or "normal", pacing="normal")
        self.unit(key="pace", fetch=lambda: order.append("fast") or "fast", pacing="report_attachment")
        self.assertEqual(order[-2:], ["normal", "fast"])

    def test_pending_bound_and_newer_force_promotion_fence(self):
        entered, release, cache = threading.Event(), threading.Event(), {}
        def block():
            entered.set()
            self.assertTrue(release.wait(3))
            return "active"
        self.launch("active", lambda: self.unit(key="block", fetch=block))
        self.assertTrue(entered.wait(2))
        self.work.resources.pending_limit = 1
        self.launch("old-force", lambda: self.unit(fetch=lambda: "old", cache=cache, force=True))
        deadline = time.monotonic() + 2
        while not self.work.resources.pending and time.monotonic() < deadline:
            time.sleep(.01)
        with self.assertRaises(BusyError):
            self.unit(key="overflow", fetch=lambda: self.fail("overflow request executed"))
        self.work.resources.pending_limit = 64
        self.launch("new-force", lambda: self.unit(fetch=lambda: "new", cache=cache, force=True), foreground=True)
        release.set()
        for thread in self.threads:
            thread.join(3)
        self.assertEqual(self.errors, {})
        self.assertEqual(cache["value"], "new", "an older queued refresh replaced the newer foreground result")

    def test_attachment_worker_restores_scoped_pacing_and_mirrors_legacy_keys(self):
        from vghks_bot.encoding import _report_attachment_scope

        cases = self.work.review.cases("TEST001")[0]
        ref = {"mrn": "TEST001", "request_no": "REQ", "uid": "IMAGE"}
        entered, release, scopes = threading.Event(), threading.Event(), []
        def download(_reference):
            scopes.append(_report_attachment_scope.get())
            entered.set()
            self.assertTrue(release.wait(3))
            return BinaryAsset(b"%PDF-1.4 synthetic", "application/pdf")
        self.work.gateway.connection.orders.download_pacs_image = download
        self.launch("report", lambda: self.work.resources.branch("TEST001", PacsImageRef, "download_pacs_image",
                    ref, verified_cases=cases, fast_attachment=True))
        self.assertTrue(entered.wait(2))
        self.launch("report-two", lambda: self.work.resources.branch("TEST001", PacsImageRef, "download_pacs_image",
                    ref, verified_cases=cases, fast_attachment=True))
        self.wait_subscribers(2)
        release.set()
        for thread in self.threads:
            thread.join(3)
        self.assertEqual(self.errors, {})
        self.assertEqual(scopes, [True])
        self.work.resources.branch("TEST001", PacsImageRef, "download_pacs_image", ref,
                                   verified_cases=cases, force=True)
        self.assertEqual(scopes, [True, False])
        key = "download_pacs_image:" + digest(ref)
        self.assertEqual(self.work.analysis.store.step("TEST001", key)["payload"],
                         self.work.analysis.store.step("TEST001", "history-asset:" + key)["payload"])
        report_ref = OrderReportRef("TEST001", "ONE", "O", "1", department="70")
        packed = clean(report_ref)
        report_key, reads = "get_order_report:" + digest(packed), []
        def report(reference):
            reads.append(reference)
            return OrderReport(reference, {}, report_text="verified", report_data_status="TEXT_AVAILABLE")
        self.work.gateway.connection.orders.get_order_report = report
        for bad in (clean(OrderReport(replace(report_ref, sequence_no="2"), {},
                                      report_text="wrong same-patient report", report_data_status="TEXT_AVAILABLE")),
                    {"fields": {}, "report_text": "unproven legacy", "report_data_status": "TEXT_AVAILABLE"}):
            for saved_key in (report_key, "history-asset:" + report_key):
                self.work.analysis.store.save_step("TEST001", saved_key, "report", bad,
                                                   self.work.username, assessment={"complete": True})
            acquired = self.work.resources.branch("TEST001", OrderReportRef, "get_order_report", packed,
                                                   verified_cases=cases)
            self.assertEqual(acquired.source, "network")
            self.assertEqual(acquired.value["report_text"], "verified")
        self.assertEqual(len(reads), 2)
        self.assertEqual(self.work.resources.branch("TEST001", OrderReportRef, "get_order_report", packed,
                                                    verified_cases=cases).source, "cache")
        self.assertEqual(len(reads), 2)

    def test_unsent_background_yields_to_different_foreground_resource(self):
        order = []
        original = self.work.gateway.connection.records.get_visit_cases
        def query(mrn):
            order.append(mrn)
            return original(mrn)
        self.work.gateway.lock.acquire()
        try:
            with patch.object(self.work.gateway.connection.records, "get_visit_cases", side_effect=query):
                self.launch("background", lambda: self.work.resources.visits("TEST001"))
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if any(value.started for value in self.work.resources.flights.values()):
                        break
                    time.sleep(.01)
                self.launch("foreground", lambda: self.work.resources.visits("TEST002"), foreground=True)
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    with self.work.gateway.condition:
                        if self.work.gateway.foreground_waiters:
                            break
                    time.sleep(.01)
                self.assertGreater(self.work.gateway.foreground_waiters, 0)
                self.work.gateway.lock.release()
                for thread in self.threads:
                    thread.join(3)
            self.assertEqual(self.errors, {})
            self.assertEqual(order, ["TEST002", "TEST001"])
        finally:
            # The lock is already released on the successful path.
            if self.work.gateway.lock.acquire(blocking=False):
                self.work.gateway.lock.release()
            else:
                self.work.gateway.lock.release()

    def test_focus_change_reorders_unsent_worker_reads_and_reuses_the_shared_result(self):
        gateway, resources = self.work.gateway, self.work.resources
        gate = gateway.gate
        gate.set_limit(1)
        gateway.set_focus({"client": "window_A", "sequence": 1, "tool": "cataract"})
        order, waiting = [], threading.Event()
        original_wait = gate.condition.wait
        original_query = gateway.connection.records.get_visit_cases
        def wait(timeout=None):
            waiting.set()
            return original_wait(timeout)
        def query(mrn):
            order.append(mrn)
            return original_query(mrn)
        with patch.object(gate.condition, "wait", side_effect=wait), \
                patch.object(gateway.connection.records, "get_visit_cases", side_effect=query):
            with gate.slot():
                self.launch("older", lambda: resources.visits("TEST001"), kind="analysis")
                self.assertTrue(waiting.wait(2))
                self.launch("producer", lambda: resources.visits("TEST002"), kind="analysis")
                with resources.condition:
                    self.assertTrue(resources.condition.wait_for(lambda: len(resources.pending) == 1, 2))
                self.launch("consumer", lambda: resources.visits("TEST002"), kind="review")
                self.wait_subscribers(2)
                gateway.set_focus({"client": "window_A", "sequence": 2, "tool": "review"})
            for thread in self.threads:
                thread.join(3)
            self.assertEqual(self.errors, {})
            self.assertEqual(self.results["consumer"].source, "shared")
            self.assertEqual(self.results["consumer"].producer_task_id, "producer")
            self.assertEqual(resources.visits("TEST002").source, "cache")
        self.assertEqual(order, ["TEST002", "TEST001"])

    def test_focused_subscriber_promotes_an_existing_network_ticket_not_another_request(self):
        gateway, resources = self.work.gateway, self.work.resources
        gate = gateway.gate
        gate.set_limit(1)
        order, queued, waiting = [], threading.Event(), threading.Event()
        original_wait = gate.condition.wait
        original_query = gateway.connection.records.get_visit_cases
        def wait(timeout=None):
            if any(ticket.kind == "analysis" for ticket in gate._queue):
                waiting.set()
            return original_wait(timeout)
        def query(mrn):
            order.append(mrn)
            return original_query(mrn)
        def independent():
            with gate.slot(owner=gateway, kind="retina", background=True, yielding=queued):
                order.append("independent")
        with patch.object(gate.condition, "wait", side_effect=wait), \
                patch.object(gateway.connection.records, "get_visit_cases", side_effect=query):
            with gate.slot():
                self.launch("independent", independent)
                self.assertTrue(queued.wait(2))
                self.launch("producer", lambda: resources.visits("TEST001"), kind="analysis")
                self.assertTrue(waiting.wait(2))
                self.launch("consumer", lambda: resources.visits("TEST001"), kind="review")
                self.wait_subscribers(2)
                gateway.set_focus({"client": "window_A", "sequence": 1, "tool": "review"})
            for thread in self.threads:
                thread.join(3)
        self.assertEqual(self.errors, {})
        self.assertEqual(order, ["TEST001", "independent"])
        self.assertEqual(self.results["consumer"].source, "shared")

    def test_cancelled_producer_stops_lending_its_tool_priority_to_pending_work(self):
        resources = self.work.resources
        entered, release, cancel = threading.Event(), threading.Event(), threading.Event()
        order = []
        def block():
            entered.set()
            self.assertTrue(release.wait(5))
            return "active"
        def read(key):
            return self.unit(key=key, fetch=lambda: order.append(key) or key)
        self.work.gateway.set_focus({"client": "window_A", "sequence": 1, "tool": "review"})
        self.launch("active", lambda: self.unit(key="active", fetch=block))
        try:
            self.assertTrue(entered.wait(2))
            self.launch("older", lambda: read("older"), kind="analysis")
            with resources.condition:
                self.assertTrue(resources.condition.wait_for(lambda: len(resources.pending) == 1, 2))
            producer = self.launch("producer", lambda: read("shared"), kind="review", cancel=cancel)
            with resources.condition:
                self.assertTrue(resources.condition.wait_for(lambda: len(resources.pending) == 2, 2))
            self.launch("consumer", lambda: read("shared"), kind="analysis")
            self.wait_subscribers(2)
            cancel.set()
            producer.join(2)
            self.assertIsInstance(self.errors.pop("producer", None), Cancelled)
        finally:
            release.set()
        for thread in self.threads:
            thread.join(3)
        self.assertEqual(self.errors, {})
        self.assertEqual(order, ["older", "shared"])
        self.assertEqual(self.results["consumer"].source, "shared")

    def test_cancelled_interactive_subscriber_releases_the_background_network_reservation(self):
        gateway, resources = self.work.gateway, self.work.resources
        gate = gateway.gate
        gate.set_limit(1)
        gateway.wait_timeout = 3
        waiting, cancel = threading.Event(), threading.Event()
        original_wait = gate.condition.wait
        def wait(timeout=None):
            waiting.set()
            return original_wait(timeout)
        def read():
            return resources.visits("TEST001")
        with patch.object(gate.condition, "wait", side_effect=wait), gate.slot():
            producer = self.launch("producer", read, kind="analysis")
            self.assertTrue(waiting.wait(2))
            consumer = self.launch("consumer", read, kind="review", foreground=True, cancel=cancel)
            self.wait_subscribers(2)
            cancel.set()
            consumer.join(1)
            self.assertIsInstance(self.errors.pop("consumer", None), Cancelled)
        producer.join(3)
        self.assertEqual(self.errors, {})
        self.assertEqual(self.results["producer"].source, "network")

    def test_network_slot_admission_rechecks_pending_foreground_before_sending(self):
        gate = self.work.gateway.gate
        gate.maximum = 1
        entered, order = threading.Event(), []
        original_wait = gate.condition.wait
        original_query = self.work.gateway.connection.records.get_visit_cases
        def waiting(timeout=None):
            entered.set()
            return original_wait(timeout)
        def query(mrn):
            order.append(mrn)
            return original_query(mrn)
        holder = gate.slot()
        holder.__enter__()
        released = False
        try:
            with patch.object(gate.condition, "wait", side_effect=waiting), \
                    patch.object(self.work.gateway.connection.records, "get_visit_cases", side_effect=query):
                self.launch("background", lambda: self.work.resources.visits("TEST001"))
                self.assertTrue(entered.wait(2))
                # Keep the gate condition locked until capacity becomes free,
                # forcing the waiter to leave its while loop directly on wake.
                with gate.condition:
                    self.launch("foreground", lambda: self.work.resources.visits("TEST002"), foreground=True)
                    with self.work.resources.condition:
                        self.assertTrue(self.work.resources.condition.wait_for(
                            lambda: any(value.priority for value in self.work.resources.pending), timeout=2))
                    holder.__exit__(None, None, None)
                    released = True
                for thread in self.threads:
                    thread.join(3)
            self.assertEqual(self.errors, {})
            self.assertEqual(order, ["TEST002", "TEST001"])
        finally:
            if not released:
                holder.__exit__(None, None, None)


if __name__ == "__main__":
    unittest.main()
