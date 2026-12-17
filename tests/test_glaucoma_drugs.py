import copy
import unittest
from datetime import date

from vghks_sdk import VisitCase
from vghks_sdk.models import to_jsonable
from vghks_sdk.parsing import parse_soap_medications

from vghks_bot.glaucoma_drugs import medications
from vghks_bot.selftest_soap import synthetic_soap
from vghks_bot.soap_data import snapshot

DAY = "2026-09-21"


def mixed_record():
    case = VisitCase("TEST001", date.fromisoformat(DAY), "O", "ONE", "70", "眼科")
    record = snapshot(synthetic_soap(case, mixed_prescriptions=True))
    data = record["soap_structure"]
    blocks = [block.replace("SYNTHETIC DROP", "Cosopt Oph Sol")
                   .replace("SYNTHETIC CHRONIC DROP", "Azarga Eye Drops 5ml  ")
              for block in data["blocks"]]
    rows, periods, issues = parse_soap_medications(blocks)
    data.update(blocks=blocks, medications=to_jsonable(rows), chronic_prescription_periods=to_jsonable(periods),
                parsing_issues=to_jsonable(issues))
    return record


class GlaucomaDrugTests(unittest.TestCase):
    def test_sdk_mixed_printout_preserves_regular_days_and_printed_chronic_dates(self):
        record = mixed_record()
        self.assertEqual(record["soap_structure"]["parsing_issues"], [])
        regular, chronic = medications({"record": record, "empty": False}, DAY)
        self.assertEqual(regular, {
            "drug": "Cosopt", "name": "Cosopt Oph Sol", "row_index": 0,
            "mechanisms": ["beta", "cai"], "ingredients": ["Timolol", "Dorzolamide"], "oral": False,
            "eye": "OU", "frequency": "BID", "days": 7, "chronic": False,
            "start": DAY, "end": "2026-09-27",
        })
        self.assertEqual(chronic, {
            "drug": "Azarga", "name": "Azarga Eye Drops 5ml", "row_index": 1,
            "mechanisms": ["beta", "cai"], "ingredients": ["Timolol", "Brinzolamide"], "oral": False,
            "eye": "OU", "frequency": "QPM", "days": 28, "chronic": True,
            "start": DAY, "end": "2026-12-14", "months": 3, "estimated": True,
        })

    def test_duration_uses_printed_count_or_valid_sdk_estimate_only(self):
        period = {"start_date": DAY, "end_date": "2026-11-16"}
        estimate = {"estimated_cycles": 2, "estimated_cycle_days": 28}
        for info, expected in [
            ({"printed_months": 2}, 2), ({"printed_period_count": 2}, 2),
            ({"printed_dispense_count": 2}, 2), (estimate, 2),
            ({}, None), ({"printed_months": 2, "printed_period_count": 3}, None),
            ({"printed_months": True}, None), ({"estimated_cycles": 2}, None),
            ({**estimate, "estimated_cycles": 3}, None), ({**estimate, "end_date": "bad"}, None),
        ]:
            with self.subTest(info=info):
                item, = medications({"chronic_prescription_periods": [{**period, **info}], "medications": [
                    {"name": "Cosopt", "route": "OU", "prescription_type": "chronic", "days": "28",
                     "chronic_period_index": 0}
                ]}, DAY)
                self.assertEqual(item.get("months"), expected)
                self.assertEqual(bool(item.get("estimated")), info == estimate)

    def test_x2_requires_package_quantity_and_does_not_extend_the_interval(self):
        data = mixed_record()["soap_structure"]
        row = data["medications"][1]
        for dose, total, unit, expected in [
            ("X2", "0002", "BOT", True), ("×２", "", "BOT", True), ("", "2.00", "BOX", True),
            ("X1", "0002", "BOT", False), ("X2", "0001", "BOT", False), ("2", "2", "DROP", False),
        ]:
            with self.subTest(dose=dose, total=total):
                row.update(dose=dose, total_quantity=total, unit=unit)
                item = medications(data, DAY)[1]
                self.assertEqual(bool(item.get("double")), expected)
                self.assertEqual((item["months"], item["end"]), (3, "2026-12-14"))
        row.update(name="Acetazolamide", dose="X2", route="PO", unit="TAB")
        self.assertNotIn("double", medications(data, DAY)[1])

    def test_same_visit_supplement_retains_both_periods_and_source_rows(self):
        data = mixed_record()["soap_structure"]
        add, chronic = data["medications"]
        add.update(name=chronic["name"], frequency=chronic["frequency"], unit="BOT", dose="X1")
        before = copy.deepcopy(data)
        extra, base = medications(data, DAY)
        self.assertEqual(base["extra"], {"start": DAY, "end": "2026-09-27"})
        self.assertTrue(extra["supplement"])
        self.assertEqual((extra["row_index"], base["row_index"], base["end"]), (0, 1, "2026-12-14"))
        self.assertEqual(data, before)
        data["medications"] = [chronic, {**add, "days": ""}]
        self.assertEqual(medications(data, DAY)[0]["extra"], {"start": DAY, "end": ""})
        for change in ({"route": "OS"}, {"name": "Azopt"}, {"dose": "X2"}, {"total_quantity": "2"},
                       {"frequency": "BID"}, {"days": "100"}, {"prescription_type": ""}):
            data["medications"] = [chronic, {**add, **change}]
            self.assertFalse(any("extra" in m or "supplement" in m for m in medications(data, DAY)))
        data["medications"] = [chronic, add, add]
        self.assertFalse(any("extra" in m or "supplement" in m for m in medications(data, DAY)))

    def test_legacy_linkage_is_computed_locally_without_mutation(self):
        record = mixed_record()
        data = record["soap_structure"]
        for row in data["medications"]:
            del row["prescription_type"], row["chronic_period_index"]
        data["chronic_prescription_periods"] = []
        before = copy.deepcopy(record)
        self.assertEqual([m["end"] for m in medications(record, DAY)], ["2026-09-27", "2026-12-14"])
        self.assertEqual(record, before)

    def test_misaligned_legacy_row_cannot_use_another_prescription_or_assume_duration(self):
        record = mixed_record()
        data = record["soap_structure"]
        data["medications"] = [{"name": "Azarga", "days": "28", "raw_text": "Azarga"}]
        data["chronic_prescription_periods"] = []
        row, = medications(record, DAY)
        self.assertEqual((row["start"], row["end"], row["days"]), (DAY, "", 28))

    def test_link_chronic_rows_by_explicit_index_only(self):
        data = {"chronic_prescription_periods": [
            {"start_date": DAY, "end_date": "2026-11-16"},
            {"start_date": "2026-10-01", "end_date": "2026-12-24"},
            {"start_date": DAY, "end_date": "2026-09-20"},
            {"start_date": "2026-09-31", "end_date": "2026-12-30"},
        ], "medications": [
            {"name": "Combigan", "route": "OD", "prescription_type": "chronic",
             "chronic_period_index": index, "days": "28"}
            for index in (1, 0, -1, 2, 3, 99, None, True, "1")
        ]}
        rows = medications(data, DAY)
        self.assertEqual((rows[0]["start"], rows[0]["end"]), ("2026-10-01", "2026-12-24"))
        self.assertEqual((rows[1]["start"], rows[1]["end"]), (DAY, "2026-11-16"))
        self.assertEqual([m["end"] for m in rows[2:]], [""] * 7)
        self.assertTrue(all(m["chronic"] for m in rows))

    def test_eye_only_from_route_preserves_each_row_and_unresolved_duration(self):
        rows = medications({"medications": [
            {"name": "Azopt", "route": "Ｏ．Ｄ．", "days": "０２"},
            {"name": "Azopt", "route": "左眼", "days": "1"},
            {"name": "Azopt", "route": "雙眼", "days": "0", "total_quantity": "28"},
            {"name": "Azopt", "frequency": "OD", "days": "PRN"},
            {"name": "Azopt", "route": "OD/OS", "days": "1.5"},
            {"name": "Azopt"},
        ]}, "2024-02-28")
        self.assertEqual([m["eye"] for m in rows], ["OD", "OS", "OU", "", "", ""])
        self.assertEqual([m["days"] for m in rows], [2, 1, None, None, None, None])
        self.assertEqual([m["end"] for m in rows], ["2024-02-29", "2024-02-28", "", "", "", ""])

    def test_hospital_english_names_formulations_and_combinations(self):
        names = [
            '"KYORIN" Latanoprost Oph Sol', "0.01% Lumigan Oph Sol 3ml", "0.03% Lumigan PF EyeDrop 30s/box",
            "5ml Vyzulta Eye Drop 0.024%", "AZOPT Eye Drop Susp 1% 5ml", "Alphagan P Oph Sol 0.15% 5ml",
            "Azarga Eye Drops 5ml", "Combigan Eye Drop 5ml", "Cosopt Oph Sol 5ml", "Duotrav Eye Drop 2.5ml",
            "Eybelis Oph Sol 0.002% 2.5ml", "IZBA Eye Drop 0.003% 2.5ml", "Latanoprost Eye Drop (Xalatan)",
            "Mikelan LA Oph Sol 2%(Carteolol)", "Pilocarpine OPH Sol 1% 15ml_WUFU", "Simbrinza Eye Drop 5ml",
            "TAFLOTAN-S Oph UnitDose 30s/Box", "TRUSOPT Oph Sol 2% 5ml", "Taflotan Eye Drop 2.5ml",
            "Timoptol XE eye drop 0.5% 2.5ml", "Xalacom Eye Drop 2.5ml",
        ]
        rows = medications({"medications": [{"name": name} for name in names]}, DAY)
        self.assertEqual([m["drug"] for m in rows], [
            "Latanoprost", "Lumigan", "Lumigan PF", "Vyzulta", "Azopt", "Alphagan P", "Azarga", "Combigan",
            "Cosopt", "Duotrav", "Eybelis", "Izba", "Xalatan", "Mikelan LA", "Pilocarpine", "Simbrinza",
            "Taflotan-S", "Trusopt", "Taflotan", "Timoptol XE", "Xalacom",
        ])
        self.assertEqual([m["name"] for m in rows], names)
        self.assertEqual([m["mechanisms"] for m in rows], [
            ["prostaglandin"], ["prostaglandin"], ["prostaglandin"], ["prostaglandin"],
            ["cai"], ["alpha"], ["beta", "cai"], ["beta", "alpha"], ["beta", "cai"],
            ["prostaglandin", "beta"], ["other"], ["prostaglandin"], ["prostaglandin"],
            ["beta"], ["other"], ["alpha", "cai"], ["prostaglandin"], ["cai"], ["prostaglandin"],
            ["beta"], ["prostaglandin", "beta"],
        ])
        for row in rows:
            self.assertEqual(len(row["ingredients"]), len(row["mechanisms"]))
            self.assertFalse(row["oral"])

    def test_oral_cai_needs_unambiguous_product_and_route_and_has_no_laterality(self):
        candidates = [
            ("125 mg Acetazolamide Tab", "P.O."), ("Acetazolamide 250mg tablet", "口服"),
            ("Acetazolamide", "PO"), ("Acetazolamide 250mg", ""), ("Acetazolamide Tab", "OS"),
            ("Acetazolamide injection", "PO"), ("Acetazolamide + other", "PO"), ("Azopt", "PO"),
            ("Acetazolamide Tab", "IV"), ("No Acetazolamide", "PO"),
            ("Isobide", "PO"), ("Mannitol", "IV"),
        ]
        result = medications({"medications": [
            {"name": name, "route": route, "days": "5", "frequency": "BID"} for name, route in candidates
        ]}, DAY)
        self.assertEqual([r["row_index"] for r in result], [0, 1, 2])
        for row in result:
            self.assertTrue(row["oral"])
            self.assertEqual((row["drug"], row["eye"], row["end"]), ("Acetazolamide", "", "2026-09-25"))
            self.assertEqual(row["mechanisms"], ["cai"])
            self.assertEqual(row["ingredients"], ["Acetazolamide"])

    def test_hyperosmotic_products_from_sdk_printout_keep_their_rows_and_dates(self):
        header = "藥"+"\u3000"*12+"  名\u3000劑量\u3000 單位 途徑 頻次   天數  總發藥量"
        solution = "Isosorbide Solution 70% 1ml"
        injection = "Anol Inj 20% 100ml(Mannitol)"
        block = "\n".join([
            header,
            f"{solution:<32}{'1':<7}{'ML':<5}{'PO':<5}{'BID':<7}{'7':<6}1.00",
            f"{'IsoBIDE Tab 10mg':<32}{'1':<7}{'TAB':<5}{'PO':<5}{'QD':<7}{'7':<6}1.00",
            f"{injection:<32}{'1':<7}{'ML':<5}{'IV':<5}{'STAT':<7}{'1':<6}1.00",
        ])
        rows, _, issues = parse_soap_medications([block])
        self.assertEqual((len(rows), issues), (3, ()))
        data = {"soap_structure": {"blocks": [block], "medications": to_jsonable(rows)}}
        before = copy.deepcopy(data)
        oral, iv = medications(data, DAY)
        self.assertEqual((oral["drug"], oral["name"], oral["row_index"], oral["oral"], oral["end"]),
                         ("Isobide", solution, 0, True, "2026-09-27"))
        self.assertEqual((iv["drug"], iv["name"], iv["row_index"], iv["oral"], iv["end"]),
                         ("Mannitol", injection, 2, False, DAY))
        self.assertEqual((oral["ingredients"], iv["ingredients"]), (["Isosorbide"], ["Mannitol"]))
        for rx in (oral, iv):
            self.assertEqual((rx["eye"], rx["mechanisms"], rx["start"]), ("", ["hyperosmotic"], DAY))
        self.assertEqual(data, before)

    def test_hyperosmotic_hospital_aliases_and_route_consistency(self):
        candidates = [
            {"name": "Isosorbide Solution 70％ 1mL", "route": "P.O."},
            {"name": "施洛得內用液劑"}, {"name": "Isobide", "drug_code": "11405"}, {"nhi_code": "bc12963177"},
            {"name": "ANOL Inj. 20% 100 mL (mannitol)", "route": "I.V."},
            {"name": "安露注射液２００公絲/公撮"}, {"drug_code": "11423"}, {"nhi_code": "AC42601255"},
            {"name": "Anol inj 20% 100ml", "route": "IV drip"},
        ]
        result = medications({"medications": candidates}, DAY)
        self.assertEqual([r["drug"] for r in result], ["Isobide"]*4 + ["Mannitol"]*5)
        self.assertTrue(all(not r["eye"] and not r["end"] for r in result))
        period = {"start_date": DAY, "end_date": "2026-11-16", "printed_months": 2}
        for drug in ("11405", "11423"):
            row = {"name": drug, "dose": "X2", "prescription_type": "chronic", "chronic_period_index": 0}
            rx, = medications({"medications": [row], "chronic_prescription_periods": [period]}, DAY)
            self.assertEqual((rx["months"], rx["end"]), (2, period["end_date"]))
            self.assertNotIn("double", rx)

    def test_similar_names_contradictory_codes_and_narrative_are_not_prescriptions(self):
        solution = "Isosorbide Solution 70% 1ml"
        iv = "Anol Inj 20% 100ml(Mannitol)"
        data = {"soap": solution, "soap_structure": {"assessment_plan": iv, "medications": [
            {"name": "IsoBIDE Tab 10mg", "route": "PO"}, {"drug_code": "07331"}, {"nhi_code": "AC27438100"},
            {"name": "Isobide", "route": "PO"}, {"name": "Isosorbide Dinitrate", "drug_code": "11405"},
            {"name": "Isosorbide Mononitrate"}, {"name": "Isosorbide Solution 70% 10ml"},
            {"name": solution, "nhi_code": "AC27438100"}, {"name": solution, "drug_code": "20048"},
            {"name": solution, "route": "IV"}, {"name": iv, "route": "OD"}, {"name": iv, "route": "IVI"},
            {"name": iv, "route": "口服"}, {"name": iv, "drug_code": "11405"},
            {"name": "stop " + iv}, {"name": "mannitol + other"}, {"name": "other", "raw_text": solution},
            {"name": "114050"}, {"name": "AC426012550"}, {"name": "B05BC01"}, {"name": "S01EX91"},
        ]}}
        self.assertEqual(medications(data, DAY), [])

    def test_codes_and_chinese_aliases(self):
        rows = medications({"medications": [
            {"name": "BC262604CR"}, {"name": "20642"}, {"name": "複方舒而坦眼藥水"},
            {"name": "複方（愛舒壓）懸浮液"}, {"drug_code": "20048"}, {"nhi_code": "bc25115421"},
        ]}, DAY)
        self.assertEqual([m["drug"] for m in rows],
                         ["Lumigan PF", "Taflotan-S", "Xalacom", "Azarga", "Timoptol XE", "Azarga"])

    def test_must_be_a_specific_eye_drop_prescription_not_a_narrative_or_partial_name(self):
        names = ["Miostat Intraocular Sol 0.01%", "Eyehelp Eye Drops", "O.N.S.D. 0.01%", "Atropine",
                 "Eylea inj", "BC251154210", "X20048", "COSOPTIC", "Latanoprostene", "Pilocarpine Tab",
                 "Azopt or Cosopt", "Timolol + Latanoprost"]
        record = {"soap": "Cosopt OU", "soap_structure": {
            "assessment_plan": "stop Lumigan", "orders": [{"name": "Azopt"}],
            "medications": [{"name": name, "raw_text": "Azarga"} for name in names]
                           + [{"name": "Pilocarpine", "route": "PO"}],
        }}
        self.assertEqual(medications(record, DAY), [])
        self.assertEqual(medications({"record": None, "empty": True}, DAY), [])
