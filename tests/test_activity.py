"""Account-local identifiers for old and current crawler records."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from vghks_bot import activity
from vghks_bot.activity import search
from vghks_bot.bot import BotApplication
from vghks_bot.selftest_bot import BotSyntheticSDK, wait_task
from vghks_bot.settings import Settings


class ActivityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = BotApplication(Settings(), Path(directory.name), BotSyntheticSDK)
        self.addCleanup(self.app.close)
        self.account = self.app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = self.app.workspace(self.account)
        self.db = self.work.review.db

    def task(self, kind, **params):
        key = uuid4().hex
        self.db.save("task", {"id": key, "account_id": self.account, "kind": kind, "name": kind,
                              "status": "completed", "created_at": "2026-12-07T08:00:00", **params})
        return key

    def rows(self, **params):
        return {row["id"]: row for row in search(self.work, params)["tasks"]}

    def test_six_background_runs_remain_distinguishable_live_archived_and_offline(self):
        analysis = self.work.analysis
        mrns = [f"0000{i:03d}" for i in range(1, 7)]
        cohort = analysis.save_cohort({"source": "manual", "name": "合成清單", "account_id": self.account,
                                       "mrns": ",".join(mrns)})
        expected = {}
        for mrn in mrns:
            state, _, _ = analysis.start({"cohort_id": cohort["id"], "modules": ["cataract"],
                                          "mrn": mrn}, enqueue=False)
            key = state.data["id"]
            expected[key] = mrn
            self.assertEqual(self.rows(q=key)[key]["mrn"], mrn)
            # Legacy journals had neither module names nor patient numbers.
            state.data.pop("modules")
            state.data.pop("name")
            state.update(status="completed")
            analysis.finish(state)
            self.work.states.pop(key)
        self.work.idle.set()
        analysis.save_cohort({"id": cohort["id"], "name": "已變更清單", "remove_mrns": mrns[1:]})
        self.app.logout(self.account)
        self.app.offline(self.account)
        with patch.object(self.work.store, "load", side_effect=AssertionError("decoded patient journals")):
            rows = self.rows(system="進階工具")
            self.assertEqual({key: row["mrn"] for key, row in rows.items()}, expected)
            self.assertEqual({row["analysis_name"] for row in rows.values()}, {"白內障術前分析"})
            self.assertEqual(set(self.rows(q=mrns[5])), {key})
        self.assertNotIn("mrn", self.work.store.metadata(key))
        self.assertNotIn("activity_label", self.work.history()["runs"][0])
        self.assertNotIn("activity_label", self.work.diagnostics.query({"task_id": key})["task"])
        other = self.app.login({"username": "OTHER", "password": "synthetic"})["account"]["id"]
        self.assertEqual(search(self.app.workspace(other), {"q": mrns[5]})["total"], 0)

    def test_batch_preview_and_search_cover_hidden_members_and_leave_contacts_private(self):
        members = [{"mrn": f"TEST00{i}", "name": f"合成病人{i}", "account_id": self.account,
                    "national_id": "A123456789", "contact": "CONTACT-SECRET"} for i in range(1, 7)]
        review = self.task("review", members=members, cutoff="2026-11-02")
        refresh = self.task("review", members=members, refresh_mrn="TEST006")
        child = self.task("history", resource="numeric", mrn="TEST006", review_task_id=review)
        group = uuid4().hex
        self.work.analysis.store.save_document("analysis_cohorts", {"id": group, "name": "合成", "members": members})
        state, _, _ = self.work.analysis.start({"cohort_id": group, "modules": ["retina", "surgery"],
                                               "start": "2025-01-02", "end": "2025-03-04"}, enqueue=False)
        state.update(status="completed")
        self.work.analysis.finish(state)
        run = state.data["id"]
        self.work.states.pop(run)
        self.work.idle.set()
        rows = self.rows(q="test006")
        self.assertEqual(set(rows), {review, refresh, child, run})
        for key in (review, run):
            self.assertNotIn("mrn", rows[key])
            self.assertIn("6 位病人 · TEST001、TEST002、TEST003 等", rows[key]["activity_label"])
            self.assertNotIn("TEST006", rows[key]["activity_label"])
        self.assertNotIn("members", rows[run])
        self.assertEqual(rows[refresh]["mrn"], "TEST006")
        self.assertEqual(set(self.rows(q="合成病人6", system="進階工具")), {run})
        self.assertEqual(set(self.rows(q="2025-01-02 ～ 2025-03-04")), {run})
        self.assertNotIn("CONTACT-SECRET", json.dumps(rows))
        self.assertNotIn("A123456789", json.dumps(rows))

    def test_resolve_only_exposes_verified_results_not_raw_or_failed_inputs(self):
        key = self.work.review.start({"kind": "resolve", "identifier_kind": "national_id",
                                      "identifiers": "A123456789"})["task_id"]
        wait_task(self.work, key)
        failed = self.task("resolve", identifiers=["B123456789"], identifier_kind="national_id")
        self.db.item(failed, "B123456789", {"status": "error", "mrn": "UNVERIFIED"})
        batch = self.task("resolve", identifiers=["A", "B", "C", "D"])
        for index, raw in enumerate("ABCD"):
            self.db.item(batch, raw, {"status": "resolved", "mrn": f"LOCAL{index}", "input": raw})
        rows = self.rows()
        self.assertEqual(rows[key]["mrn"], "NEW000")
        self.assertEqual(set(self.rows(q="LOCAL3")), {batch})
        self.assertNotIn("LOCAL3", rows[batch]["activity_label"])
        self.assertNotIn("mrn", rows[failed])
        self.assertNotIn("activity_label", self.db.get("task", key))
        for secret in ("A123456789", "B123456789", "UNVERIFIED", "0900000000"):
            self.assertNotIn(secret, json.dumps(rows))
            self.assertFalse(self.rows(q=secret))

    def test_unsafe_legacy_identifiers_are_not_displayed_or_searchable(self):
        invalid = "A123456789"
        parent = self.task("review", members=[{"mrn": invalid, "name": "UNVERIFIED"}])
        child = self.task("profile", mrn=invalid, patient_name="UNVERIFIED", review_task_id=parent)
        independent = self.task("numeric", mrn="AB12345678")
        refresh = self.task("review", members=[{"mrn": "LOCAL1"}], refresh_mrn="MISSING")
        rows = self.rows()
        self.assertEqual(rows[parent]["members"], [])
        self.assertEqual(rows[refresh]["mrn"], "LOCAL1")
        self.assertNotIn("單人更新", rows[refresh]["activity_label"])
        for key in (parent, child, independent):
            self.assertIn("#" + key[:8], rows[key]["activity_label"])
            self.assertNotIn("mrn", rows[key])
        for secret in (invalid, "AB12345678", "UNVERIFIED", "MISSING"):
            self.assertNotIn(secret, json.dumps(rows))
            self.assertFalse(self.rows(q=secret))

    def test_analysis_requires_matching_cohort_and_account_and_skips_unsafe_values(self):
        runs = []
        for case in ("foreign", "mismatch", "invalid", "missing", "glaucoma"):
            key, group = uuid4().hex, uuid4().hex
            runs.append({"id": key, "kind": "analysis", "cohort_id": group, "counts": {"patients_total": 1}})
            if case != "missing":
                member = {"mrn": "A123456789" if case == "invalid" else "SYNTHETIC",
                          "account_id": "other" if case == "foreign" else self.account}
                self.work.analysis.store.save_document("analysis_runs", {
                    "id": key, "cohort_id": uuid4().hex if case == "mismatch" else group, "members": [member],
                    "options": {"modules": ["glaucoma"], "start": "2024-01-01", "end": "2026-01-15"}})
        with patch.object(self.work, "history", return_value={"runs": runs}):
            self.assertEqual(set(self.rows(q="synthetic")), {key})
            self.assertFalse(self.rows(q="A123456789"))
            rows = self.rows()
        self.assertEqual(rows[key]["mrn"], "SYNTHETIC")
        self.assertEqual(rows[key]["activity_label"], "2024-01-01 ～ 2026-01-15")
        for run in runs[:-1]:
            self.assertNotIn("mrn", rows[run["id"]])
            self.assertIn("#" + run["id"][:8], rows[run["id"]]["activity_label"])

    def test_other_activity_uses_structured_scopes_and_searchable_short_ids(self):
        self.db.save("approval_case", {"id": "1001", "case": {"reference": {"apply_seq": "1001"},
                                                              "mrn": "CASE001", "fields": {"comment": "SECRET"}}})
        case = self.task("approval_case", apply_seq="1001", parts=["detail", "orders"])
        query = self.task("approval_search", filters={"mrn": "TEST002", "start_date": "2026-01-01",
                                                      "end_date": "2026-01-21", "query": "SECRET"})
        invalid = self.task("approval_search", filters={"mrn": "A123456789"})
        sync = self.task("approval_sync", automatic=True, case_total=12)
        single = self.task("approval_refresh", references=["1001"])
        follow = self.task("approval_refresh", references=["1001", "1002"])
        options = self.task("approval_options", department="70")
        schedule = self.task("surgery_schedule", department="OPH")
        salary = self.task("earnings_capture", reports=[{"kind": "payroll", "period": "202602"}],
                           earnings_scope="SECRET")
        for kind in ("numeric", "registrations", "profile"):
            self.task(kind, mrn="TARGET")
        self.task("review", account_id="other", members=[{"mrn": "FOREIGN"}])
        rows = self.rows()
        self.assertEqual(rows[case]["mrn"], "CASE001")
        self.assertEqual(rows[single]["mrn"], "CASE001")
        self.assertNotIn("mrn", rows[follow])
        self.assertEqual(rows[query]["mrn"], "TEST002")
        self.assertIn("2026-01-01 ～ 2026-01-21", rows[query]["activity_label"])
        self.assertNotIn("mrn", rows[invalid])
        for key, text in ((sync, "排程 · 同步 12 件"), (follow, "追蹤 2 件"), (options, "科別 70"),
                          (schedule, "科別 OPH"), (salary, "202602")):
            self.assertIn(text, rows[key]["activity_label"])
            self.assertEqual(set(self.rows(q="#" + key[:8])), {key})
        self.assertEqual(len(self.rows(q="target")), 3)
        self.assertTrue(any(row.get("session") and "登入 · #" in row["activity_label"] for row in rows.values()))
        for secret in ("SECRET", "A123456789", "FOREIGN"):
            self.assertNotIn(secret, json.dumps(rows))

    def test_normal_polls_only_project_the_selected_page_and_keep_clinic_ranges(self):
        runs = [{"id": uuid4().hex, "kind": "list", "start": "2026-01-01", "end": "2026-01-31",
                 "counts": {"patients_total": 15}, "created_at": "2026-01-01"} for _ in range(12)]
        with (patch.object(self.work, "history", return_value={"runs": runs}),
              patch.object(activity, "_label_rows", wraps=activity._label_rows) as project):
            rows = self.rows(system="門診系統", offset=4, limit=3)
            self.assertEqual(len(rows), 3)
            self.assertEqual([len(call.args[1]) for call in project.call_args_list], [3])
            for key, row in rows.items():
                self.assertEqual(row["activity_label"], f"2026-01-01 ～ 2026-01-31 · 15 位病人 · #{key[:8]}")
            self.assertEqual(len(self.rows(q="2026-01-31")), 12)
