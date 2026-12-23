"""Synthetic SOAP excerpts only. Scheduled OP time is distinct from arrival time."""
import unittest

from vghks_bot.surgery import is_op_header, parse_surgery


class SurgeryTimingTests(unittest.TestCase):
    def test_marker_boundaries_and_fullwidth_text(self):
        for header in ("#OP CATA", "# op VT", "\tP： #   OP: PPV", "＃　Ｏｐ：ＣＡＴＡ"):
            self.assertTrue(is_op_header(header), header)
        for header in ("#OPD", "# OPEN", "# OP-note", "# Arrange", "past #OP", "#\nOP"):
            self.assertFalse(is_op_header(header), header)
        item = parse_surgery("Ｐ：＃　ｏｐ　ｖｔ＋ｍｐ　ＯＳ　ｏｎ　１１６／３／１５　０８：３０")
        self.assertEqual((item["procedure"], item["laterality"]), ("VT+MP", "OS"))
        self.assertEqual((item["date_iso"], item["scheduled_time"]), ("2027-03-15", "08:30"))

    def test_explicit_date_and_optional_time_on_title(self):
        for suffix, raw, clock in (
            ("on 2027-03-15 08:30", "2027-03-15", "08:30"),
            ("20270315 0830", "20270315", "08:30"),
            ("@ 1160315 00:00", "1160315", "00:00"),
            ("@116.3.15 2359", "116.3.15", "23:59"),
            ("on 2027/03/15", "2027/03/15", ""),
            ("116-3-15", "116-3-15", ""),
        ):
            with self.subTest(suffix=suffix):
                item = parse_surgery(f"#OP CATA OD (IOL ZCB00 +20.0 T-0.25) {suffix}")
                self.assertEqual((item["scheduled_date"], item["date_iso"], item["scheduled_time"]),
                                 (raw, "2027-03-15", clock))
                self.assertEqual((item["procedure"], item["laterality"], item["iol"], item["target"]),
                                 ("CATA", "OD", "ZCB00 +20.0", "-0.25"))

    def test_only_a_labelled_continuation_can_supply_the_date(self):
        for label in ("- OP date:", "- 手術日期：", "• op DATE:"):
            with self.subTest(label=label):
                item = parse_surgery(
                    f"# OP PPV OS\n{label} 2027/03/15 08:30\n- TEL: 0900-000-001 #123\n"
                    "#FU on 2027/04/05 13:00\n- OP date: 2027/04/06"
                )
                self.assertEqual(item["procedure"], "")
                self.assertEqual(item["laterality"], "OS")
                self.assertEqual((item["date_iso"], item["scheduled_time"]), ("2027-03-15", "08:30"))
                self.assertEqual(item["tel"], "0900-000-001 #123")

    def test_tag_boundaries_preserve_the_surgery_slot_but_exclude_other_contacts(self):
        item = parse_surgery("#OP LENSX+CATA OD on 2028/02/29 0800 TEL: 20270315 #123"
                             " #FU on 20280301 09:00 TEL: 20280101")
        self.assertEqual((item["date_iso"], item["scheduled_time"]), ("2028-02-29", "08:00"))
        self.assertEqual(item["tel"], "20270315 #123")
        item = parse_surgery("#OP CATA OD 20270315\r\n- 報到時間: 0730\r\n#FU\r\n- TEL: 20270316")
        self.assertEqual((item["date_iso"], item["scheduled_time"], item["tel"]),
                         ("2027-03-15", "", ""))

    def test_no_schedule_for_invalid_uncertain_or_conflicting_evidence(self):
        for suffix in (
            "on 20270229", "on 1160230", "on 2027/13/1", "on 2027-03/15",
            "20270315 24:00", "on 20270315 0960", "on 20270315 9:3", "on 20270315 09:30?",
            "on 20270315 08:30 10:30", "on 20270315 or 20270316 08:30",
            "0930 20270315 1015", "0930\n- OP date: 20270315 10:15",
            "on 20270315\n- OP date: 20270316", "on 20270315 0930\n- 手術日期: 20270315 1030",
            "on 20270315\n- cancelled", "取消 20270315", "待定 20270315", "改期至 20270315",
            "TBD 20270315", "rescheduled on 20270315", "on 20270315\n- 手術日期：待定",
            "on 20270315 0830\n- OP time: 11:30", "on 20270315 0830\n- 手術時間：09:00",
            "post-op check 20270315 0800", "術後 20270315 0900",
            "09:30", "T-0.50", "TEL: 20270315", "FU on 20270315", "報到時間 20270315 0830",
            "\n- TEL: 20270315", "\n20270315 08:30", "\n- 回診日期: 20270315",
            "\n# FU on 20270315\n- OP date: 20270315", "\n\n- OP date: 20270315",
            "\nS: subjective\n- 手術日期：20270315", "#FU on 20270315",
        ):
            with self.subTest(suffix=suffix):
                item = parse_surgery("# OP CATA OD " + suffix)
                self.assertEqual((item["scheduled_date"], item["date_iso"], item["scheduled_time"]),
                                 ("", "", ""))

    def test_time_and_date_are_not_lens_models(self):
        for marker in ("# Arrange", "#OP"):
            for token in ("09:30", "0830", "20270315", "116/03/15", "2027-03-15 09:30"):
                with self.subTest(marker=marker, token=token):
                    self.assertEqual(parse_surgery(f"{marker} CATA OD ({token})")["iol"], "")

    def test_old_arrange_does_not_gain_new_scheduling_forms_or_output_keys(self):
        for suffix in ("on 20270315 08:30", "20270315", "on 1160315", "\n- OP date: 20270315"):
            with self.subTest(suffix=suffix):
                item = parse_surgery("# Arrange CATA OD " + suffix)
                self.assertEqual(item["date_iso"], "")
                self.assertNotIn("scheduled_time", item)
        self.assertEqual(parse_surgery("# Arrange CATA OD on 116/3/15")["date_iso"], "2027-03-15")
