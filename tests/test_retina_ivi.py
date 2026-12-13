"""Synthetic records only. No portal session or exported chart is needed."""
from unittest import TestCase

from vghks_bot.retina_ivi import extract, review_summaries


def visit(day="2024-04-01", text="", orders=(), medications=()):
    return {"visit": {"visit_date": day}, "soap": {
        "soap": text, "soap_structure": {
            "subjective": text,
            "orders": [{"name": name} for name in orders],
            "medications": [{"name": name} for name in medications],
        },
    }}


def surgery(day, title):
    return {"surgery_date": day, "procedure": "Intravitreous injection", "titles": [title]}


def review(code, *orders, detail=None):
    data = {"category": "ivi_candidate", "case": {"verify_code": code},
            "detail": detail, "orders": {"rows": orders}}
    result, = review_summaries({"reviews": {"records": [data]}})
    return result


class IVITest(TestCase):
    def _check_reversed_visits(self, patient, expected):
        visits = patient["visits"][::-1]
        result = extract({**patient, "visits": visits})
        # Only the pointers into the reordered source array should have changed.
        ids = {f"soap-{i}": f"soap-{len(visits)-1-i}" for i in range(len(visits))}
        for event in result:
            for record in event["evidence"]:
                if record["source"] in ("SOAP", "藥囑"):
                    record["soap_id"] = ids[record["soap_id"]]
        self.assertEqual(result, expected)

    def test_date_lists_and_drug_substitution(self):
        patient = {"visits": [visit(text=(
            "s/p IVI-E2 OD 20240101(3K), 20240129(3K), IVI-V(E2) OD 20240226(try Vabysmo), "
            "IVI-V(E2) OD 20240325(Vabysmo)\n"
            "s/p IVI-V(3K) OS 20240101, IVI-V(L) OS 20240201, IVI-V(L) OS 20240301"
        ))]}
        actual = [(e["date"], e["eye"], e["drug"], e["billing"]) for e in extract(patient)]
        self.assertEqual(actual, [
            ("2024-01-01", "OD", "E2", "3K"), ("2024-01-01", "OS", "V", "3K"),
            ("2024-01-29", "OD", "E2", "3K"), ("2024-02-01", "OS", "V", "L"),
            ("2024-02-26", "OD", "V", "E2"), ("2024-03-01", "OS", "V", "L"),
            ("2024-03-25", "OD", "V", "E2"),
        ])

    def test_bilateral_expansion_and_repeat_history(self):
        text = "Ｓ／Ｐ　ＩＶＩ－Ｅ８（ｖｅｔ）　ＯＵ　２０２４０１０２"
        patient = {"visits": [visit(text=text), visit("2024-03-25", text)]}
        events = extract(patient)
        self.assertEqual([e["eye"] for e in events], ["OD", "OS"])
        self.assertEqual(len({e["id"] for e in events}), 2)
        for event in events:
            self.assertEqual(event["drug"], "E8")
            self.assertEqual(event["billing"], "vet")
            self.assertEqual(event["warning"], "")
            self.assertEqual(event["sources"], ["SOAP"])
            self.assertEqual(len(event["evidence"]), 2)
        self._check_reversed_visits(patient, events)

    def test_cumulative_soap_uses_administered_dates_and_keeps_compact_aliases(self):
        first = "s/p IVIV(E2) OD 20240102"
        second = "s/p IVI-V(E2) OD 20240102, IVIV(3K) OD 20240130"
        third = second + ", 20240227, IVI-E8 OS 20240227"
        patient = {"visits": [
            visit("2024-01-02", first, orders=["Intravitreous injection"]),
            visit("2024-01-18", first),  # Follow-up only.
            visit("2024-01-30", second),
            visit("2024-02-27", third),
            visit("2024-03-20", third + "\nplan IVIV OD 20240320"),
        ]}
        events = extract(patient)
        self.assertEqual([(e["date"], e["eye"], e["drug"], e["billing"]) for e in events], [
            ("2024-01-02", "OD", "V", "E2"), ("2024-01-30", "OD", "V", "3K"),
            ("2024-02-27", "OD", "V", "3K"), ("2024-02-27", "OS", "E8", "E8"),
        ])
        self.assertFalse(any(e["warning"] for e in events))
        self.assertEqual({r["text"] for r in events[0]["evidence"]},
                         {"IVIV(E2) OD 20240102", "IVI-V(E2) OD 20240102"})
        self.assertEqual(len(events[0]["evidence"]), 5)
        self._check_reversed_visits(patient, events)

    def test_opposite_unilateral_retellings_use_latest_soap_over_operative_titles(self):
        patient = {"visits": [
            visit("2024-01-05", "s/p IVIV OD 20240102"),
            visit("2024-01-16", "s/p IVI-E8(3K) OS 20240102"),
            visit("2024-01-06", "s/p IVI-V OD 20240102"),
            visit("2024-02-06", "s/p IVI-V OD 20240130"),  # Older day omitted.
        ]}
        for title in (None, "Vabysmo OU", "Vabysmo OD", "Vabysmo OS"):
            with self.subTest(title=title):
                patient["surgery"] = {"records": [surgery("2024-01-02", title)] if title else []}
                event, later = extract(patient)
                self.assertEqual((event["date"], event["eye"], event["drug"], event["billing"]),
                                 ("2024-01-02", "OS", "E8", "3K"))
                self.assertEqual(later["date"], "2024-01-30")
                self.assertIn("SOAP 眼別", event["warning"])
                self.assertIn("藥物", event["warning"])
                notes = [r for r in event["evidence"] if r["source"] == "SOAP"]
                self.assertEqual([r["eye"] for r in notes], ["OS", "OD", "OD"])
                self._check_reversed_visits(patient, [event, later])

    def test_single_eye_correction_does_not_take_drug_from_the_other_eye(self):
        event, = extract({"visits": [
            visit("2024-01-05", "s/p IVI-V(L) OD 20240102"),
            visit("2024-01-08", "s/p IVI-E OS 20240102"),
        ]})
        self.assertEqual((event["eye"], event["drug"], event["billing"]), ("OS", "", ""))
        self.assertIn("眼別", event["warning"])
        self.assertIn("實際藥物未確認", event["warning"])

    def test_bilateral_soap_survives_later_omission_and_updates_each_eye_independently(self):
        right = "s/p IVIV OD 20240102"
        left = "s/p IVI-V OS 20240102"
        for bilateral in (right + "\n" + left, "s/p IVIV OU 20240102"):
            with self.subTest(bilateral=bilateral):
                visits = [visit("2024-01-02", bilateral), visit("2024-01-05", right),
                          visit("2024-01-08", left)]
                events = extract({"visits": visits})
                self.assertEqual([e["eye"] for e in events], ["OD", "OS"])
                self.assertFalse(any(e["warning"] for e in events))
                visits.append(visit("2024-01-10", "s/p IVI-E8(3K) OS 20240102"))
                od, os = extract({"visits": visits})
                self.assertEqual((od["drug"], od["billing"], od["warning"]), ("V", "V", ""))
                self.assertEqual((os["drug"], os["billing"]), ("E8", "3K"))
                self.assertIn("SOAP 實際藥物", os["warning"])
                self.assertIn("SOAP 計價", os["warning"])

    def test_contradictory_laterality_does_not_create_second_event(self):
        patient = {"visits": [
            visit(text="s/p IVI-V(L) OS 20240103"),
            visit("2024-01-03", orders=["Intravitreous injection"],
                  medications=["Lucentis Inj 10mg/ml(Syringe)"]),
        ], "surgery": {"records": [surgery("2024-01-03", "Eylea (aflibercept) 8mg/0.07ml OD")]}}
        event, = extract(patient)
        self.assertEqual((event["eye"], event["drug"], event["billing"]), ("OS", "V", "L"))
        self.assertIn("眼別", event["warning"])
        self.assertIn("藥物", event["warning"])
        self.assertNotIn("計價", event["warning"])
        self.assertEqual(event["sources"], ["SOAP", "藥囑", "手術紀錄"])
        self.assertTrue(event["procedure_confirmed"])
        self.assertEqual(len(event["evidence"]), 3)
        self.assertEqual({r["date"] for r in event["evidence"]}, {"2024-01-03"})
        self.assertEqual(event["evidence"][0]["recorded"], "2024-04-01")
        self.assertEqual(event["evidence"][1]["text"], "Lucentis Inj 10mg/ml(Syringe)")

    def test_soap_narrative_is_separate_from_medications_and_charges(self):
        row = visit("2024-02-03", text="s/p IVI-V(L) OD 20240203",
                    orders=["Intravitreous injection Eylea 8mg OS"], medications=["Lucentis"])
        row["soap"]["soap"] += "\n藥囑\nIVI-E2 OS 20240202"
        event, = extract({"visits": [row]})
        self.assertEqual((event["eye"], event["drug"], event["billing"]), ("OD", "V", "L"))
        self.assertEqual([r["source"] for r in event["evidence"]], ["SOAP", "藥囑"])
        self.assertEqual(event["warning"], "")
        row["soap"]["soap_structure"].pop("subjective")
        self.assertEqual(extract({"visits": [row]}), [event])
        row["soap"]["soap"] = "藥 名 劑量 單位 途徑 頻次 天數 總發藥量\nIVI-E2 OS 20240202"
        row["soap"]["soap_structure"]["orders"] = []
        self.assertEqual(extract({"visits": [row]}), [])
        row["soap"]["soap"] = "IVI-E2 OS 20240202"
        row["soap"]["soap_structure"]["medications"] = [{"name": "Eylea", "raw_text": "IVI-E2 OS 20240202"}]
        self.assertEqual(extract({"visits": [row]}), [])

    def test_same_day_evidence_both_eyes_retains_visit_dates_and_separate_clauses(self):
        history = "s/p IVI-V OD 20240101, 20240129, IVI-E2 OS 20240129"
        events = extract({"visits": [visit("2024-02-01", history), visit("2024-02-28", history)]})
        first, right, left = events
        self.assertEqual(right["evidence"], left["evidence"])
        self.assertEqual((right["drug"], left["drug"]), ("V", "E2"))
        self.assertTrue(all(r["date"] == "2024-01-29" for r in right["evidence"]))
        self.assertEqual({r["recorded"] for r in right["evidence"]}, {"2024-02-28", "2024-02-01"})
        self.assertEqual({r["text"] for r in right["evidence"]},
                         {"IVI-V OD 20240129", "IVI-E2 OS 20240129"})
        self.assertEqual({r["text"] for r in first["evidence"]}, {"IVI-V OD 20240101"})

    def test_undated_and_planned_injections_are_not_performed(self):
        note = ("20240101 s/p IVI-V OD\nIVI-V OS 20240230\nplan IVI-L OS 20240201\n"
                "預計 IVI-O OD 20240301\ns/p IVI-V OD 20240501\ns/p IVI-E2 OS")
        self.assertEqual(extract({"visits": [visit(text=note)]}), [])

    def test_conflicting_bilateral_title_does_not_override_soap(self):
        patient = {"visits": [visit(text="s/p IVI-V OD 20240102")],
                   "surgery": {"records": [surgery("2024-01-02", "VABYSMO OU")]}}
        event, = extract(patient)
        self.assertEqual(event["eye"], "OD")
        self.assertIn("眼別", event["warning"])
        patient["surgery"]["records"] = [surgery("2024-01-02", "VABYSMO OS"),
                                         surgery("2024-01-02", "VABYSMO OD")]
        event, = extract(patient)
        self.assertEqual(event["eye"], "OD")
        self.assertIn("眼別", event["warning"])
        patient["visits"] = [visit(text="s/p IVI-V OU 20240102")]
        patient["surgery"]["records"] = [surgery("2024-01-02", "VABYSMO OS")]
        right, left = extract(patient)
        self.assertEqual((right["eye"], left["eye"]), ("OD", "OS"))
        self.assertIn("眼別", right["warning"])
        self.assertIn("眼別", left["warning"])

    def test_separate_drugs_on_same_day_and_unassigned_prescription(self):
        patient = {"surgery": {"records": [surgery("2024-01-08", "Vabysmo OD"),
                                            surgery("2024-01-08", "Eylea 2mg OS")]},
                   "visits": [visit("2024-01-08", medications=["Eylea 8mg"])]}
        right, left = extract(patient)
        self.assertEqual([right["drug"], left["drug"]], ["V", "E2"])
        for event in (right, left):
            self.assertEqual(event["billing"], "")
            self.assertIn("未分眼", event["warning"])

    def test_prescription_application_eye_is_separate_from_injected_eye(self):
        for med in ({"name": "Lucentis IVR"}, {"name": "Lucentis", "route": "ｉｖｒ"},
                    {"name": "Lucentis", "raw_text": "Lucentis 1 syr (ivr) ST"}):
            with self.subTest(med=med):
                row = visit("2024-01-08", "s/p IVIV(L) OS 20240108")
                row["soap"]["soap_structure"]["medications"] = [med]
                patient = {"visits": [visit("2024-02-01"), row],
                           "surgery": {"records": [surgery("2024-01-08", "Vabysmo OS")]}}
                event, = extract(patient)
                self.assertEqual((event["eye"], event["drug"], event["billing"]), ("OS", "V", "L"))
                self.assertEqual(event["warning"], "")
                soap, order, operative = event["evidence"]
                self.assertEqual(order["application_eye"], "OD")
                self.assertEqual((order["eye"], order["drug"], order["billing"]), ("", "", "L"))
                self.assertIn(med.get("route") or med.get("raw_text") or med["name"], order["text"])
                self.assertEqual((soap["soap_id"], order["soap_id"], operative["soap_id"]),
                                 ("soap-1", "soap-1", ""))
                self._check_reversed_visits(patient, [event])

    def test_prescription_route_alone_cannot_confirm_injection_eye_or_drug(self):
        row = visit("2024-01-08")
        structure = row["soap"]["soap_structure"]
        structure["medications"] = [{"name": "Vabysmo", "route": "IVL"}]
        patient = {"visits": [row]}
        self.assertEqual(extract(patient), [])
        structure["orders"] = [{"name": "Intravitreous injection"}]
        event, = extract(patient)
        self.assertEqual((event["eye"], event["drug"], event["billing"]), ("", "", "V"))
        order, = event["evidence"]
        self.assertEqual((order["soap_id"], order["application_eye"]), ("soap-0", "OS"))
        self.assertIn("眼別未確認", event["warning"])
        patient["surgery"] = {"records": [surgery("2024-01-08", "Eylea 8mg OD")]}
        event, = extract(patient)
        self.assertEqual((event["eye"], event["drug"], event["billing"]), ("OD", "E8", "V"))
        self.assertEqual(event["warning"], "")

    def test_bilateral_prescriptions_match_billing_only_by_clear_application_eye(self):
        row = visit("2024-01-08")
        meds = row["soap"]["soap_structure"]["medications"]
        meds.extend([{"name": "Eylea", "raw_text": "Eylea 8mg IVL"},
                     {"name": "Lucentis", "route": "IVR"}])
        patient = {"visits": [row], "surgery": {"records": [
            surgery("2024-01-08", "Vabysmo OD"), surgery("2024-01-08", "Eylea 2mg OS")]}}
        right, left = extract(patient)
        self.assertEqual((right["drug"], right["billing"], right["warning"]), ("V", "L", ""))
        self.assertEqual((left["drug"], left["billing"], left["warning"]), ("E2", "E8", ""))
        for partial in ("IVR/IVL", "XIVR", "IVLXYZ"):
            with self.subTest(partial=partial):
                meds[1]["route"] = partial
                right, left = extract(patient)
                self.assertEqual((right["billing"], left["billing"]), ("", "E8"))
                self.assertIn("未分眼", right["warning"])
        meds[1]["route"] = "IVL"
        right, left = extract(patient)
        self.assertEqual((right["billing"], left["billing"]), ("", ""))
        self.assertIn("計價", left["warning"])

    def test_unspecified_strength_and_same_day_unilateral_conflict(self):
        patient = {"visits": [visit(text="s/p IVI-E OD 20240101")],
                   "surgery": {"records": [surgery("2024-01-01", "Vabysmo OS")]}}
        event, = extract(patient)
        self.assertEqual((event["eye"], event["drug"]), ("OD", ""))
        self.assertIn("眼別", event["warning"])

    def test_charge_does_not_invent_side_or_confirm_billed_drug(self):
        patient = {"visits": [
            visit(text="plan IVI-V OS", orders=["INTRAVITREAL INJECTION"],
                  medications=["2mg/0.05ml_Eylea inj [40mg/mL]"]),
            visit("2024-01-01", medications=["Vabysmo Inj 6mg/0.05mL"]),
        ]}
        event, = extract(patient)
        self.assertEqual(event["eye"], "")
        self.assertEqual(event["drug"], "")
        self.assertEqual(event["billing"], "E2")
        self.assertIn("眼別", event["warning"])

    def test_procedure_metadata_only_confirms_execution_date(self):
        patient = {"orders": [
            {"name": "Intravitreous injection", "execution_date": "2024-02-12 11:00",
             "order_date": "2024-02-10", "reports": [
                 {"fields": {"眼別": "左眼"}, "text": "VABYSMO 6mg/0.05ml"}]},
            {"name": "Intravitreous injection", "execution_date": "2024-02-11", "status": "取消"},
        ]}
        event, = extract(patient)
        self.assertEqual((event["date"], event["eye"], event["drug"]), ("2024-02-12", "", ""))
        self.assertTrue(event["procedure_confirmed"])
        self.assertEqual(event["evidence"], [])
        self.assertEqual(event["sources"], [])
        self.assertEqual(event["billing"], "")

    def test_surgery_label_variants_and_unknown_strength(self):
        for name, expected in [
            ("VABYSMO   6mg/0.05ml", "V"),
            ("Eylea (aflibercept) 8mg/0.07ml", "E8"),
            ("Eylea (aflibercept) 2mg/0.05ml", "E2"),
            ("8mg/0.07ml EYLEA inj_Aflibercept", "E8"),
            ("Lucentis (0.5mg/0.05ml)", "L"),
            ("Ozurdex(dexasmethasone intravitreal implant 0.7mg )", "O"),
            ("Eylea", ""),
        ]:
            with self.subTest(name=name):
                item = surgery("2024-01-06", name + ", OD")
                event, = extract({"surgery": {"records": [item]}})
                self.assertEqual((event["drug"], event["eye"]), (expected, "OD"))
                self.assertEqual(bool(event["warning"]), not expected)

    def test_conflicting_histories_keep_newest_and_disclose_variation(self):
        events = extract({"visits": [
            visit("2024-03-02", "s/p IVI-O OD 20240219"),
            visit("2024-04-03", "s/p IVI-E8 OD 20240219"),
        ]})
        event, = events
        self.assertEqual(event["drug"], "E8")
        self.assertIn("藥物", event["warning"])
        self.assertIn("計價", event["warning"])
        self.assertEqual(len(event["evidence"]), 2)

    def test_review_summary_is_separate_from_treatment(self):
        patient = {"reviews": {"records": [
            {"category": "ivi_candidate",
             "case": {"application_date": "20240201", "review_label": "已受理"},
             "detail": {"fields": {"ApplyText": "左眼申請治療", "PatName": "excluded"},
                        "review_label": "審查通過"},
             "orders": {"rows": [{"OrderName": "8mg/0.07ml EYLEA inj_Aflibercept"}]}},
            {"category": "ivi_candidate", "detail": {"application_date": "2024/01/01",
             "fields": {"ApplyText": "左眼及右眼評估 Ozurdex Intravitreal Implant"}}},
            {"category": "ophthalmology", "case": {"fields": {"ApplyText": "白內障"}}},
        ]}}
        self.assertEqual(extract(patient), [])
        newer, older = review_summaries(patient)
        self.assertEqual(newer, {"date": "2024-02-01", "eye": "OS", "drug": "E8",
                                 "status": "審查通過", "text": "左眼申請治療", "warning": "",
                                 "application_status": "未提供", "processing_status": "未提供",
                                 "approvals": [{"status": "審查通過", "drug": "E8", "count": None, "unit": ""}]})
        self.assertEqual(older["eye"], "")
        self.assertEqual(older["drug"], "O")
        self.assertEqual(older["approvals"], [])

    def test_review_uses_final_detail_and_verified_quantity_only(self):
        result = review("0", {"OrderName": "2mg/0.05ml_Eylea inj [40mg/mL]", "ApplyQty": 9,
                              "VerifyCode": 1, "VerifyQty": " 3.000 ", "ApplyQtyUnit": " 針 ",
                              "VerifyText": "private", "PatName": "private"},
                        detail={"application_status": "Y", "processing_status": "F", "verify_code": "1"})
        self.assertEqual((result["application_status"], result["processing_status"], result["status"]),
                         ("完成", "上傳完成", "同意備查"))
        self.assertEqual(result["approvals"], [{"drug": "E2", "status": "同意備查", "count": 3, "unit": "針"}])
        self.assertNotIn("private", str(result))
        self.assertEqual(result["warning"], "")
        order = {"OrderName": "Vabysmo", "ApplyQty": 9, "NewApplyQty": 5, "Dose": 2, "DoseUnit": "mg"}
        approval, = review("1", order)["approvals"]
        self.assertIsNone(approval["count"])
        self.assertEqual(approval["unit"], "")
        approval, = review("1", {**order, "VerifyQty": 4})["approvals"]
        self.assertEqual((approval["count"], approval["unit"]), (4, ""))

    def test_review_partial_decisions_keep_each_order_and_its_count_together(self):
        result = review("3", {"OrderName": "Lucentis", "VerifyCode": "2", "ApplyQty": 9},
                        {"OrderName": "Eylea 8mg", "VerifyCode": "3", "VerifyQty": "2", "ApplyQty": "6"},
                        {"NHINameE": "Vabysmo", "VerifyCode": "1", "VerifyQty": 1, "ApplyQtyUnit": "支"},
                        {"OrderName": "IVI-L", "ApplyQty": 5},
                        {"OrderName": "Ozurdex", "VerifyQty": 1},
                        {"OrderName": "非注射用藥", "VerifyCode": "1", "VerifyQty": 5})
        self.assertEqual(result["status"], "部分同意")
        self.assertEqual(result["drug"], "")
        self.assertEqual(result["approvals"], [
            {"drug": "E8", "count": 2, "unit": "", "status": "部分同意"},
            {"drug": "V", "count": 1, "unit": "支", "status": "同意備查"},
            {"drug": "O", "count": 1, "unit": "", "status": "部分同意"},
        ])
        self.assertFalse(result["warning"])

    def test_revision_does_not_assume_original_drug_or_revised_requested_amount(self):
        order = {"OrderName": "Lucentis", "NewOrderName": "Vabysmo", "VerifyCode": "7",
                 "NewApplyQty": 5, "ApplyQty": 9}
        result = review("7", order)
        self.assertEqual(result["drug"], "L")
        self.assertEqual(result["approvals"], [{"drug": "V", "count": None, "unit": "", "status": "改核"}])
        unknown = review("7", {**order, "NewOrderName": None, "VerifyQty": 2})
        self.assertEqual(unknown["approvals"], [{"drug": "", "count": 2, "unit": "", "status": "改核"}])
        self.assertIn("改核", unknown["warning"])
        mixed = review("7", {"OrderName": "Eylea 8mg", "VerifyCode": "1", "VerifyQty": 3},
                       {**order, "VerifyQty": 2, "VerifyQtyUnit": "針", "ApplyQtyUnit": "支"})
        self.assertEqual(mixed["approvals"], [
            {"drug": "E8", "count": 3, "unit": "", "status": "同意備查"},
            {"drug": "V", "count": 2, "unit": "針", "status": "改核"},
        ])

    def test_sent_pending_or_denied_does_not_confirm_an_approval(self):
        order = {"OrderName": "Vabysmo", "ApplyQty": 4, "VerifyQty": 3}
        for code in ("", "0", "2", "4", "5"):
            with self.subTest(code=code):
                result = review(code, order, detail={"fields": {"ApplyStatus": "Y", "ApplyFinishFlag": "F"}})
                self.assertEqual(result["application_status"], "完成")
                self.assertEqual(result["approvals"], [])
        conflict = review("2", {**order, "VerifyCode": "1"})
        self.assertNotEqual(conflict["warning"], "")
        self.assertEqual(conflict["approvals"], [])
        for value in (True, -1, "3-5", "NaN"):
            with self.subTest(quantity=value):
                approval, = review("1", {**order, "VerifyQty": value})["approvals"]
                self.assertIsNone(approval["count"])

    def test_partial_download(self):
        patient = {"visits": [{"visit": {}, "soap": None}], "surgery": None, "reviews": None}
        self.assertEqual(extract(patient), [])
        self.assertEqual(review_summaries(patient), [])
