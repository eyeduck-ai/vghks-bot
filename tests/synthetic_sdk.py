"""Synthetic outpatient data shared by job, workflow and HTTP tests."""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

from vghks_sdk import OutpatientPatient, SoapRecord, VisitCase
from vghks_sdk.models import NumericHistoryReport, NumericTable

from vghks_bot.settings import today


class SyntheticSDK:
    observed_days = set()
    def __init__(self, settings):
        self.card = settings.username
        self.days = set()
        self.auth = SimpleNamespace(check=lambda **_: SimpleNamespace(ok=True))
        self.opd = SimpleNamespace(get_doctor_patients=self.patients)
        self.records = SimpleNamespace(get_visit_cases=self.visits, get_soap=self.soap)
        self.records.get_numeric_history = lambda mrn, _: NumericHistoryReport(
            mrn, (NumericTable("Va", ("日期", "OD", "OS"), (("2025-01-01", "0.4", "HM"),)),))
        self.orders = SimpleNamespace(get_order_history=lambda *_, **__: [])
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def patients(self, card, day):
        self.days.add(day)
        self.observed_days.add(day)
        return [OutpatientPatient(f"TEST{i:03}", name, day, sex, age, "70", "02", card, True,
                                  sequence_no=f"{i:03}")
            for i, (name, sex, age) in enumerate((("測試病人甲", "女", "68歲"), ("測試病人乙", "男", "72歲"), ("測試病人丙", "女", "59歲"), ("測試病人丁", "男", "64歲")), 1)]

    def visits(self, mrn):
        if mrn == "TEST004":
            return []
        return [VisitCase(mrn, day, "O", f"CASE-{mrn}-{day}", "70", "眼科", doctor_name="測試醫師") for day in sorted(self.observed_days | {today() - timedelta(days=i) for i in range(30)})]

    def soap(self, case):
        plans = {
            "TEST001": "# OP CATA OD (IOL SN60WF +21.0 T-0.50) on 20260930\n- TEL: 0900-000-001\n- Explain the need for GL after surgery\n# APPLY Cataract OD",
            "TEST002": "#OP VT+MP OS (sharkskin+TWIN) on 20261002\n- TEL: 0900-000-002",
            "TEST003": "追蹤視力。Routine follow-up. <img src=x onerror=alert(1)>",
        }
        return SoapRecord(
            case, ("S: 離線測試用虛構病歷。\nBlurred vision.", "O: Test observations.", "A: Test assessment.", "P:\n" + plans[case.mrn]),
            subjective="離線測試用虛構病歷。\nBlurred vision.", objective="Test observations.",
            assessment="Test assessment.", plan=plans[case.mrn], present_sections=("S", "O", "A", "P"),
        )
