"""Integration checks for fresh-source bindings, manual edits and interrupted writes."""
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from analysis_fixtures import MemorySheets, book_fixture, literal, soap_record

from vghks_bot.analysis import Analysis
from vghks_bot.analysis_store import digest
from vghks_bot.bot import BotApplication
from vghks_bot.google_sheets import SheetUnavailable
from vghks_bot.scanner import Cancelled
from vghks_bot.selftest_bot import BotSyntheticSDK
from vghks_bot.settings import Settings, today
from vghks_bot.sheet_identity import header_columns
from vghks_bot.sheet_plan import cell_text, entries
from vghks_bot.sheet_sync_core import SheetSyncCore
from vghks_bot.sheet_sync_state import read_sync_state
from vghks_bot.surgery_candidates import candidates


class Documents:
    def __init__(self):
        self.values = {}

    def save_document(self, table, value):
        self.values[table, value["id"]] = copy.deepcopy(value)

    def documents(self, table):
        return [copy.deepcopy(v) for (t, _), v in self.values.items() if t == table]

    def unresolved_automatic_sources(self):
        return {key for row in self.documents("sheet_previews") if row.get("automatic")
                and row["status"] in {"applying", "uncertain"} for key in row["source_records"]}


class SyncCoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Documents()
        self.core = SheetSyncCore(SimpleNamespace(store=self.store, app=SimpleNamespace(settings=Settings())))
        book = book_fixture()
        names = ["病歷號", "姓名", "TEL", "醫院", "Tag", "Condition", "日期", "Plan", "心得", "CalendarEventId"]
        book["sheets"].append({"properties": {"sheetId": 102, "title": "FU",
                               "gridProperties": {"rowCount": 100, "columnCount": 10}},
                               "rows": [[literal(n) for n in names]], "merges": []})
        self.client = MemorySheets(book)
        self.record = soap_record("0000003")
        self.scan = SimpleNamespace(check_cancel=lambda: None)

    def run_sync(self, records=None):
        return self.core.automatic(self.client, records or [self.record], "cohort", self.scan)

    def row(self):
        return next(e for sheet in self.client.book["sheets"] if sheet["properties"]["title"].isdigit()
                    for e in entries(sheet)
                    if e["kind"] == "patient" and e["fields"]["mrn"] == "0000003")

    def test_cancelling_before_send_allows_clean_replan(self):
        def cancel_before_send():
            if any(v["status"] == "applying" for v in self.store.documents("sheet_previews")):
                raise Cancelled()

        self.scan.check_cancel = cancel_before_send
        with self.assertRaises(Cancelled):
            self.run_sync()
        self.assertEqual(self.client.writes, 0)
        self.assertEqual([row["status"] for row in self.store.documents("sheet_previews")], ["cancelled"])
        self.scan.check_cancel = lambda: None
        self.assertEqual(self.run_sync()["updated"], 1)

    def test_multi_patient_unchanged_run_reads_the_book_once(self):
        records = [soap_record(f"{n:07d}") for n in range(3, 6)]
        self.assertEqual(self.run_sync(records)["updated"], len(records))
        with patch.object(self.client, "read", wraps=self.client.read) as read:
            result = self.run_sync(records)
        self.assertEqual(result["updated"], 0)
        self.assertFalse(result["pending"])
        read.assert_called_once()

    def test_manual_route_wins_while_iol_changes_and_id_binding_survives(self):
        result = self.run_sync()
        self.assertEqual(result["updated"], 1, result)
        entry = self.row()
        self.assertEqual(cell_text(entry["row"][1]), "")
        entry["row"][1] = literal("高榮")
        uid = entry["sync_id"]
        day = self.client.book["sheets"][0]["rows"][entry["day_index"]]
        day[0] = literal("2026/10/12 Mon")
        day[1] = literal("聯醫")
        entry["row"][0] = literal("09:30")
        entry["row"][22] = literal("stable-calendar-id")
        self.record["soap"] = self.record["soap"].replace("SN60WF", "DIB00")
        self.record["soap_structure"]["assessment_plan"] = self.record["soap"]
        result = self.run_sync()
        self.assertEqual(self.row()["fields"]["iol"], "DIB00", result)
        self.assertEqual(self.row()["route"]["date"], "2026-10-12")
        self.assertEqual(self.row()["route"]["hospital"], "聯醫")
        self.assertEqual(cell_text(self.row()["row"][1]), "高榮")
        self.assertEqual(self.row()["sync_id"], uid)
        self.assertEqual(cell_text(self.row()["row"][0]), "09:30")
        self.assertEqual(cell_text(self.row()["row"][22]), "stable-calendar-id")
        self.record["soap"] = self.record["soap"].replace("20260930", "20261019")
        self.record["soap_structure"]["assessment_plan"] = self.record["soap"]
        result = self.run_sync()
        self.assertEqual(self.row()["route"]["date"], "2026-10-12", result)
        self.assertTrue(any("人工位置" in p["reason"] for p in result["pending"]), result)

    def test_monthly_patient_hospital_formula_is_preserved_during_soap_updates(self):
        self.run_sync()
        entry = self.row()
        self.assertEqual(cell_text(entry["row"][1]), "")
        formula = {"userEnteredValue": {"formulaValue": '="聯醫"'}, "formattedValue": "聯醫"}
        entry["row"][1] = copy.deepcopy(formula)
        self.record["soap"] = self.record["soap"].replace("SN60WF", "DIB00")
        self.record["soap_structure"]["assessment_plan"] = self.record["soap"]
        result = self.run_sync()
        self.assertEqual(result["updated"], 1, result)
        self.assertEqual(self.row()["fields"]["iol"], "DIB00")
        self.assertEqual(self.row()["row"][1], formula)

    def test_manual_field_is_preserved_and_deleted_binding_does_not_recreate(self):
        self.run_sync()
        entry = self.row()
        entry["row"][10] = literal("MANUAL-LENS")
        self.record["soap"] = self.record["soap"].replace("SN60WF", "DIB00")
        self.record["soap_structure"]["assessment_plan"] = self.record["soap"]
        result = self.run_sync()
        self.assertEqual(self.row()["fields"]["iol"], "MANUAL-LENS")
        self.assertTrue(result["pending"])
        self.client.book["sheets"][0]["rows"][self.row()["index"]] = []
        result = self.run_sync()
        self.assertEqual(result["updated"], 0)
        self.assertTrue(any("已綁定" in p["reason"] for p in result["pending"]))

    def test_op_manual_and_automatic_agree_and_keep_op_time_out_of_arrival(self):
        for marker in ("# OP", "#OP", "＃ＯＰ"):
            text = (f"P: {marker} CATA OS on 2026/09/30 08:30\n- TEL: 0900-000-001\n"
                    "# FUNDUS\n- TEL: 0900-000-002\n# OPD appointment")
            self.record["soap_structure"]["assessment_plan"] = self.record["soap"] = text
            row, = candidates([self.record], structured_only=True)
            self.assertEqual(row["fields"]["date"], "2026-09-30")
            self.assertEqual(row["fields"]["tel"], "0900-000-001")
            self.assertNotIn("08:30", row["fields"].values())
            self.assertIn("08:30", row["sources"][0]["excerpt"])
            result = self.run_sync()
            self.assertFalse(result["pending"], result)
            self.assertEqual(self.row()["fields"]["tel"], "0900-000-001")
            self.assertEqual(self.row()["route"]["date"], "2026-09-30")
            self.assertEqual(cell_text(self.row()["row"][0]), "")
            if marker == "# OP":
                self.assertEqual(result["updated"], 1)
                uid = self.row()["sync_id"]
            self.assertEqual(self.row()["sync_id"], uid)

    def test_legacy_alone_is_manual_only_and_never_updates_an_op_binding(self):
        old = soap_record("0000003", marker="# Arrange", scheduled="20261012")
        self.assertEqual(len(candidates([old], structured_only=True)), 1)
        self.assertEqual(self.run_sync([old])["updated"], 0)
        self.assertEqual(self.client.writes, 0)
        self.assertEqual(self.run_sync()["updated"], 1)
        before = self.client.writes
        self.assertEqual(self.run_sync([old])["updated"], 0)
        self.assertEqual(self.client.writes, before)
        self.assertEqual(self.row()["route"]["date"], "2026-09-30")

    def seed_legacy_booking(self):
        old = soap_record("0000003", marker="# Arrange")
        source, = candidates([old], structured_only=True)
        self.assertEqual(source["sources"][0]["source_key"], digest([old["id"], "assessment_plan", 0]))
        proposal = {"id": source["id"], "fields": source["fields"], "source_fields": source["fields"],
                    "source_records": [old["id"]], "source_bindings": source["sources"],
                    "new_event": True, "destination": {"date": "2026-09-30", "hospital": "高榮"}}
        preview = self.core.build_manual(self.client.read(), self.client.key, [proposal])
        self.client.write(preview["requests"])
        return self.row()["sync_id"]

    def test_same_legacy_event_adopts_op_in_place_before_later_reschedule(self):
        uid = self.seed_legacy_booking()
        self.row()["row"][0] = literal("09:15")
        for day in ("20260930", "20261012"):
            record = soap_record("0000003", marker="#OP", scheduled=day + " 11:30", target="-1.00")
            result = self.run_sync([record])
            self.assertFalse(result["pending"], result)
            self.assertEqual(self.row()["sync_id"], uid)
            self.assertEqual(self.row()["fields"]["target"], "-1.00")
            self.assertEqual(cell_text(self.row()["row"][0]), "09:15")
            self.assertEqual(len(read_sync_state(self.client.book)["states"]), 1)
        self.assertEqual(self.row()["route"]["date"], "2026-10-12")

    def test_changed_legacy_event_cannot_move_or_recreate_a_row_on_marker_change(self):
        uid = self.seed_legacy_booking()
        old = soap_record("0000003", marker="# Arrange")["soap"]
        new = soap_record("0000003", marker="#OP", scheduled="20261012")["soap"]
        for text in (old + "\n" + new, new + "\n" + old, new):
            self.record["soap"] = self.record["soap_structure"]["assessment_plan"] = text
            result = self.run_sync()
            self.assertTrue(result["pending"], result)
            self.assertEqual(result["updated"], 0)
            self.assertEqual(self.row()["sync_id"], uid)
            self.assertEqual(self.row()["route"]["date"], "2026-09-30")
        self.row()["row"].clear()
        writes = self.client.writes
        self.assertTrue(self.run_sync()["pending"])
        self.assertEqual(self.client.writes, writes)

    def test_fu_uses_explicit_marker_and_keeps_permanent_binding(self):
        record = soap_record("0000004")
        record["soap"] = "# FU synthetic followup"
        record["soap_structure"]["assessment_plan"] = record["soap"]
        result = self.run_sync([record])
        self.assertEqual(result["updated"], 1, result)
        sheet = next(s for s in self.client.book["sheets"] if s["properties"]["title"] == "FU")
        cols = header_columns(sheet)
        row = sheet["rows"][1]
        self.assertEqual(cell_text(row[cols["Tag"]]), "FU")
        for label in ("TEL", "Condition", "日期", "Plan", "心得"):
            self.assertFalse(cell_text(row[cols[label]]))
        row[cols["Tag"]] = literal("人工分類")
        row[cols["Plan"]] = literal("人工補填")
        self.assertEqual(self.run_sync([record])["updated"], 0)
        self.assertEqual(len(sheet["rows"]), 2)
        self.assertEqual(cell_text(row[cols["Plan"]]), "人工補填")
        sheet["rows"][1] = []
        self.assertEqual(self.run_sync([record])["updated"], 0)
        self.assertEqual(len(sheet["rows"]), 2)

    def test_timeout_after_commit_does_not_create_duplicate(self):
        self.client.timeout_after_commit = True
        result = self.run_sync()
        self.assertTrue(result["pending"])
        self.client.timeout_after_commit = False
        writes = self.client.writes
        result = self.run_sync()
        self.assertEqual(self.client.writes, writes)
        self.assertTrue(result["pending"])
        self.assertEqual(len([e for e in entries(self.client.book["sheets"][0])
                              if e["kind"] == "patient" and e["fields"]["mrn"] == "0000003"]), 1)

    def test_wrong_patient_uid_is_pending_and_shared_state_contains_no_soap(self):
        self.run_sync()
        shared = read_sync_state(self.client.book)["states"]
        self.assertTrue(shared)
        self.assertNotIn("# OP", repr(shared))
        self.assertNotIn("SN60WF", repr(shared))
        self.row()["row"][2] = literal("0000009")
        result = self.run_sync()
        self.assertEqual(result["updated"], 0)
        self.assertTrue(any("病人不符" in p["reason"] for p in result["pending"]))

    def test_manual_preview_override_records_original_soap_separately(self):
        from vghks_bot.surgery_candidates import candidates

        source = candidates([self.record], structured_only=True)[0]
        fields = {**source["fields"], "date": "2026-10-12", "iol": "MANUAL-LENS"}
        proposal = {"id": source["id"], "fields": fields, "source_fields": source["fields"],
                    "source_records": [self.record["id"]], "source_bindings": source["sources"],
                    "new_event": True, "destination": {"date": "2026-10-12", "hospital": "聯醫"}}
        preview = self.core.build_manual(self.client.read(), self.client.key, [proposal])
        self.client.write(preview["requests"])
        result = self.run_sync()
        self.assertEqual(self.row()["fields"]["iol"], "MANUAL-LENS", result)
        self.assertEqual(self.row()["route"]["date"], "2026-10-12")
        self.assertEqual(self.row()["route"]["hospital"], "聯醫")

    def test_multiple_intermediate_sources_quarantine_old_single_binding(self):
        self.run_sync()
        original = self.record["soap"]
        self.record["soap"] += "\n\n#OP CATA OD (IOL DIB00 T-0.50) on 20261012"
        self.record["soap_structure"]["assessment_plan"] = self.record["soap"]
        self.assertTrue(self.run_sync()["pending"])
        self.record["soap"] = original.replace("20260930", "20261012")
        self.record["soap_structure"]["assessment_plan"] = self.record["soap"]
        result = self.run_sync()
        self.assertTrue(any("多段" in p["reason"] for p in result["pending"]), result)
        self.assertEqual(self.row()["route"]["date"], "2026-09-30")

    def test_unchanged_hourly_scan_does_not_write_another_batch(self):
        self.run_sync()
        self.run_sync()  # normalizes the source route to the newly assigned block
        writes = self.client.writes
        self.run_sync()
        self.assertEqual(self.client.writes, writes)

    def test_new_encounter_different_date_is_not_implicitly_rescheduling_an_old_event(self):
        self.run_sync()
        self.record = soap_record("0000003", day="2026-10-10", scheduled="20261019")
        result = self.run_sync()
        self.assertEqual(self.row()["route"]["date"], "2026-09-30", result)
        self.assertTrue(any("不同就診來源" in p["reason"] for p in result["pending"]), result)

    def test_manual_draft_does_not_invent_an_observed_source_date(self):
        from vghks_bot.surgery_candidates import candidates

        fields = {**candidates([self.record])[0]["fields"], "date": "2026-10-12"}
        proposal = {"id": "manual", "fields": fields, "source_fields": {"mrn": fields["mrn"], "name": fields["name"], "date": ""},
                    "source_records": [], "new_event": True,
                    "destination": {"date": "2026-10-12", "hospital": "高榮"}}
        preview = self.core.build_manual(self.client.read(), self.client.key, [proposal])
        self.client.write(preview["requests"])
        result = self.run_sync()
        self.assertEqual(self.row()["route"]["date"], "2026-10-12", result)
        self.assertTrue(any("人工位置" in p["reason"] for p in result["pending"]), result)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        BotSyntheticSDK.calls = []
        self.app = BotApplication(Settings(), Path(self.temp.name), BotSyntheticSDK)
        key = self.app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = self.app.workspace(key)
        self.work.analysis.google.public = Mock(return_value={"configured": True})
        self.work.analysis.automatic_sheet_sync = Mock(return_value={"updated": 0, "pending": []})

    def tearDown(self):
        self.app.close()
        self.temp.cleanup()

    def use_memory_sheet(self):
        # Drive the due check ourselves. Keep the queue, review, planning,
        # write and readback paths real, replacing only the external services.
        self.app.scheduler_stop.set()
        client = MemorySheets()
        analysis = self.work.analysis
        analysis.automatic_sheet_sync = Analysis.automatic_sheet_sync.__get__(analysis)
        analysis.google.public.return_value = {"configured": True, "spreadsheet_id": client.key}
        analysis.client_factory = lambda: client
        return client

    def sync_today(self, plans, *, scheduled):
        from dataclasses import replace

        from async_helpers import wait_workspace_task
        from vghks_sdk import SoapRecord

        sdk = self.work.gateway.connection

        def visit(mrn):
            return [replace(sdk.visits(mrn)[0], case_no="CURRENT", doctor_card=sdk.card)]

        def soap(case):
            self.assertEqual(case.patient_mrn, sdk.context)
            subjective = "#OP VT OS on 20261012"
            plan = plans[case.patient_mrn]
            return SoapRecord(case, (subjective, plan), subjective=subjective,
                              assessment_plan=plan, present_sections=("S", "AP"))

        sdk.records.get_visit_cases = visit
        sdk.records.get_soap = soap
        sync = self.work.sheet_sync
        previous = sync.settings().get("last_task")
        if scheduled:
            sync.settings({"enabled": True})
            sync.schedule()
            key = sync.settings()["last_task"]
        else:
            key = sync.run()["task_id"]
        self.assertNotEqual(key, previous)
        task = wait_workspace_task(self.work, key)
        self.assertEqual(task["status"], "completed", task["message"])
        self.assertEqual({item["mrn"]: item["records"][0]["soap_structure"]["assessment_plan"]
                          for item in task["items"]}, plans)
        return sync.status()["last_result"]["updated"]

    def test_scheduled_and_immediate_sync_write_both_op_forms_and_keep_fu_binding(self):
        client = self.use_memory_sheet()
        plans = {"TEST001": "#OP CATA OD (IOL SN60WF) on 20260930 08:30\n#FU 3 months",
                 "TEST002": "# OP CATA OS (IOL SN60WF) on 20260930 09:00"}

        def check_rows(lens, fu_mrns, arrival):
            surgeries = [row for sheet in client.book["sheets"] if sheet["properties"]["title"].isdigit()
                         for row in entries(sheet) if row["kind"] == "patient" and row["fields"]["mrn"] in plans]
            self.assertCountEqual([row["fields"]["mrn"] for row in surgeries], plans)
            for row in surgeries:
                self.assertEqual(row["fields"]["iol"], lens)
                self.assertEqual(row["route"]["date"], "2026-09-30")
                self.assertEqual(cell_text(row["row"][0]), arrival, "OP time must not become arrival time")
                self.assertTrue(row["sync_id"])
            fu = next(sheet for sheet in client.book["sheets"] if sheet["properties"]["title"] == "FU")
            cols = header_columns(fu)
            self.assertCountEqual([(cell_text(row[cols["病歷號"]]), cell_text(row[cols["Tag"]]))
                                   for row in fu["rows"][1:]], [(mrn, "FU") for mrn in fu_mrns])
            fu_ids = {cell_text(row[cols["病歷號"]]): cell_text(row[cols["ScheduleSyncId"]])
                      for row in fu["rows"][1:]}
            return {row["fields"]["mrn"]: row for row in surgeries}, fu_ids

        self.assertEqual(self.sync_today(plans, scheduled=True), 3)
        original, first_fu = check_rows("SN60WF", ["TEST001"], "")
        for row in original.values():
            row["row"][0] = literal("07:15")
        plans = {mrn: text.replace("SN60WF", "DIB00") for mrn, text in plans.items()}
        plans["TEST002"] += "\n# FU 6 months"
        self.assertEqual(self.sync_today(plans, scheduled=False), 3)
        updated, next_fu = check_rows("DIB00", plans, "07:15")
        for mrn in plans:
            self.assertEqual(updated[mrn]["sync_id"], original[mrn]["sync_id"])
        self.assertTrue(first_fu["TEST001"])
        self.assertEqual(next_fu["TEST001"], first_fu["TEST001"])

    def test_schedule_and_immediate_sync_ignore_arrange_opd_and_subjective_op(self):
        client = self.use_memory_sheet()
        plans = {"TEST001": "# Arrange CATA OD on 20260930", "TEST002": "#OPD CATA OS on 20260930"}
        before = client.read()
        for scheduled in (True, False):
            with self.subTest(scheduled=scheduled):
                self.assertEqual(self.sync_today(plans, scheduled=scheduled), 0)
                self.assertEqual(client.writes, 0)
                self.assertEqual(client.read(), before)

    def test_each_run_fetches_own_today_list_and_fresh_soap_and_offline_does_not_queue(self):
        for _ in range(2):
            self.work.sheet_sync.run()
            self.assertTrue(self.work.idle.wait(10))
        history = self.work.sheet_sync.status()["history"]
        self.assertEqual(len(history), 2)
        self.assertEqual(self.work.analysis.automatic_sheet_sync.call_count, 2)
        self.assertTrue(all(r["date"] == today().isoformat()
                            for call in self.work.analysis.automatic_sheet_sync.call_args_list
                            for r in call.args[0]))
        self.work.sheet_sync.settings({"enabled": True, "interval_minutes": 60})
        self.work.gateway.online = False
        self.work.sheet_sync.schedule()
        self.assertFalse(self.work.sheet_sync.status()["running"])

    def test_incomplete_source_stays_pending_until_targeted_retry(self):
        original = self.work.review.patient
        incomplete = []

        def fail_first(task, member, state):
            result = original(task, member, state)
            if incomplete or not result["records"]:
                return result
            incomplete.append(member["mrn"])
            return {**result, "status": "partial", "attempts": [*result["attempts"],
                    {"status": "forbidden", "message": "synthetic source denied"}]}

        with patch.object(self.work.review, "patient", side_effect=fail_first):
            key = self.work.sheet_sync.run()["task_id"]
            self.assertTrue(self.work.idle.wait(10))
        sync = self.work.sheet_sync
        status = sync.status()
        self.assertEqual(self.work.review.task(key, summary=True)["status"], "partial")
        issue = next(row for row in status["pending"] if row.get("kind") == "source" and row["mrn"] == incomplete[0])
        self.assertEqual(issue["mrn"], incomplete[0])
        self.assertIn("synthetic source denied", issue["reason"])
        self.assertTrue(issue["can_retry"])
        self.assertTrue(all(r["mrn"] != issue["mrn"] for call in
                            self.work.analysis.automatic_sheet_sync.call_args_list for r in call.args[0]))
        self.work.analysis.automatic_sheet_sync.reset_mock()
        with patch.object(self.work.review, "patient", wraps=original) as patient:
            retry = sync.review({"id": issue["id"], "action": "retry_source"})["task_id"]
            self.assertTrue(self.work.idle.wait(10))
        self.assertEqual([call.args[1]["mrn"] for call in patient.call_args_list], incomplete)
        self.assertEqual(self.work.review.task(retry, summary=True)["status"], "completed")
        self.assertFalse(any(row["id"] == issue["id"] for row in sync.status()["pending"]))
        self.assertEqual(sync.settings()["next_run_at"], status["settings"]["next_run_at"])
        with self.assertRaisesRegex(ValueError, "待確認"):
            sync.review({"id": issue["id"], "action": "retry_source"})

    def test_google_outage_retains_sources_and_explicit_retry_does_not_need_hospital_login(self):
        from vghks_bot.sheet_sync import SheetSync

        self.work.analysis.automatic_sheet_sync.side_effect = SheetUnavailable("Google synthetic outage")
        self.work.sheet_sync.run()
        self.assertTrue(self.work.idle.wait(10))
        status = SheetSync(self.work).status()
        self.assertTrue(status["last_result"]["deferred"])
        self.assertEqual(len(status["deferred"]), 1)
        saved = status["deferred"][0]
        self.assertTrue(self.work.analysis.store.document("analysis_cohorts", saved["cohort_id"])["members"])
        self.work.gateway.online = False
        self.work.analysis.automatic_sheet_sync.side_effect = None
        result = self.work.sheet_sync.retry({"id": saved["id"]})
        self.assertFalse(result.get("deferred"))
        self.assertFalse(self.work.sheet_sync.status()["deferred"])
        count = self.work.analysis.automatic_sheet_sync.call_count
        self.work.sheet_sync.retry({"id": saved["id"]})
        self.assertEqual(self.work.analysis.automatic_sheet_sync.call_count, count)

    def test_offline_saved_batch_rejects_changed_source_and_changed_spreadsheet(self):
        self.work.analysis.google.public.return_value = {"configured": True, "spreadsheet_id": "synthetic-original"}
        self.work.analysis.automatic_sheet_sync.side_effect = SheetUnavailable("synthetic outage")
        self.work.sheet_sync.run()
        self.assertTrue(self.work.idle.wait(10))
        saved = self.work.sheet_sync.status()["deferred"][0]
        self.work.analysis.google.public.return_value = {"configured": True, "spreadsheet_id": "synthetic-other"}
        with self.assertRaisesRegex(ValueError, "設定已改變"):
            self.work.sheet_sync.retry({"id": saved["id"]})
        self.work.analysis.google.public.return_value = {"configured": True, "spreadsheet_id": "synthetic-original"}
        cohort = self.work.analysis.store.document("analysis_cohorts", saved["cohort_id"])
        record = next(s["record"] for m in cohort["members"] for s in m["handoff_sources"])
        changed = {**record, "soap": record["soap"] + "\nChanged synthetic SOAP"}
        self.work.store.library.save_record(changed, "TEST", "synthetic")
        with self.assertRaisesRegex(ValueError, "版本已變更"):
            self.work.sheet_sync.retry({"id": saved["id"]})
        self.assertEqual(self.work.analysis.automatic_sheet_sync.call_count, 1)

    def test_retry_settings_race_never_retargets_saved_sources_and_recovers_on_original_sheet(self):
        self.work.analysis.google.public.return_value = {"configured": True, "spreadsheet_id": "synthetic-original"}
        self.work.analysis.automatic_sheet_sync.side_effect = SheetUnavailable("synthetic outage")
        self.work.sheet_sync.run()
        self.assertTrue(self.work.idle.wait(10))
        saved = self.work.review.db.all("sheet_sync_deferred")[0]
        # Use the real lock/client boundary, but only an in-memory client and
        # synthetic core. No service-account material or network is accessed.
        self.work.analysis.automatic_sheet_sync = Analysis.automatic_sheet_sync.__get__(self.work.analysis)
        client = MemorySheets(book_fixture())
        client.key = "synthetic-other"
        client.read = Mock(side_effect=AssertionError("wrong sheet must not be read"))

        def changed_client():
            self.assertTrue(self.work.analysis.sheet_busy)
            self.assertTrue(self.app.sheet_lock.locked())
            self.work.analysis.google.public.return_value = {"configured": True, "spreadsheet_id": client.key}
            return client

        self.work.analysis.client_factory = Mock(side_effect=changed_client)
        self.work.gateway.online = False
        with patch.object(SheetSyncCore, "automatic", return_value={"updated": 0, "pending": []}) as automatic:
            result = self.work.sheet_sync.retry({"id": saved["id"]})
            self.assertTrue(result["deferred"])
            automatic.assert_not_called()
            client.read.assert_not_called()
            self.assertEqual(client.writes, 0)
            blocked = self.work.review.db.get("sheet_sync_deferred", saved["id"])
            self.assertEqual(blocked["status"], "blocked")
            for field in ("spreadsheet_id", "cohort_id", "source_versions", "created_at"):
                self.assertEqual(blocked[field], saved[field], field)
            with self.assertRaisesRegex(ValueError, "設定已改變"):
                self.work.sheet_sync.retry({"id": saved["id"]})
            self.assertEqual(self.work.analysis.client_factory.call_count, 1)
            # Restoring the original destination permits a fresh re-plan of
            # the same intent, without hospital login or evidence replacement.
            client.key = "synthetic-original"
            self.work.analysis.google.public.return_value = {"configured": True, "spreadsheet_id": client.key}
            self.work.analysis.client_factory.side_effect = None
            self.work.analysis.client_factory.return_value = client
            result = self.work.sheet_sync.retry({"id": saved["id"]})
            self.assertFalse(result.get("deferred"))
            automatic.assert_called_once()
            completed = self.work.review.db.get("sheet_sync_deferred", saved["id"])
            self.assertEqual(completed["status"], "completed")
            for field in ("spreadsheet_id", "cohort_id", "source_versions", "created_at"):
                self.assertEqual(completed[field], saved[field], field)
            self.assertEqual(result["created_at"], saved["created_at"])

    def test_automatic_sheet_sync_without_expected_destination_keeps_existing_call_contract(self):
        client = MemorySheets(book_fixture())
        analysis = SimpleNamespace(sheet_operation=lambda callback: callback(client))
        state = SimpleNamespace(check_cancel=lambda: None)
        with patch.object(SheetSyncCore, "automatic", return_value={"updated": 0, "pending": []}) as automatic:
            result = Analysis.automatic_sheet_sync(analysis, [], "synthetic-cohort", state)
        self.assertEqual(result["updated"], 0)
        automatic.assert_called_once_with(client, [], "synthetic-cohort", state)

    def test_handoff_version_change_before_preview_is_rejected_and_draft_is_explicit(self):
        record = soap_record("0000003")
        self.work.store.library.save_record(record, "TEST", "synthetic")
        current = self.work.store.library.get_record(record["id"])
        cohort = {"id": "a" * 32, "name": "handoff", "members": [{"mrn": "0000003", "name": "test",
            "account_id": self.work.account_id, "handoff_sources": [{"record_id": record["id"],
                "version": digest([current["soap"], current.get("soap_structure")]), "record": current}]}]}
        self.work.analysis.store.save_document("analysis_cohorts", cohort)
        candidate = self.work.analysis.surgery_candidates({"cohort_id": cohort["id"]})["candidates"][0]
        record["soap"] += "\n- Plan: new version"
        self.work.store.library.save_record(record, "TEST", "synthetic")
        with self.assertRaisesRegex(ValueError, "版本"):
            self.work.analysis.proposals({"cohort_id": cohort["id"], "proposals": [{"id": candidate["id"]}]})
        draft = self.work.analysis.surgery_draft({"cohort_id": cohort["id"], "mrn": "0000003"})["candidate"]
        self.assertTrue(draft["manual"])
        self.assertEqual(draft["fields"]["mrn"], "0000003")
        with self.assertRaisesRegex(ValueError, "填妥"):
            self.work.analysis.proposals({"cohort_id": cohort["id"], "proposals": [{"id": draft["id"]}]})

    def test_manual_handoff_fu_requires_no_surgery_fields_and_keeps_fixed_minimal_values(self):
        record = soap_record("0000004")
        record["soap"] = "#FU synthetic followup\nSynthetic plan"
        record["soap_structure"]["assessment_plan"] = record["soap"]
        self.work.store.library.save_record(record, "TEST", "synthetic")
        current = self.work.store.library.get_record(record["id"])
        cohort = {"id": "b" * 32, "name": "FU handoff", "members": [{"mrn": record["mrn"],
            "name": "test", "account_id": self.work.account_id,
            "handoff_sources": [{"record_id": record["id"], "record": current}]}]}
        self.work.analysis.store.save_document("analysis_cohorts", cohort)
        rows = self.work.analysis.surgery_candidates({"cohort_id": cohort["id"]})["candidates"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "fu")
        proposals = self.work.analysis.proposals({"cohort_id": cohort["id"],
            "proposals": [{"id": rows[0]["id"], "fields": rows[0]["fields"]}]})
        self.assertEqual(proposals[0]["fields"], {"mrn": record["mrn"], "name": record["name"],
                                                "hospital": "高榮", "tag": "FU"})
        self.assertTrue(proposals[0]["source_bindings"][0]["source_version"])
        override = self.work.analysis.proposals({"cohort_id": cohort["id"],
            "proposals": [{"id": rows[0]["id"], "fields": {"hospital": "聯醫"}}]})
        self.assertEqual(override[0]["fields"]["hospital"], "聯醫")
        for updates in ({"date": "2026-10-12"}, {"tag": "manual"}):
            with self.assertRaisesRegex(ValueError, "FU 只新增"):
                self.work.analysis.proposals({"cohort_id": cohort["id"],
                    "proposals": [{"id": rows[0]["id"], "fields": updates}]})
        changed = {**record, "soap": record["soap"] + "\nchanged"}
        self.work.store.library.save_record(changed, "TEST", "synthetic")
        with self.assertRaisesRegex(ValueError, "版本"):
            self.work.analysis.proposals({"cohort_id": cohort["id"], "proposals": [{"id": rows[0]["id"]}]})
