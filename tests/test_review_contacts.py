"""Synthetic telephone lines are local to one review detail response."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vghks_sdk.models import PatientBasicInfo

from vghks_bot.bot import BotApplication
from vghks_bot.review_contacts import review_contacts
from vghks_bot.selftest_bot import BotSyntheticSDK, wait_task
from vghks_bot.settings import Settings


def record(text, *, mrn="TEST001", day="2026-03-01", **sections):
    return {"mrn": mrn, "date": day, "soap": text, "soap_structure": {"assessment_plan": text, **sections}}


class TelephoneLineTests(unittest.TestCase):
    def phones(self, *records, **profile):
        return review_contacts({"mrn": "TEST001", "records": records, **profile})["ap_phones"]

    def test_only_structured_assessment_and_plan_lines_supply_numbers(self):
        both = {"mobile": "0900000001", "landline": "070000000"}
        self.assertEqual(self.phones(record("診斷\n- TEL: 0900-000-001 / 07-0000000\n後續處置")), both)
        self.assertEqual(self.phones(record("－ ｔｅｌ： （０７）０００００００／０９０００００００１")), both)
        self.assertEqual(self.phones(record("", assessment="TEL: (07) 000-0000", plan="- Tel: 0900 000 001")), both)
        self.assertEqual(self.phones(record("- TEL: 02-0000-0000 #123")), {"landline": "0200000000#123"})
        ignored = "TEL: 0900000002"
        self.assertEqual(self.phones({"mrn": "TEST001", "soap": ignored},
                                    record("", subjective=ignored, objective=ignored, blocks=[ignored])), {})

    def test_invalid_ambiguous_and_unrelated_sources_are_not_guessed(self):
        for text in ("Call 0900000001", "- HOTEL: 0900000001", "TEL:\n0900000001",
                     "TEL: A123456789", "TEL: 20260301", "TEL: 090000000", "TEL: 09000000011",
                     "TEL: 0900000001?", "TEL: 0900000001 (他人)", "TEL: <img src=0900000001>"):
            with self.subTest(text=text):
                self.assertEqual(self.phones(record(text)), {})
        tel = "TEL: 0900000001"
        self.assertEqual(self.phones(record(tel, mrn="OTHER"), {**record(tel), "case": {"mrn": "OTHER"}}), {})
        self.assertEqual(self.phones({**record(tel), "case": {"mrn": "ALIAS", "lookup_mrn": "TEST001"}}),
                         {"mobile": "0900000001"})
        old = record("TEL: 0900000002 / 07-0000000", day="2025-01-01")
        recent = record("TEL: 0900-000-001")
        self.assertEqual(self.phones(old, recent, record(tel)), {"mobile": "0900000001", "landline": "070000000"})
        self.assertEqual(self.phones(recent, record("TEL: 0900000003"), old), {"landline": "070000000"})

    def test_manual_contacts_take_precedence_per_type(self):
        soap = record("TEL: 0900000001 / 07-0000000")
        self.assertEqual(self.phones(soap, mobile_phone="0900000002", home_phone="07-0000001"),
                         {"mobile": "0900000001", "landline": "070000000"})
        self.assertEqual(self.phones(soap, basic_info_at="saved", phone="07-0000001"), {"mobile": "0900000001"})
        self.assertEqual(self.phones(soap, basic_info_at="saved", mobile_phone="0900000002"),
                         {"landline": "070000000"})
        self.assertEqual(self.phones(soap, basic_info_at="saved", mobile_phone="0900000002", home_phone="07-0000001"), {})


class ReviewContactScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = BotApplication(Settings(), Path(temp.name), BotSyntheticSDK)
        self.addCleanup(self.app.close)
        self.key = self.app.login({"username": "TEST", "password": "synthetic"})["account"]["id"]
        self.work = self.app.workspace(self.key)
        self.review = self.work.review
        self.mrn = "TEST001"

    def seed(self, key, mobile, *, review=None):
        review = review or self.review
        member = {"mrn": self.mrn, "name": "合成病人"}
        review.db.save("task", {"id": key, "account_id": review.app.account_id, "kind": "review",
                                "status": "completed", "members": [member]})
        review.db.item(key, self.mrn, {**member, "status": "ready",
                       "records": [record("- TEL: " + mobile + "/07-0000000")]})
        return {"id": key, "mrn": self.mrn}

    def test_no_extra_call_or_persistent_overlay_and_manual_update_changes_revision(self):
        values = self.seed("review", "0900000001")
        profile = self.review.db.save("profile", {"id": self.mrn, "mrn": self.mrn, "name": "合成病人",
                                                  "status": "resolved", "mobile_phone": "0900000002"})
        with patch.object(self.work, "sdk_factory", side_effect=AssertionError("opened SDK")):
            saved = self.review.db.item("review", self.mrn)
            before = self.review.pages.patient(values)
            person = before["patient"]
            self.assertEqual(person["ap_phones"], {"mobile": "0900000001", "landline": "070000000"})
            self.assertEqual(person["mobile_phone"], "0900000002")
            self.assertEqual(self.review.pages.patient({**values, "prefetch": True})["patient"], person)
            self.assertEqual(self.review.db.get("profile", self.mrn), profile)
            self.assertEqual(self.review.db.item("review", self.mrn), saved)
            for view in (self.review.pages.page(values), self.review.pages.selected("review", [self.mrn]),
                         self.review.results(values)):
                self.assertNotIn("ap_phones", view["patients"][0])
        response = PatientBasicInfo(self.mrn, "合成病人", phone="0900-000-003")
        with patch.object(self.work.gateway.connection.patients, "get_basic_info", return_value=response) as lookup:
            task = self.review.start({"kind": "profile", "mrn": self.mrn, "review_task_id": "review"})
            self.assertEqual(wait_task(self.work, task["task_id"])["status"], "completed")
            after = self.review.pages.patient(values)
            self.assertEqual(lookup.call_count, 1)
        self.assertNotEqual(before["revision"], after["revision"])
        self.assertEqual(after["patient"]["basic_phone_kind"], "mobile")
        self.assertEqual(after["patient"]["phone"], response.phone)
        self.assertEqual(after["patient"]["ap_phones"], {"landline": "070000000"})
        self.assertNotIn("ap_phones", self.review.read_profile({"mrn": self.mrn}))
        self.assertEqual(after["patient"]["records"], before["patient"]["records"])

    def test_same_chart_number_stays_bound_to_snapshot_account_and_membership(self):
        first = self.seed("first", "0900000001")
        second = self.seed("second", "0900000002")
        other = self.app.login({"username": "SECOND", "password": "synthetic"})["account"]["id"]
        foreign = self.app.workspace(other).review
        with self.assertRaises(ValueError):
            foreign.pages.patient(first)
        self.seed("first", "0900000003", review=foreign)
        self.app.logout(self.key)
        self.app.offline(self.key)
        self.assertEqual(self.review.pages.patient(first)["patient"]["ap_phones"]["mobile"], "0900000001")
        self.assertEqual(self.review.pages.patient(second)["patient"]["ap_phones"]["mobile"], "0900000002")
        self.assertEqual(foreign.pages.patient(first)["patient"]["ap_phones"]["mobile"], "0900000003")
        with self.assertRaises(ValueError):
            self.review.pages.patient({**first, "mrn": "MISSING"})
