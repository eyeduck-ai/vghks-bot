"""Synthetic account workspaces. No hospital session or patient data."""
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from async_helpers import HOLD_TIMEOUT, drain_workspace, wait_event, wait_until
from node_ui import requires_node, run_node_ui
from vghks_sdk import VisitCase
from vghks_sdk.models import (
    BinaryAsset,
    ClinicalOrder,
    NumericReport,
    NumericTable,
    PacsImageRef,
    PacsStudy,
    PacsStudyRef,
    PatientSurgeryRecord,
    SurgeryHistoryFilter,
)

from vghks_bot.analysis_numeric import (
    exam_name,
    extract_tables,
    glaucoma_exam,
    has_measurement_history,
)
from vghks_bot.bot import BotApplication
from vghks_bot.glaucoma import handle
from vghks_bot.review import case_key
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings, timestamp, today
from vghks_bot.task_manager import task_kind

MRN = "TEST001"
OTHER = "TEST002"


class EyeSDK(BotSyntheticSDK):
    def __init__(self, settings):
        super().__init__(settings)
        self.orders.get_order_history = self.orders_history
        self.orders.get_pacs_study = self.study
        self.orders.download_pacs_image = self.image
        self.revision_id = "1"
        self.delayed = False
        self.executed = today().isoformat()

    def visits(self, mrn):
        self.context = mrn
        self.calls.append((self.card, "index", mrn))
        return [VisitCase(mrn, today() - timedelta(days=offset), "O", key, code, section)
                for key, offset, code, section in [
                    ("OLD", 800, "70", "眼科"), ("OTHER", 1, "71", "內科"),
                    ("FIRST", 10, "70", "眼科"), ("ONE", 3, "70", "眼科上午"),
                    ("TWO", 3, "70", "眼科下午"), ("FUTURE", -1, "70", "眼科")]]

    def orders_history(self, mrn, filters, *, verified_cases):
        self.calls.append((self.card, "orders", mrn, filters.category))
        return [ClinicalOrder(mrn, case, "O", name, (today() - timedelta(days=3)).isoformat(),
                              "" if self.delayed else self.executed,
                              status="未執行" if self.delayed else "已執行",
                              pacs_ref=PacsStudyRef(mrn, code + self.revision_id))
                for name, case, code in [
                    ("Microsonography", "ONE", "OCT"),
                    ("Visual field octopus (Hunphrey)", "TWO", "VF"),
                    ("Fundus Color Photo Picture, eac", "TWO", "COLOR"),
                    ("FAG", "ONE", "FAG"), ("Intravitreous injection", "ONE", "IVI"),
                    ("Microsonography", "OTHER", "OTHER")]]

    def study(self, ref):
        self.calls.append((self.card, "study", ref.mrn, ref.request_no))
        return PacsStudy(ref, tuple(PacsImageRef(ref.mrn, ref.request_no, uid=str(n))
                                    for n in (1, 2)), "IMAGES_AVAILABLE")

    def image(self, ref):
        self.calls.append((self.card, "image", ref.mrn, ref.request_no, ref.uid))
        return BinaryAsset(b"\xff\xd8\xff" + (ref.request_no + ref.uid).encode() + b"\xff\xd9", "image/jpeg")


class GlaucomaQueueTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        EyeSDK.calls = []
        self.app = BotApplication(Settings(), Path(directory), EyeSDK)
        self.addCleanup(self.app.close)
        self.key = self.app.login({"username": "EYE", "password": "synthetic"})["account"]["id"]
        self.work = self.app.workspace(self.key)
        self.sdk = self.work.gateway.connection
        self.analysis = self.work.analysis
        self.queue = self.analysis.glaucoma_queue
        self.queue.delay = lambda *_: 0
        self.group(MRN)

    def group(self, mrns):
        cohort = self.analysis.save_cohort({"name": "合成", "account_id": self.key, "mrns": mrns, "source": "manual"})
        self.scope = {"cohort_id": cohort["id"], "mrn": MRN}

    def action(self, action="start", **values):
        return self.analysis.handle("glaucoma/queue", {**self.scope, "action": action, **values})

    def finish(self):
        wait_until(lambda: self.queue.snapshot()["state"] == "completed", label="eye queue completed")
        drain_workspace(self.work)

    def calls(self, kind):
        return [event[2:] for event in EyeSDK.calls if event[1] == kind]

    def reports(self):
        return [report for day in handle(self.work, "read", self.scope)["dates"] for report in day["reports"]]

    def test_background_handoff_downloads_all_members_without_opening_a_patient(self):
        self.group(f"{MRN} {OTHER}")
        result = self.work.review.handoff({"source_module": "cataract", "source_cohort_id": self.scope["cohort_id"],
                                           "module": "glaucoma", "mrns": [MRN, OTHER]})
        scope = {"cohort_id": result["cohort"]["id"]}
        self.queue.handle({**scope, "action": "pause"})
        request = {**scope, "action": "start", "background": True}
        self.assertEqual(self.queue.handle(request)["state"], "paused")
        self.assertFalse(self.calls("orders"))
        self.queue.handle({**scope, "action": "resume"})
        self.finish()
        self.assertTrue(self.queue.status(scope)["ready"])
        self.assertEqual({row[0] for row in self.calls("image")}, {MRN, OTHER})
        before = list(EyeSDK.calls)
        self.queue.handle(request)
        self.finish()
        self.assertEqual(EyeSDK.calls, before)

    @requires_node
    def test_overnight_patient_selection_and_manual_range_controls(self):
        run_node_ui("glaucoma_intake_ui.js", timeout=10)

    def test_latest_va_and_pressure_history_skips_duplicate_reads_but_preserves_all_soap(self):
        first, extra, latest = [(today() - timedelta(days=n)).isoformat() for n in (10, 6, 3)]
        tables = (NumericTable("Va", ("日期", "OD"), ((first, "0.6"), (latest, "0.8"))),
                  NumericTable("IOP-pneumo", ("日期", "OS"), ((first, "18"), (extra, "16"))),
                  NumericTable("IOP-recheck", ("日期", "OS"), ((first, "15"),)))
        with patch.object(self.sdk.records, "get_numeric_report",
                          side_effect=lambda case: NumericReport(case, tables)) as read:
            self.action()
            self.finish()
            read.assert_called_once()
            case = read.call_args.args[0]
            self.assertEqual(case.visit_date.isoformat(), latest)
            self.assertEqual(self.work.resources.case_numeric(MRN, case).source, "cache")
            self.assertCountEqual(self.calls("soap"), [(MRN, key) for key in ("FIRST", "ONE", "TWO")])
            self.assertFalse(self.calls("numeric-history"))
            rows = handle(self.work, "read", self.scope)["dates"]
            values = {row["date"]: [m["raw"] for m in row["measurements"]] for row in rows}
            self.assertCountEqual(values[first], ["0.6", "18", "15"])
            self.assertEqual(values[extra], ["16"])
            self.assertEqual(values[latest], ["0.8"])
            self.action("refresh", start="", end="")
            self.finish()
            read.assert_called_once()
            self.assertIn((MRN, "OLD"), self.calls("soap"))
            old = next(c for c in self.work.review.cases(MRN)[0] if c.case_no == "FIRST")
            self.assertIsNone(self.work.resources.cached_numeric(self.work, MRN, old))

    def test_short_latest_table_keeps_looking_until_both_histories_are_available(self):
        def response(case):
            day = case.visit_date
            dates = [day] if case.case_no == "ONE" else [day, day - timedelta(days=7)]
            return NumericReport(case, tuple(
                NumericTable(exam, ("日期", "OD"), tuple((d.isoformat(), value) for d in dates))
                for exam, value in (("Va", "0.8"), ("IOP", "14"))))

        with patch.object(self.sdk.records, "get_numeric_report", side_effect=response) as read:
            self.action()
            self.finish()
            self.assertEqual([c.args[0].case_no for c in read.call_args_list], ["ONE", "TWO"])
            self.assertIn((MRN, "FIRST"), self.calls("soap"))

    def test_incomplete_or_undated_history_keeps_fallback(self):
        day = "2025-02-10"
        va = {"title": "Va", "headers": ["日期", "OD"], "rows": [[day, "0.5"], ["2025-01-10", "0.4"]]}
        report = {"case": {"visit_date": day}, "tables": [va]}
        self.assertTrue(has_measurement_history(report, day, day))
        self.assertFalse(has_measurement_history(report, day, day, glaucoma=True))
        for headers, rows in [
            (["日期", "OD"], [[day, "10"], [day, "11"]]),
            (["日期", "OD"], [[day, "10"], ["2025-02-11", "11"]]),
            (["日期", "OD"], [[day, "10"], ["2025-01-10", "--"]]),
            (["日期", "OD"], [[day, "10"], ["2025-01-10", "11"], ["?", "12"]]),
            (["日期", "眼壓"], [[day, "10"], ["2025-01-10", "11"]]),
            (["OD"], [["10"], ["11"]]),
        ]:
            with self.subTest(headers=headers, rows=rows):
                report["tables"] = [va, {"title": "IOP", "headers": headers, "rows": rows}]
                self.assertFalse(has_measurement_history(report, day, day, glaucoma=True))

    def test_header_facts_are_limited_to_local_cohort_fields(self):
        store = self.analysis.store
        group = store.document("analysis_cohorts", self.scope["cohort_id"])
        group["members"][0].update(name="合成病人", birthday="1962-03-01", sex="女", age=63, phone="private")
        store.save_document("analysis_cohorts", group)
        previous = EyeSDK.calls.copy()
        person, = self.queue.status(self.scope)["members"]
        self.assertEqual((person["name"], person["birthday"], person["sex"], person["age"]),
                         ("合成病人", "1962-03-01", "女", 63))
        self.assertNotIn("phone", person)
        self.assertEqual(EyeSDK.calls, previous)

    def test_glaucoma_batch_read_and_refresh_do_not_query_approvals(self):
        with patch.object(self.sdk, "reviews") as reviews, patch.object(
                self.sdk.auth, "check", wraps=self.sdk.auth.check) as check:
            self.action()
            self.finish()
            self.assertTrue(self.reports())
            self.action("refresh", start="", end="")
            self.finish()
            self.assertTrue(self.reports())
            self.assertEqual(reviews.mock_calls, [])
            for call in check.call_args_list:
                self.assertEqual(call.kwargs["only"], ("prq",))
            self.assertFalse(any(event[1].startswith("review-") for event in EyeSDK.calls))

    def test_glaucoma_fetches_only_the_exam_and_projects_completed_procedures_from_indexes(self):
        visit = (today() - timedelta(days=3)).isoformat()
        done = today().isoformat()
        surgery = (today() - timedelta(days=1)).isoformat()
        orders = [ClinicalOrder(MRN, case, "O", name, visit, done, status=status,
                                pacs_ref=PacsStudyRef(MRN, code))
                  for name, code, case, status in [
                      ("Pachometry", "CCT", "ONE", "完成"),
                      ("Laser Iridotomy OD", "LASER", "ONE", "完成 (已執行)"),
                      ("Laser Iridotomy OS", "PENDING", "TWO", "未排程"),
                      ("Iridotomy", "OTHER", "OTHER", "完成")]]
        with patch.object(self.sdk.orders, "get_order_history", return_value=orders), \
                patch.object(self.sdk.records, "get_surgery_history", return_value=[
                    PatientSurgeryRecord(MRN, surgery, "Trabeculectomy OS"),
                    PatientSurgeryRecord(MRN, visit, "Trabeculotomy OU"),
                    PatientSurgeryRecord(MRN, visit, "Prior trabeculectomy OD")]) as history:
            self.action()
            self.finish()
            view = handle(self.work, "read", self.scope)
            self.assertEqual(self.calls("study"), [(MRN, "CCT")])
            report, = self.reports()
            self.assertEqual((report["kind"], report["date"], len(report["images"])), ("pachometry", done, 2))
            events = [e for d in view["dates"] for e in d["events"]]
            self.assertCountEqual([(e["kind"], e["eye"], e["date"]) for e in events],
                                  [("trabeculectomy", "OS", surgery), ("iridotomy", "OD", done),
                                   ("iridotomy", "", done)])
            self.assertTrue(all(e["label"] in e["detail"] for e in events))
            self.assertEqual(len({e["id"] for e in events}), 3)
            self.assertEqual(handle(self.work, "read", self.scope)["dates"], view["dates"])
            history.assert_called_once_with(MRN, SurgeryHistoryFilter(lookback_days="all"))

    def test_eye_visits_and_requested_exams_from_all_departments_with_bidirectional_reuse(self):
        self.assertEqual(glaucoma_exam("Visual field octopus (Humphrey) OD"), "VF")
        self.assertEqual(glaucoma_exam("Fundus Colour Photo Picture, each"), "Color")
        self.assertEqual(glaucoma_exam("Visual field history"), "")
        self.assertEqual([exam_name(label) for label in ("IOP", "IOP – pneumo", "IOP-recheck")],
                         ["IOP", "IOP-pneumo", "IOP-recheck"])
        row, = extract_tables({"tables": [{"title": "IOP-pneumo", "headers": ["IOP OD", "IOP OS"],
                                           "rows": [["14", "15"]]}]}, "synthetic")
        self.assertEqual([cell["exam"] for cell in row["cells"]], ["IOP-pneumo", "IOP-pneumo"])
        first = next(c for c in self.work.review.cases(MRN)[0] if c.case_no == "FIRST")
        self.work.resources.soap(MRN, first)
        self.work.resources.case_numeric(MRN, first)
        EyeSDK.calls.clear()
        later = (datetime.fromisoformat(timestamp()) + timedelta(seconds=65)).isoformat()
        with patch("vghks_bot.library.timestamp", return_value=later):
            self.action()
            self.finish()
            for case in self.work.review.cases(MRN)[0]:
                if case.case_no in {"ONE", "TWO"}:
                    self.assertEqual(self.work.resources.soap(MRN, case).source, "cache")
                    self.assertEqual(self.work.resources.case_numeric(MRN, case).source, "cache")
                    self.assertTrue(self.analysis.store.record_exists(MRN, case_key(case)))
        self.assertEqual(self.calls("soap"), [(MRN, "ONE"), (MRN, "TWO")])
        self.assertEqual(len(self.calls("numeric")), 2)
        self.assertEqual(self.calls("orders"), [(MRN, "*")])
        self.assertEqual(self.calls("study"), [(MRN, "OCT1"), (MRN, "VF1"), (MRN, "COLOR1"), (MRN, "OTHER1")])
        self.assertEqual(len(self.calls("image")), 8)
        self.assertEqual(sum(row["kind"] == "oct" for row in self.reports()), 2)
        self.assertEqual({row["kind"] for row in self.reports()}, {"oct", "vf", "color"})
        self.assertTrue(all(row["date"] == today().isoformat() and row["complete"] for row in self.reports()))
        self.assertTrue(self.analysis.handle("glaucoma/status", self.scope)["ready"])
        EyeSDK.calls.clear()
        self.action()
        self.finish()
        self.assertFalse(EyeSDK.calls)
        self.action("pause")
        self.action("refresh", start="", end="")
        drain_workspace(self.work)
        self.assertEqual(self.queue.snapshot()["state"], "paused")
        self.assertEqual(self.calls("soap"), [(MRN, "OLD")])
        self.assertEqual(len(self.calls("numeric")), 1)
        self.assertFalse(self.calls("image"))
        self.assertFalse(self.calls("review-cases"))
        self.assertFalse(self.calls("numeric-history"))

    def test_delayed_execution_and_interrupted_replacement_keep_readable_images(self):
        self.sdk.delayed = True
        self.action()
        self.finish()
        self.assertFalse(self.calls("image"))
        self.sdk.delayed = False
        self.action("refresh")
        self.finish()
        old = {image["digest"] for report in self.reports() for image in report["images"]}
        self.assertEqual(len(old), 8)
        self.sdk.revision_id = "2"
        with patch.object(self.sdk.orders, "download_pacs_image", side_effect=ValueError("unavailable")):
            self.action("refresh")
            self.finish()
        self.assertEqual({image["digest"] for report in self.reports() for image in report["images"]}, old)
        self.assertFalse(any(report["complete"] for report in self.reports()))
        self.assertEqual(self.queue.status(self.scope)["members"][0]["status"], "partial")
        self.action("refresh")
        self.finish()
        self.assertTrue(all(report["complete"] for report in self.reports()))
        self.assertFalse(old.intersection(image["digest"] for report in self.reports() for image in report["images"]))

    def test_changed_execution_does_not_relabel_old_images_after_failed_download(self):
        self.sdk.executed += " 09:15"
        self.action()
        self.finish()
        self.assertEqual(sum(len(row["images"]) for row in self.reports()), 8)
        self.sdk.executed = today().isoformat() + " 13:40"
        self.sdk.revision_id = "2"
        with patch.object(self.sdk.orders, "download_pacs_image", side_effect=ValueError("unavailable")):
            self.action("refresh")
            self.finish()
        reports = self.reports()
        self.assertEqual(len(reports), 4)
        self.assertTrue(all(row["time"] == "13:40" and not row["complete"] and not row["images"] for row in reports))

    def test_recent_partial_result_stays_partial_when_opened_in_another_cohort(self):
        with patch.object(self.sdk.orders, "download_pacs_image", side_effect=ValueError("unavailable")):
            self.action()
            self.finish()
        self.assertEqual(self.queue.status(self.scope)["members"][0]["status"], "partial")
        first = self.scope
        self.group(MRN)
        EyeSDK.calls.clear()
        self.action()
        self.finish()
        self.assertFalse(EyeSDK.calls)
        status, = self.queue.status(self.scope)["members"]
        self.assertEqual((status["status"], status["ready"], status["attempted"]), ("partial", False, True))
        self.action("refresh")
        self.finish()
        self.assertEqual(self.queue.status(first)["members"][0]["status"], "completed")

    def test_same_day_addition_only_fetches_new_patient_and_manual_refresh_still_works(self):
        self.action()
        self.finish()
        morning = datetime.fromisoformat(timestamp()).replace(hour=8, minute=0)
        afternoon = morning + timedelta(hours=5)
        store = self.analysis.store
        marker = store.step(MRN, "glaucoma-coverage")
        with patch("vghks_bot.analysis_store.timestamp", return_value=morning.isoformat()):
            store.save_step(MRN, marker["key"], marker["kind"], marker["payload"], marker["account"], version=False)
        self.group(f"{MRN} {OTHER}")
        EyeSDK.calls.clear()
        with (patch("vghks_bot.tool_policy.timestamp", return_value=afternoon.isoformat()),
              patch("vghks_bot.bot_store.timestamp", return_value=afternoon.isoformat())):
            self.action()
            self.finish()
            self.assertEqual(self.calls("index"), [(OTHER,)])
            self.assertEqual(self.calls("orders"), [(OTHER, "*")])
            self.assertFalse(any(event[2:3] == (MRN,) for event in EyeSDK.calls))
        EyeSDK.calls.clear()
        self.action("refresh")
        self.finish()
        self.assertEqual(self.calls("orders"), [(MRN, "*")])
        self.assertFalse(self.calls("image"))

    def test_manual_older_range_preserves_completed_default_intake_on_append(self):
        self.action()
        self.finish()
        self.action("refresh", start=(today() - timedelta(days=900)).isoformat(),
                    end=(today() - timedelta(days=700)).isoformat())
        self.finish()
        self.assertTrue(self.queue.status(self.scope)["ready"])
        self.group(f"{MRN} {OTHER}")
        EyeSDK.calls.clear()
        self.action()
        self.finish()
        self.assertEqual(self.calls("orders"), [(OTHER, "*")])
        self.assertFalse(any(event[2:3] == (MRN,) for event in EyeSDK.calls))

    def test_yesterday_incomplete_scope_and_legacy_coverage_do_not_block_automatic_check(self):
        self.action()
        self.finish()
        store = self.analysis.store
        marker = store.step(MRN, "glaucoma-coverage")
        yesterday = (datetime.fromisoformat(timestamp()) - timedelta(days=1)).isoformat()
        for changes, stamp in [({}, yesterday), ({"order_scope": "ophthalmology"}, timestamp()),
                               ({"requested_start": today().isoformat()}, timestamp())]:
            with self.subTest(changes=changes), patch("vghks_bot.analysis_store.timestamp", return_value=stamp):
                store.save_step(MRN, marker["key"], marker["kind"], {**marker["payload"], **changes},
                                marker["account"], version=False)
                status, = self.queue.status(self.scope)["members"]
                self.assertFalse(status["ready"] or status["attempted"])

    def test_manual_recent_update_reads_only_the_appended_image(self):
        self.action()
        self.finish()
        study = self.sdk.orders.get_pacs_study

        def appended(ref):
            item = study(ref)
            if ref.request_no != "VF1":
                return item
            return PacsStudy(ref, (*item.images, PacsImageRef(ref.mrn, ref.request_no, uid="3")), "IMAGES_AVAILABLE")

        EyeSDK.calls.clear()
        with patch.object(self.sdk.orders, "get_pacs_study", side_effect=appended):
            self.action("refresh", start=today().isoformat(), end=today().isoformat())
            self.finish()
        self.assertEqual(self.calls("image"), [(MRN, "VF1", "3")])
        vf = next(report for report in self.reports() if report["kind"] == "vf")
        self.assertEqual(len(vf["images"]), 3)
        self.assertFalse(self.calls("soap"))
        self.assertFalse(self.calls("numeric"))
        EyeSDK.calls.clear()
        self.group(MRN)
        self.action()
        self.finish()
        self.assertFalse(EyeSDK.calls)

    def test_first_image_pause_resume_and_member_removal_guard(self):
        entered, release = threading.Event(), threading.Event()
        download = self.sdk.orders.download_pacs_image

        def block(ref):
            if ref.request_no == "OCT1" and ref.uid == "2":
                entered.set()
                wait_event(release, label="release synthetic image", timeout=HOLD_TIMEOUT)
            return download(ref)

        with patch.object(self.sdk.orders, "download_pacs_image", side_effect=block):
            self.action()
            try:
                wait_event(entered, label="second image started")
                report, = [row for row in self.reports() if row["kind"] == "oct" and row["images"]]
                self.assertFalse(report["complete"])
                self.assertEqual(len(report["images"]), 1)
                with self.assertRaises(ValueError):
                    self.queue.remove_members(self.scope["cohort_id"], {MRN}, lambda: self.fail("removed"))
                self.action("pause")
            finally:
                release.set()
            wait_until(lambda: not self.queue.snapshot()["active_mrn"], label="queue paused")
        self.assertEqual(self.queue.snapshot()["state"], "paused")
        self.action("resume")
        self.finish()
        self.assertEqual(len(self.calls("image")), 8)
        self.assertTrue(all(report["complete"] for report in self.reports()))

    def test_selected_patient_capture_keeps_running_as_more_images_arrive(self):
        self.group(f"{MRN} {OTHER}")
        entered, release = threading.Event(), threading.Event()
        worker = self.work.glaucoma_capture

        def recognize(*args, **kwargs):
            entered.set()
            wait_event(release, label="release OCR", timeout=HOLD_TIMEOUT)
            return {"status": "unknown", "metrics": []}

        with patch("vghks_bot.glaucoma_vision.analyze", side_effect=recognize) as reader:
            handle(self.work, "capture", dict(self.scope, command="select"))
            self.action()
            try:
                wait_event(entered, label="first image OCR")
                # Even a blocked model must not hold the download queue or the writer.
                self.finish()
                self.assertEqual(len(self.calls("image")), 16)
                self.assertEqual(self.queue.status(self.scope)["members"][0]["capture"], "running")
            finally:
                release.set()
            wait_until(lambda: worker.worker is None, label="all new images processed")
            self.assertEqual(reader.call_count, 6)
            self.assertFalse(self.analysis.store.steps(OTHER, "glaucoma_capture"))
            self.assertEqual(self.queue.status(self.scope)["members"][0]["capture"], "idle")

    def test_priority_and_two_focus_owners_cooperate_at_read_boundaries(self):
        self.group(f"{MRN} {OTHER}")
        entered, release = threading.Event(), threading.Event()
        numeric = self.sdk.records.get_numeric_report

        def block(case):
            if not entered.is_set():
                entered.set()
                wait_event(release, label="release synthetic numeric", timeout=HOLD_TIMEOUT)
            return numeric(case)

        with patch.object(self.sdk.records, "get_numeric_report", side_effect=block):
            self.action()
            try:
                wait_event(entered, label="initial numeric")
                self.action("prioritize", mrn=OTHER)
                self.work.gateway.set_focus({"client": "glaucoma_test", "sequence": 1, "tool": "cataract"})
                self.analysis.cataract_queue.delay = lambda *_: 0
                self.analysis.cataract_queue.handle({**self.scope, "action": "selected"})
            finally:
                release.set()
            self.finish()
        self.assertEqual(self.calls("numeric-history"), [(MRN,)])
        self.assertEqual(self.calls("orders")[0], (MRN, "*"))
        self.assertEqual(self.calls("study")[0][0], OTHER)
        self.assertEqual(self.calls("numeric").count((MRN,)), 3)
        self.assertEqual(self.calls("numeric").count((OTHER,)), 3)
        self.assertTrue(self.queue.status(self.scope)["ready"])

    def test_ownership_manual_dispatch_offline_and_logout(self):
        self.assertEqual(task_kind((None, None, {"analysis": {"options": {"modules": ["glaucoma"]}}})), "glaucoma")
        with self.assertRaises(ValueError):
            self.action(mrn=OTHER)
        with self.assertRaises(ValueError):
            self.action("refresh", mrn=OTHER)
        with self.assertRaises(ValueError):
            self.action("refresh", start="2040-04-03", end="2025-02-02")
        other = self.app.login({"username": "SYNTH", "password": "synthetic"})["account"]["id"]
        with self.assertRaises(ValueError):
            self.app.workspace(other).analysis.glaucoma_queue.status(self.scope)
        self.app.read_only = True
        try:
            self.assertFalse(self.queue.status(self.scope)["online"])
            with self.assertRaises(ValueError):
                self.action()
            with self.assertRaises(ValueError):
                self.action("refresh")
        finally:
            self.app.read_only = False
        self.action()
        self.finish()
        self.work.logout()
        self.assertEqual(self.queue.snapshot()["state"], "paused")
        with self.assertRaises(ValueError):
            self.action("resume")
